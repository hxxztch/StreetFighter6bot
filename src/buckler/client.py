"""Asynchronous, origin-bound Buckler access and coalesced player queries."""

import asyncio
import logging
import re
import sqlite3
import ssl
import time
from collections import OrderedDict
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from src.buckler.models import PlayerData
from src.buckler.parser import CHAR_CN, access_status, merge_season, next_data, page_props, parse_match
from src.buckler.parser import parse_profile as _parse
from src.buckler.parser import profile_matches as _identifies
from src.buckler.ranks import _lp_to_tier
from src.buckler.session_store import CookieRotation, identity as _identity
from src.config import BUCKLER_BASE_URL, BUCKLER_COOKIE_FILE, CACHE_TTL
from src.http_policy import ResponseTooLarge, read_bytes, retry_delay
from src.messaging import UserError
from src.progress import advance

__all__ = ["BucklerClient", "PlayerService", "fetch_player_data", "CHAR_CN", "_lp_to_tier"]
_LOG = logging.getLogger(__name__)
_DATA_LIMIT = 12 * 1024 * 1024
_CACHE_FORMAT = 6
_SESSION_RECHECK = 24 * 60 * 60
_RENEW_COOLDOWN = 30 * 60
_LOGIN = "Buckler 需要重新登录，请管理员打开战绩登录助手。"
_FORBIDDEN = "Buckler 拒绝访问（403），战绩查询已暂停。请管理员检查官网访问权限。"
_REDIRECT = "Buckler 返回了未确认的跳转，战绩查询已暂停。请管理员检查官网资料入口。"


class AccessDenied(UserError):
    """Only a sign-in response can trigger automatic session renewal."""


def _denial(response):
    if response.status_code == 401:
        return _LOGIN
    if response.status_code == 403:
        return _FORBIDDEN
    try:
        link = urlsplit(response.headers.get("location", ""))
    except ValueError:
        return _REDIRECT
    if (link.scheme, link.netloc) in (("", ""), ("https", "www.streetfighter.com")):
        if re.fullmatch(r"/6/buckler/(?:[a-z]{2}(?:-[a-z]{2,4})?/)?auth/(?:login|loginep)/?", link.path):
            return _LOGIN
    return _REDIRECT


class TemporaryFailure(UserError):
    """Only temporary failures permit explicitly labeled, recent fallback data."""


class _PageUnavailable(TemporaryFailure):
    """A temporary gateway failure on an idempotent browser read."""


class ProfileUnavailable(UserError):
    """The requested profile could no longer be identified or accessed."""


def valid_player_id(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9]{10}", value) is not None


def _read_cookie(path):
    try:
        if path.stat().st_size > 65536:
            raise ValueError()
        value = path.read_text(encoding="utf-8-sig").strip()
        if not value or value.startswith("#") or not re.fullmatch(r"[\x20-\x7e]+", value):
            raise ValueError()
        return value
    except (OSError, ValueError):
        raise UserError("战绩查询尚未就绪，请管理员更新 Buckler 登录状态。") from None


def _valid_base(url):
    try:
        parts = urlsplit(url)
    except (ValueError, TypeError):
        return False
    return (
        parts.scheme == "https"
        and parts.netloc == "www.streetfighter.com"
        and parts.path == "/6/buckler"
        and not parts.query
        and not parts.fragment
    )


class BucklerClient:
    """One trusted origin, no shell commands, raw dumps, automatic login or blind retries."""

    def __init__(self, http, *, cookie_file=BUCKLER_COOKIE_FILE, interval=0.35,
                 base=BUCKLER_BASE_URL, renew=None, rotate=False, browser_session=False):
        self.http = http
        self.cookie_file = Path(cookie_file)
        self.base = base.rstrip("/")
        self.interval = interval
        self._gate = asyncio.Lock()
        # A single browser navigates one page at a time. Check denials before queuing the next.
        self._network = asyncio.Semaphore(1 if browser_session else 2)
        self._next = self._backoff = self._invalid_until = 0.0
        self._rejected = None
        self.rejection_message = _LOGIN
        if browser_session and (renew is not None or rotate):
            raise ValueError("Browser sessions manage their own cookies")
        self.browser_session = browser_session
        self._renew = renew
        self._rotate = rotate or renew is not None
        self._renew_lock = asyncio.Lock()
        self._renew_after = 0.0
        self._rotation = CookieRotation(self.cookie_file)

    @property
    def rejected(self):
        return self._rejected is not None and self._rejected == _identity(self.cookie_file)

    async def _try_renew(self, identity):
        """Share a single bounded verification. Never replay a request with the rejected file."""
        if not self._renew:
            return False
        async with self._renew_lock:
            if identity != _identity(self.cookie_file):
                return True
            now = time.monotonic()
            if now < max(self._renew_after, self._backoff, self._invalid_until):
                return False
            if self.rejected and self.rejection_message != _LOGIN:
                return False
            self._renew_after = now + _RENEW_COOLDOWN
            try:
                await asyncio.wait_for(self._renew(), timeout=18)
            except Exception as exc:
                # Playwright errors may contain profile URLs, local paths and response bodies.
                _LOG.warning("buckler_session_refresh_failed %s", type(exc).__name__)
            return identity != _identity(self.cookie_file)

    async def recover_login(self):
        if self.rejected and self.rejection_message == _LOGIN:
            await self._try_renew(self._rejected)

    def _available(self):
        if self.rejected:
            raise AccessDenied(self.rejection_message)
        if time.monotonic() < self._invalid_until:
            # An unknown page may be a login prompt. Do not treat it as a network outage.
            raise UserError("未能读取战绩页面，请稍后再试或检查登录状态。")
        if time.monotonic() < self._backoff:
            raise TemporaryFailure("战绩服务暂时不可用，请稍后再试。")

    def _deny(self, identity, message):
        if identity != _identity(self.cookie_file):
            raise UserError("登录状态刚刚更新，请重新查询。")
        self._rotation.discard()
        self._rejected = identity
        self.rejection_message = message
        raise AccessDenied(message)

    def _rate_limited(self, response):
        wait = retry_delay(response, default=120, minimum=60)
        self._backoff = max(self._backoff, time.monotonic() + wait)
        raise TemporaryFailure("战绩服务正在限流，请稍后再试。")

    async def _page(self, path, cookie, identity, params=None, *, issued=None):
        async with self._network:
            async with self._gate:
                self._available()
                delay = self._next - time.monotonic()
                if delay > 0:
                    await asyncio.sleep(delay)
                self._available()
                if identity != _identity(self.cookie_file):
                    raise UserError("登录状态刚刚更新，请重新查询。")
                self._next = time.monotonic() + self.interval
            try:
                async with self.http.stream(
                    "GET",
                    self.base + path,
                    params=params,
                    headers={
                        **({"Cookie": cookie} if cookie is not None else {}),
                        "Accept": "text/html",
                        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    },
                    timeout=10,
                    follow_redirects=False,
                ) as response:
                    if response.status_code in (401, 403) or response.is_redirect:
                        self._deny(identity, _denial(response))
                    if response.status_code == 429:
                        self._rate_limited(response)
                    if response.status_code == 404:
                        raise ProfileUnavailable("未找到该玩家，请核对十位玩家 ID。")
                    if 400 <= response.status_code < 500:
                        raise UserError("战绩查询被拒绝，请确认资料的访问权限。")
                    if not response.is_success:
                        delay = retry_delay(response, default=20, minimum=20)
                        self._backoff = max(self._backoff, time.monotonic() + delay)
                        if self.browser_session and response.status_code in (502, 503, 504):
                            raise _PageUnavailable("官网暂时无法返回战绩，请稍后再试。")
                        raise TemporaryFailure("战绩服务暂时不可用，请稍后再试。")
                    content = await read_bytes(response, _DATA_LIMIT)
                    if issued is not None:
                        issued.extend(response.cookies.jar)
                raw = await asyncio.get_running_loop().run_in_executor(
                    None, next_data, content.decode("utf-8")
                )
            except (httpx.HTTPError, OSError):
                self._backoff = max(self._backoff, time.monotonic() + 15)
                raise TemporaryFailure("战绩服务连接超时或不可用，请稍后再试。") from None
            except ResponseTooLarge:
                raise UserError("战绩页面过大，本次未能读取。") from None
            except (UnicodeError, ValueError, RecursionError):
                raw = None
            if identity != _identity(self.cookie_file):
                raise UserError("登录状态刚刚更新，请重新查询。")
            if not raw:
                self._invalid_until = time.monotonic() + 30
                raise UserError("未能读取战绩页面，请稍后再试或检查登录状态。")
            status = access_status(raw)
            if status == 429:
                self._rate_limited(response)
            if status in (401, 403):
                self._deny(identity, _FORBIDDEN if status == 403 else _LOGIN)
            return raw

    def _validate(self, sid):
        if not valid_player_id(sid):
            raise UserError("玩家 ID 应为十位数字。")
        if not _valid_base(self.base):
            raise UserError("战绩服务地址配置有误，请管理员检查。")

    async def verify_profile(self, sid, header):
        """Validate a candidate in memory, using exactly the service's profile request."""
        self._validate(sid)
        if self.browser_session:
            raise UserError("请直接在战绩专用窗口验证登录。")
        probe = BucklerClient(self.http, base=self.base, cookie_file=self.cookie_file)
        raw = await probe._page("/profile/" + sid, header, _identity(self.cookie_file))
        if not _identifies(raw, sid) or not _parse(raw, sid):
            raise ProfileUnavailable("无法核实这次登录对应的玩家资料。")
        return True

    async def fetch(self, sid, *, include_matches=True):
        self._validate(sid)
        await self.recover_login()
        self._available()
        identity = _identity(self.cookie_file)
        if self._renew and (not identity or time.time() - identity[0] / 1e9 >= _SESSION_RECHECK):
            await self._try_renew(identity)
        with self._rotation.reading():
            try:
                return await self._fetch(sid, include_matches)
            except AccessDenied:
                if self.rejection_message != _LOGIN or not await self._try_renew(self._rejected):
                    raise
                return await self._fetch(sid, include_matches)

    async def _fetch(self, sid, include_matches):
        self._available()
        identity = _identity(self.cookie_file)
        cookie = None
        if self.browser_session:
            if identity is None:
                raise UserError("专用会话未启用，请管理员打开战绩登录助手。")
        else:
            try:
                header = _read_cookie(self.cookie_file)
            except UserError:
                if not await self._try_renew(identity):
                    raise
                identity = _identity(self.cookie_file)
                header = _read_cookie(self.cookie_file)
            cookie = self._rotation.current(identity, header)
        issued = [] if self._rotate else None
        path = "/profile/" + sid
        retried = False

        async def read_page(url, params=None, *, issued=None):
            # A single retry budget covers the entire lookup. Keep the pages
            # already read. Never replay a denial, a redirect or a throttled request.
            nonlocal retried
            try:
                return await self._page(url, cookie, identity, params, issued=issued)
            except _PageUnavailable:
                delay = max(0, self._backoff - time.monotonic())
                if retried or delay > 30:
                    raise
                retried = True
                advance("官网暂时无响应，稍后会重试当前页一次", player=True)
                await asyncio.sleep(delay)
                if identity != _identity(self.cookie_file):
                    raise UserError("登录状态刚刚更新，请重新查询。") from None
                advance("正在重试刚才未能读取的页面", player=True)
                return await self._page(url, cookie, identity, params, issued=issued)

        advance("正在读取玩家资料", player=True)
        raw = await read_page(path, issued=issued)
        data = _parse(raw, sid)
        if not data:
            raise ProfileUnavailable("没有匹配的玩家资料，请核对 ID 和资料公开状态。")
        play = page_props(raw)["play"]
        seasons = play.get("season_ids")
        if isinstance(seasons, list) and seasons:
            current = play.get("current_season_id", seasons[0])
            recent = [s for s in seasons if type(s) is int and s != current and s >= 0][:3]
            try:
                for number, season in enumerate(recent, 1):
                    advance(f"正在核对历史赛季，第 {number}/{len(recent)} 页", player=True)
                    past = _parse(await read_page(path, {"season": season}), sid)
                    if past:
                        merge_season(data, past)
                    else:
                        data.note = "历史赛季数据不完整"
            except UserError:
                data.note = "历史赛季数据不完整"
        if include_matches:
            try:
                await self._matches(data, path, read_page)
            except UserError:
                data.note = " · ".join(filter(None, [data.note, "近期对局未完整加载"]))
        if self.rejected:
            raise AccessDenied(self.rejection_message)
        if identity != _identity(self.cookie_file):
            raise UserError("登录状态刚刚更新，请重新查询。")
        if issued is not None and _identifies(raw, sid):
            self._rotation.accept(identity, cookie, issued)
        return data

    async def _matches(self, data, path, read_page):
        seen = set()
        for page in range(1, 4):
            advance(f"正在读取近期对局，第 {page} 页", player=True)
            raw = await read_page(path + "/battlelog", {"page": page} if page > 1 else None)
            records = page_props(raw).get("replay_list")
            if not isinstance(records, list) or not _identifies(raw, data.player_id, allow_legacy=True):
                raise UserError("近期对局不可用。")
            count = len(data.recent_matches)
            for row in records:
                if not isinstance(row, dict):
                    continue
                match = parse_match(row, data.player_id)
                if match is None:
                    continue
                key = row.get("replay_id")
                if key is not None:
                    key = str(key)
                    if key in seen:
                        continue
                    seen.add(key)
                data.recent_matches.append(match)
                if len(data.recent_matches) == 30:
                    return
            if len(records) < 10 or len(data.recent_matches) == count:
                break


class PlayerService:
    """Share work across users. A caller timeout cannot cancel other users' requests."""

    def __init__(self, upstream, db, *, live=False, browser=None):
        if browser is not None:
            from src.buckler.browser import ActiveProfiles
            upstream = ActiveProfiles(upstream, browser)
        self.upstream = upstream
        self.db = db
        self.live = live
        self._pending = {}
        self._limit = asyncio.Semaphore(3)
        self._summaries = OrderedDict()

    async def get(self, sid, *, refresh=False, include_matches=True):
        if not valid_player_id(sid):
            raise UserError("玩家 ID 应为十位数字。")
        if isinstance(self.upstream, BucklerClient) and self.upstream.rejected:
            await self.upstream.recover_login()
        self._check_access()
        refresh = self.live or refresh
        key = sid, refresh, include_matches
        job = self._pending.get(key)
        if job is None or job.done():
            job = asyncio.create_task(self._load(sid, refresh, include_matches))
            self._pending[key] = job

            def done(task):
                if self._pending.get(key) is task:
                    self._pending.pop(key, None)
                if not task.cancelled():
                    task.exception()

            job.add_done_callback(done)
        else:
            advance("正在等待同一玩家的实时战绩", player=True)
        data = await asyncio.shield(job)
        # Another request may have received an explicit denial while we read SQLite.
        self._check_access()
        return data

    def _check_access(self):
        if getattr(self.upstream, "rejected", False) is True:
            raise AccessDenied(getattr(self.upstream, "rejection_message", _LOGIN))

    async def _read(self, sid, max_age):
        try:
            row = await self.db.cached(sid, max_age=max_age)
            if row and row.get("format") == _CACHE_FORMAT:
                return PlayerData.from_dict(row.get("player"), sid)
        except (ValueError, TypeError, KeyError, sqlite3.Error):
            _LOG.warning("player_cache_read_failed")
        return None

    async def _load(self, sid, refresh, include_matches):
        if not refresh:
            if not include_matches:
                stamp, summary = self._summaries.get(sid, (0, None))
                if summary is not None and stamp > time.monotonic():
                    self._summaries.move_to_end(sid)
                    return summary
            cached = await self._read(sid, CACHE_TTL)
            if cached is not None:
                return cached
        try:
            async with self._limit:
                data = await asyncio.wait_for(
                    self.upstream.fetch(sid, include_matches=include_matches), 145 if self.live else 38
                )
            if not data or data.player_id != sid:
                raise ProfileUnavailable("无法核实本次返回的玩家资料。")
        except ProfileUnavailable:
            self._summaries.pop(sid, None)
            try:
                await self.db.evict(sid)
            except sqlite3.Error:
                _LOG.warning("player_cache_delete_failed")
            raise
        except (TemporaryFailure, asyncio.TimeoutError) as exc:
            if not refresh:
                cached = await self._read(sid, 86400)
                if cached is not None:
                    cached.note = "实时查询不可用 · 正在显示缓存"
                    return cached
            if isinstance(exc, UserError):
                raise
            raise UserError("战绩查询超时，请稍后再试。") from None
        if self.live:
            return data
        self._summaries.pop(sid, None)
        if not include_matches and not data.note and data.characters:
            # A lightweight weekly request must never overwrite a full dashboard cache.
            self._summaries[sid] = (time.monotonic() + 300, data)
            if len(self._summaries) > 256:
                self._summaries.popitem(last=False)
        if include_matches and not data.note:
            try:
                cached = asdict(data)
                for match in cached["recent_matches"]:
                    match["opponent_name"] = ""
                await self.db.cache(sid, {"format": _CACHE_FORMAT, "player": cached})
            except (ValueError, TypeError, sqlite3.Error):
                _LOG.warning("player_cache_write_failed")
        return data

    async def close(self):
        jobs = list(self._pending.values())
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)


async def fetch_player_data(sf6_id):
    """Compatibility for standalone callers. The service shares one client across queries."""
    async with httpx.AsyncClient(verify=ssl.create_default_context(), trust_env=False) as http:
        return await asyncio.wait_for(BucklerClient(http).fetch(sf6_id), 38)
