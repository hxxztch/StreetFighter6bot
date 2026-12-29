"""The Capcom session entrypoint must keep the previous state on every failed verification."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

from src.buckler import session


class Login(IsolatedAsyncioTestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)
        self.file = self.folder / "cookie.txt"
        self.session = self.folder / "profile"
        self.session.mkdir()
        self.file.write_text("keep", encoding="utf8")
        self.target = session.BUCKLER + "/profile/1000000001"
        self.ok = True
        self.bad_link = None
        self.navigations = []
        self.context = AsyncMock()
        self.page = AsyncMock()
        self.page.url = "about:blank"
        self.page.evaluate.return_value = True

        async def goto(url, **kw):
            self.navigations.append(url)
            self.page.url = (self.bad_link or self.target) if "profile" in url else url
            return SimpleNamespace(ok=self.ok)

        self.page.goto.side_effect = goto
        self.context.pages = [self.page]
        self.cookies = [
            {"name": "test", "value": "demo", "domain": ".streetfighter.com"},
            {"name": "foreign", "value": "omit", "domain": "another.invalid"},
        ]
        self.context.cookies.return_value = self.cookies
        self.engine = MagicMock()
        self.engine.chromium.launch_persistent_context = AsyncMock(return_value=self.context)
        self.browser = MagicMock()
        self.browser.return_value.__aenter__.return_value = self.engine
        self.prompt = MagicMock(return_value="")
        for change in (
            patch.object(session, "SESSION_DIR", self.session),
            patch.object(session, "BUCKLER_COOKIE_FILE", self.file),
            patch("playwright.async_api.async_playwright", self.browser),
            patch("builtins.input", self.prompt),
        ):
            change.start()
            self.addCleanup(change.stop)

    async def test_C187_refresh_no_existing_directory_never_launches(self):
        self.session.rmdir()
        self.assertFalse(await session.setup(interactive=False))
        self.browser.assert_not_called()
        self.assertFalse(self.session.exists())

    async def test_C188_successful_refresh_uses_verified_profile_and_atomic_destination(self):
        self.assertTrue(await session.setup(interactive=False))
        self.context.close.assert_awaited_once()
        self.assertEqual(self.file.read_text(encoding="utf8"), "test=demo")
        self.prompt.assert_not_called()
        self.context.cookies.assert_awaited_once_with([self.target])
        self.assertTrue(self.engine.chromium.launch_persistent_context.await_args.kwargs["headless"])

    async def test_C189_stale_tab_no_longer_authorized_cannot_overwrite_working_cookie(self):
        old = AsyncMock()
        old.url = self.target
        old.evaluate.return_value = True
        old.goto.return_value = SimpleNamespace(ok=False)
        self.context.pages.append(old)
        self.assertFalse(await session.setup(interactive=False))
        self.assertEqual(self.file.read_text(encoding="utf8"), "keep")
        self.context.cookies.assert_not_called()
        self.context.close.assert_awaited_once()

    async def test_C190_invalid_context_or_false_profile_never_saved(self):
        for url in (
            "https://example.invalid/6/buckler/profile/1000000001",
            session.BUCKLER + "/profile-card",
            session.BUCKLER + "/auth/login",
        ):
            self.bad_link = url
            self.assertFalse(await session.setup(interactive=False))
        self.page.evaluate.return_value = False
        self.bad_link = None
        self.assertFalse(await session.setup(interactive=False))
        self.assertEqual(self.file.read_text(encoding="utf8"), "keep")
        self.context.cookies.assert_not_called()

    async def test_C191_explicit_interactive_mode_prompts_and_always_closes(self):
        self.page.evaluate.side_effect = RuntimeError("browser closed")
        with self.assertRaises(RuntimeError):
            await session.setup(interactive=True)
        self.context.close.assert_awaited_once()
        self.prompt.assert_called_once()
        self.assertFalse(self.engine.chromium.launch_persistent_context.await_args.kwargs["headless"])
        self.assertEqual(self.file.read_text(encoding="utf8"), "keep")

    async def test_C192_cookie_size_and_control_bytes_cannot_destroy_previous_session(self):
        for entry in [
            dict(name="bad name", value="bad"),
            dict(name="x", value="a\x00b"),
            dict(name="bad=key", value="x"),
            dict(name="id", value="X" * 65536),
        ]:
            self.assertFalse(
                session.save_cookies([dict(domain="www.streetfighter.com", **entry)], self.file)
            )
            self.assertEqual(self.file.read_text(encoding="utf8"), "keep")

    async def test_C193_failed_atomic_cookie_replace_leaves_no_temporary_copy(self):
        with patch.object(session.os, "replace", side_effect=PermissionError()):
            with self.assertRaises(PermissionError):
                session.save_cookies(self.cookies, self.file)
        self.assertEqual(self.file.read_text(encoding="utf8"), "keep")
        self.assertEqual(set(self.folder.iterdir()), {self.session, self.file})
