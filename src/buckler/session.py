"""Explicit Capcom session setup. Never run an interactive browser from message handlers."""

import asyncio
import os
import re
import ssl
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from src.buckler.client import BucklerClient
from src.buckler.session_store import cookie_header, identity, write_header
from src.config import BUCKLER_COOKIE_FILE, DATA_DIR, ensure_environment
from src.messaging import UserError

SESSION_DIR = DATA_DIR / "buckler_session"
BUCKLER = "https://www.streetfighter.com/6/buckler"


def save_cookies(cookies, target=None):
    target = Path(target) if target is not None else BUCKLER_COOKIE_FILE
    return write_header(target, cookie_header(cookies), identity(target))


_PROFILE_ENTRY = BUCKLER + "/zh-hans/profile/auth"
_PROFILE_PATH = re.compile(r"/6/buckler/(?:[a-z]{2}(?:-[a-z]{2,4})?/)?profile/[0-9]{10}/?")


def profile_url(url):
    """Only a numeric fighter page on the official origin, without season or fragments."""
    try:
        uri = urlsplit(url)
    except (ValueError, TypeError):
        return None
    if uri.scheme == "https" and uri.netloc == "www.streetfighter.com" and _PROFILE_PATH.fullmatch(uri.path):
        return "https://www.streetfighter.com" + uri.path.rstrip("/")
    return None


async def verify_profile(sid, header):
    # A signed-in tab alone doesn't establish that the service can use the new session.
    async with httpx.AsyncClient(verify=ssl.create_default_context(), trust_env=False) as http:
        return await BucklerClient(http, cookie_file=BUCKLER_COOKIE_FILE).verify_profile(sid, header)


def _navigate_ok(response, report):
    if response and response.ok:
        return True
    status = getattr(response, "status", None)
    if status == 403:
        report("Buckler 拒绝了浏览器访问（403）。请确认官网可用，暂时不要反复登录。")
    elif status == 429:
        report("Buckler 正在限流，请稍后再试。")
    else:
        report("未能打开 Buckler 资料页，请检查官网和登录状态。")
    return False


async def _verified_page(context, interactive, report):
    from playwright.async_api import TimeoutError as BrowserTimeout

    page = next((p for p in context.pages if profile_url(p.url)), None)
    if page is None:
        page = context.pages[0] if context.pages else await context.new_page()
        response = await page.goto(_PROFILE_ENTRY, timeout=15000, wait_until="domcontentloaded")
        if not _navigate_ok(response, report):
            return None
    if interactive:
        await asyncio.get_running_loop().run_in_executor(
            None, input, "请在专用窗口登录 Capcom ID，点「资料」。看到玩家战绩后，回到这里按回车。"
        )
        page = next((p for p in context.pages if profile_url(p.url)), page)
    if not profile_url(page.url) and page.url.rstrip("/") == _PROFILE_ENTRY:
        try:
            await page.wait_for_url(
                lambda url: bool(profile_url(url)), timeout=5500, wait_until="domcontentloaded"
            )
        except BrowserTimeout:
            pass
    target = profile_url(page.url)
    if not target:
        report("还没有进入玩家资料页。请在专用窗口登录并打开「资料」。")
        return None
    # Never accept stale tab contents, a login redirect or another player's data.
    response = await page.goto(target, timeout=12000, wait_until="domcontentloaded")
    if not _navigate_ok(response, report):
        return None
    current = profile_url(page.url)
    sid = target.rsplit("/", 1)[-1]
    if not current or current.rsplit("/", 1)[-1] != sid:
        report("资料页已跳转，请确认 Capcom 登录状态。")
        return None
    loaded = await page.evaluate("""sid => {
        const raw = document.getElementById('__NEXT_DATA__')?.textContent
        if (!raw) return false
        const data = JSON.parse(raw)
        const props = data?.props?.pageProps
        const player = props?.fighter_banner_info?.personal_info
        const ids = [player?.short_id, data?.query?.sid].filter(v => v != null)
        return Boolean(player?.fighter_id && props?.play && ids.length &&
                       ids.every(v => String(v) === sid))
    }""", sid)
    if not loaded or profile_url(page.url) != current:
        report("资料未加载或身份不一致，请保持玩家资料页打开。")
        return None
    return current


async def setup(interactive=True, *, verify=None, report=None):
    """Refresh the dedicated browser context only. A failed check preserves the current file."""
    from playwright.async_api import async_playwright

    ensure_environment()
    report = report or (lambda message: None)
    original = identity(BUCKLER_COOKIE_FILE)
    if not interactive and not SESSION_DIR.is_dir():
        report("尚未创建专用会话，请先运行一次战绩登录助手。")
        return False
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as engine:
        context = await engine.chromium.launch_persistent_context(
            os.fspath(SESSION_DIR), headless=not interactive
        )
        try:
            url = await _verified_page(context, interactive, report)
            if not url:
                return False
            cookies = await context.cookies([BUCKLER + "/profile/" + url.rsplit("/", 1)[-1]])
        finally:
            await context.close()

    header = cookie_header(cookies)
    if not header:
        report("没有可用的 Buckler 登录信息。")
        return False
    if verify:
        try:
            if not await verify(url.rsplit("/", 1)[-1], header):
                report("战绩客户端未能验证这次登录。")
                return False
        except UserError as exc:
            report("浏览器已打开资料，但战绩客户端验证失败。" + str(exc))
            return False
    if not write_header(BUCKLER_COOKIE_FILE, header, original):
        report("登录文件已由其他进程更新，本次不会覆盖。")
        return False
    return True


async def renew_session():
    """Service-only entrypoint. No prompts, passwords or personal browser profiles."""
    return await setup(interactive=False, verify=verify_profile)


async def refresh_cookie():
    if await renew_session():
        return BUCKLER_COOKIE_FILE.read_text(encoding="utf8").strip()
    return None
