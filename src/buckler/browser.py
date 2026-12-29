"""Optional, explicit WebView2 session. Only an isolated app profile and private pipes."""

import asyncio
import hashlib
import os
import re
from pathlib import Path

import httpx

from src.buckler import parser
from src.buckler.session_store import identity
from src.config import DATA_DIR, ROOT_DIR
from src.messaging import UserError


def _view_executable():
    # Keep running windows intact during a source upgrade. The installer uses the same revision.
    source = ROOT_DIR / "tools" / "buckler_view" / "Program.cs"
    try:
        version = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
    except OSError:
        version = "unavailable"
    return ROOT_DIR / "build" / "buckler_view" / version / "BucklerView.exe"


EXECUTABLE = _view_executable()
STATE = DATA_DIR / "buckler_view"
ENABLED = STATE / "browser.enabled"
_LIMIT = 12 * 1024 * 1024
_PATH = re.compile(r"/6/buckler/profile/([0-9]{10})(/battlelog)?")
_BAD = "战绩浏览器只支持官网资料和近期对局查询。"


def browser_enabled(marker=ENABLED):
    stamp = identity(marker)
    if stamp is None or stamp[1] != 41:
        return False
    try:
        return bool(re.fullmatch(rb"webview2-[0-9a-f]{32}", marker.read_bytes()))
    except OSError:
        raise UserError("无法读取战绩会话状态，请管理员检查登录助手。") from None


def session_status(cookie_file, marker=ENABLED, exe=EXECUTABLE):
    if browser_enabled(marker):
        if not exe.is_file():
            return "专用窗口未安装或已更新，请运行 tools/install_buckler_view.ps1"
        return "专用窗口已启用，未联网校验"
    if Path(cookie_file).is_file():
        return "文件就绪，未联网校验"
    return "请先在战绩登录助手中验证官网会话"


def browser_command(request):
    """Do not send HTTP requests, headers or arbitrary URLs through the browser channel."""
    url = request.url
    if (request.method != "GET" or url.scheme != "https" or url.host != "www.streetfighter.com"
            or url.port not in (None, 443) or url.userinfo or url.fragment
            or "cookie" in request.headers or "authorization" in request.headers):
        raise UserError(_BAD)
    match = _PATH.fullmatch(url.path)
    if not match:
        raise UserError(_BAD)
    sid, matches = match.groups()
    if not url.query:
        return "matches %s 1" % sid if matches else "profile " + sid
    pattern = rb"page=([1-3])" if matches else rb"season=([0-9]{1,8})"
    value = re.fullmatch(pattern, url.query)
    if not value:
        raise UserError(_BAD)
    return " ".join(("matches" if matches else "season", sid, value[1].decode("ascii")))


def verify_document(sid, payload):
    """The native window and the ordinary HTTP client must agree on identity."""
    try:
        if not isinstance(sid, str) or not re.fullmatch("[0-9]{10}", sid) or len(payload) > _LIMIT:
            return False
        raw = parser.next_data(payload.decode("utf-8"))
        return bool(raw and parser.profile_matches(raw, sid) and parser.parse_profile(raw, sid))
    except (ValueError, TypeError, RecursionError, UnicodeError, AttributeError):
        return False


class BrowserTransport(httpx.AsyncBaseTransport):
    """Reuse the existing HTTP status policy, parsing, deadlines and service admission."""

    def __init__(self, request):
        self.request = request

    async def handle_async_request(self, request):
        status, body = await self.request(browser_command(request))
        return httpx.Response(status, content=body, headers={"Content-Type": "application/json"})


async def _packet(reader):
    line = await reader.readline()
    head = re.fullmatch(rb"([1-5][0-9]{2}) ([0-9]{1,8})\n", line)
    if not head or int(head[2]) > _LIMIT:
        raise ValueError("invalid_browser_packet")
    status, size = int(head[1]), int(head[2])
    return status, await reader.readexactly(size)


async def _launch(mode, folder):
    if os.name != "nt" or not EXECUTABLE.is_file():
        raise UserError("未安装战绩专用窗口。请先运行 tools/install_buckler_view.ps1。")
    # Keep credentials and process-level WebView2 overrides out of the helper.
    env = {key: value for key, value in os.environ.items() if key.upper() in {
        "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA",
        "APPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432",
        "HOMEDRIVE", "HOMEPATH", "USERNAME", "USERDOMAIN", "COMPUTERNAME",
    }}
    folder.mkdir(exist_ok=True, parents=True)
    return await asyncio.create_subprocess_exec(
        str(EXECUTABLE), mode, os.fspath(folder.resolve()), cwd=str(EXECUTABLE.parent),
        env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=65536,
    )


async def _close(proc):
    if proc is None:
        return
    if proc.stdin:
        proc.stdin.close()
    try:
        await asyncio.wait_for(proc.wait(), timeout=4)
    except asyncio.TimeoutError:
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()


class BrowserWorker:
    """One in-order page load at a time. Never replay a failed or cancelled request."""

    def __init__(self, *, state=STATE):
        self.state = Path(state)
        self.lock = asyncio.Lock()
        self.process = None
        self.version = None

    async def request(self, command):
        async with self.lock:
            try:
                return await asyncio.wait_for(self._exchange(command), 24)
            except (asyncio.TimeoutError, OSError, EOFError, ValueError):
                await self.close()
                raise httpx.TransportError("browser_unavailable") from None
            except BaseException:
                await self.close()
                raise

    async def _exchange(self, command):
        if not re.fullmatch(r"(?:profile [0-9]{10}|matches [0-9]{10} [1-3]|season [0-9]{10} [0-9]{1,8})", command):
            raise UserError(_BAD)
        version = identity(self.state / "browser.enabled")
        if not version:
            raise UserError("请先通过战绩登录助手启用专用窗口。")
        if self.process and (self.process.returncode is not None or self.version != version):
            await self.close()
        if self.process is None:
            self.process = await _launch("serve", self.state / "account")
            self.version = version
        self.process.stdin.write((command + "\n").encode("ascii"))
        await self.process.stdin.drain()
        return await _packet(self.process.stdout)

    async def close(self):
        previous, self.process = self.process, None
        await _close(previous)


def enable_session(payload, marker, previous):
    """Store a generation marker only after validating the selected fighter."""
    from uuid import uuid4
    from src.buckler.session_store import write_header

    try:
        if len(payload) > _LIMIT:
            return False
        data = parser.next_data(payload.decode("utf-8"))
        sid = parser.player_id_text(parser.page_props(data).get("sid"))
        if not verify_document(sid, payload):
            return False
        return write_header(Path(marker), "webview2-" + uuid4().hex, previous)
    except (OSError, ValueError, RecursionError, TypeError):
        return False


async def _check_profile(state, sid):
    """Load a fresh official profile in a sibling view without navigating the owner's tab."""
    if not isinstance(sid, str) or not re.fullmatch("[0-9]{10}", sid):
        raise ValueError("invalid_profile")
    probe = await _launch("verify", state / "account")
    try:
        probe.stdin.write(("profile " + sid + "\n").encode("ascii"))
        await probe.stdin.drain()
        return await asyncio.wait_for(_packet(probe.stdout), 24)
    finally:
        await _close(probe)


async def _login_exchange(proc, state, previous, cancelled):
    marker = state / "browser.enabled"

    def stopped():
        return cancelled is not None and cancelled.is_set()

    async def notify(message):
        proc.stdin.write(message + b"\n")
        await proc.stdin.drain()

    while not stopped():
        code, selected = await _packet(proc.stdout)
        if code != 202 or not re.fullmatch(rb"[0-9]{10}", selected) or stopped():
            return False
        sid = selected.decode("ascii")
        try:
            status, data = await _check_profile(state, sid)
        except (asyncio.TimeoutError, EOFError, OSError, ValueError, UserError):
            status, data = 503, b""
        if stopped():
            return False
        if status != 200 or not verify_document(sid, data):
            reason = {401: b"login", 403: b"denied", 429: b"limited", 302: b"redirect",
                      200: b"mismatch", 404: b"missing", 422: b"invalid"}.get(status, b"unavailable")
            await notify(reason)
            continue
        # The owner may have left the page or closed the window during the read.
        await notify(b"ready")
        check, current = await _packet(proc.stdout)
        if stopped():
            return False
        if check != 204 or current != selected:
            await notify(b"changed")
            continue
        if not enable_session(data, marker, previous):
            fresh = identity(marker)
            await notify(b"storage" if fresh == previous else b"changed")
            previous = fresh
            continue
        # Only a successfully committed generation may dismiss the owner's window.
        try:
            await notify(b"saved")
        except OSError:
            pass
        return True
    return False


async def login_in_window(*, state=STATE, cancelled=None):
    """Keep the same login page open across failed checks until the user cancels."""
    previous = identity(state / "browser.enabled")
    proc = await _launch("login", state / "account")
    try:
        result = asyncio.create_task(_login_exchange(proc, state, previous, cancelled))
        try:
            while not result.done():
                await asyncio.wait([result], timeout=0.3)
                if cancelled and cancelled.is_set():
                    return False
            return result.result()
        finally:
            if not result.done():
                result.cancel()
            await asyncio.gather(result, return_exceptions=True)
    except (EOFError, OSError, ValueError):
        return False
    finally:
        await _close(proc)


class BrowserProfiles:
    """Create the private transport only for the first explicitly enabled query."""

    def __init__(self, *, state=STATE):
        self.worker = BrowserWorker(state=state)
        self.http = self.client = None

    @property
    def rejected(self):
        return self.client is not None and self.client.rejected

    @property
    def rejection_message(self):
        return self.client.rejection_message if self.client else ""

    async def fetch(self, sid, *, include_matches=True):
        if self.client is None:
            from src.buckler.client import BucklerClient
            self.http = httpx.AsyncClient(transport=BrowserTransport(self.worker.request), trust_env=False)
            self.client = BucklerClient(
                self.http, cookie_file=self.worker.state / "browser.enabled", browser_session=True
            )
        return await self.client.fetch(sid, include_matches=include_matches)

    async def close(self):
        try:
            if self.http:
                await self.http.aclose()
        finally:
            self.http = self.client = None
            await self.worker.close()


class ActiveProfiles:
    """An explicit user choice is sticky. A failed request never changes the route."""

    def __init__(self, direct, browser, marker=ENABLED):
        self.direct = direct
        self.browser = browser
        self.marker = marker

    def _selected(self):
        return self.browser if browser_enabled(self.marker) else self.direct

    @property
    def rejected(self):
        return self._selected().rejected

    @property
    def rejection_message(self):
        return self._selected().rejection_message

    async def fetch(self, sid, *, include_matches=True):
        stamp = identity(self.marker)
        data = await self._selected().fetch(sid, include_matches=include_matches)
        if stamp != identity(self.marker):
            raise UserError("战绩会话刚刚切换，请重新查询。")
        return data
