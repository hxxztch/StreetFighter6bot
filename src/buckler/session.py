"""Explicit Capcom session setup. Never run an interactive browser from message handlers."""

import asyncio
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit

from src.config import BUCKLER_COOKIE_FILE, DATA_DIR, ensure_environment

SESSION_DIR = DATA_DIR / "buckler_session"
BUCKLER = "https://www.streetfighter.com/6/buckler"


def save_cookies(cookies, target=None):
    values = []
    for item in cookies:
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain", "")).lower().lstrip(".")
        name, value = item.get("name", ""), item.get("value", "")
        if (
            domain not in ("streetfighter.com", "www.streetfighter.com")
            or not isinstance(name, str)
            or not isinstance(value, str)
            or not re.fullmatch(r"[!#$%&'*+\-.^_\x60|~a-zA-Z0-9]+", name)
            or not re.fullmatch(r"[\x20-\x7e]+", value)
            or ";" in value
        ):
            continue
        values.append(f"{name}={value}")
    header = "; ".join(values)
    if not header or len(header) > 65536:
        return False
    target = Path(target) if target is not None else BUCKLER_COOKIE_FILE
    target.parent.mkdir(exist_ok=True, parents=True)
    temporary = None
    try:
        with NamedTemporaryFile(
            "w", encoding="utf8", dir=target.parent, prefix=".sf6-cookie-", suffix=".tmp", delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(header)
        os.replace(temporary, target)
        return True
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


async def setup(interactive=True):
    from playwright.async_api import async_playwright

    ensure_environment()
    if not interactive and not SESSION_DIR.is_dir():
        return False
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as engine:
        context = await engine.chromium.launch_persistent_context(
            str(SESSION_DIR), headless=not interactive
        )
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            response = await page.goto(BUCKLER, timeout=30000, wait_until="domcontentloaded")
            if interactive:
                await asyncio.get_running_loop().run_in_executor(
                    None, input, "在打开的浏览器中登录 Capcom ID，进入可查看的玩家资料页后回到这里按回车。"
                )
            elif response is None or not response.ok:
                return False
            # A previously opened tab can display a stale profile after sign-out.
            # Only export cookies after a fresh successful navigation on the trusted origin.
            profile = next((p for p in context.pages if p.url.startswith(BUCKLER + "/profile/")), page)
            target = BUCKLER + "/profile"
            if re.fullmatch(re.escape(target) + r"/[0-9]{10}/?", profile.url):
                target = profile.url
            response = await profile.goto(target, timeout=20000, wait_until="domcontentloaded")
            if not response or not response.ok:
                return False
            uri = urlsplit(profile.url)
            if (
                uri.scheme != "https"
                or uri.netloc != "www.streetfighter.com"
                or not re.fullmatch(r"/6/buckler/profile(?:/[0-9]{10})?/?", uri.path)
            ):
                return False
            loaded = await profile.evaluate("""() => {
                const raw = document.getElementById('__NEXT_DATA__')?.textContent
                const props = raw && JSON.parse(raw)?.props?.pageProps
                return Boolean(props?.fighter_banner_info?.personal_info?.fighter_id && props?.play)
            }""")
            if not loaded:
                return False
            return save_cookies(await context.cookies([profile.url]))
        finally:
            await context.close()


async def refresh_cookie():
    if await setup(interactive=False):
        return BUCKLER_COOKIE_FILE.read_text(encoding="utf8").strip()
    return None
