"""Isolated Buckler login and service renewal. No live browser or account."""
import asyncio
import json
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from src.buckler import client, session
from src.messaging import UserError


SID = "1000000001"
OTHER = "1000000002"
BASE = "https://www.streetfighter.com/6/buckler"
TARGET = BASE + "/profile/" + SID
LOCALIZED = BASE + "/zh-hans/profile/" + SID


def response(sid=SID):
    props = {"fighter_banner_info": {"personal_info": {"fighter_id": "Sample", "short_id": sid}},
             "play": {"battle_stats": {}}}
    raw = json.dumps({"props": {"pageProps": props}, "query": {"sid": sid}})
    return httpx.Response(200, text='<script id="__NEXT_DATA__">' + raw + '</script>')


class Access(IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.file = self.directory / "session.txt"
        self.file.write_text("sample=old", encoding="utf8")
        self.page = AsyncMock()
        self.page.url = "about:blank"
        self.page.evaluate.return_value = True
        self.landing = LOCALIZED
        self.status = 200
        self.context = AsyncMock()
        self.context.pages = [self.page]
        self.context.cookies.return_value = [
            dict(name="sample", value="new", domain=".streetfighter.com"),
            dict(name="ignored", value="foreign", domain=".example.invalid"),
        ]

        async def visit(url, **kw):
            self.page.url = url
            return SimpleNamespace(ok=self.status == 200, status=self.status)

        async def resolve(*a, **kw):
            self.page.url = self.landing

        self.page.goto.side_effect = visit
        self.page.wait_for_url.side_effect = resolve
        self.launch = AsyncMock(return_value=self.context)
        browser = MagicMock()
        browser.return_value.__aenter__.return_value.chromium.launch_persistent_context = self.launch
        for p in [
            patch.object(session, "SESSION_DIR", self.directory),
            patch.object(session, "BUCKLER_COOKIE_FILE", self.file),
            patch("playwright.async_api.async_playwright", browser),
            patch("builtins.input", return_value=""),
        ]:
            p.start()
            self.addCleanup(p.stop)
        self.check = AsyncMock(return_value=True)
        self.notes = []
        self.calls = []
        self.statuses = []

        async def answer(request):
            self.calls.append(request)
            if self.statuses:
                return self.statuses.pop(0)
            return response(request.url.path.split("/")[-1])

        self.http = httpx.AsyncClient(transport=httpx.MockTransport(answer))

    async def asyncTearDown(self):
        await self.http.aclose()

    def upstream(self, renew=None):
        return client.BucklerClient(self.http, cookie_file=self.file, interval=0, renew=renew)

    async def check_session(self):
        return await session.setup(interactive=False, verify=self.check, report=self.notes.append)

    def test_C316_localized_urls_are_bound_to_official_profile(self):
        for prefix in ("", "zh-hans/", "en/", "ja-jp/", "zh-hant/"):
            url = BASE + "/" + prefix + "profile/" + SID
            self.assertEqual(session.profile_url(url + "/?season=2#details"), url)
        for url in (TARGET.replace("https", "http"), TARGET.replace("www.", "fake@www."),
                    TARGET.replace(".com", ".com.evil.invalid"), TARGET + "/../login",
                    BASE + "/profile/auth", BASE + "/profile", BASE + "/not_a_locale/profile/" + SID,
                    TARGET + "0", "https://[", TARGET + "/battlelog"):
            self.assertIsNone(session.profile_url(url))

    async def test_C317_profile_entry_must_resolve_and_reload(self):
        self.assertTrue(await self.check_session())
        visited = [c.args[0] for c in self.page.goto.await_args_list]
        self.assertEqual(visited, [BASE + "/zh-hans/profile/auth", LOCALIZED])
        self.page.wait_for_url.assert_awaited_once()
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=new")
        self.check.assert_awaited_once_with(SID, "sample=new")
        self.assertTrue(self.launch.await_args.kwargs["headless"])
        self.context.close.assert_awaited_once()

    async def test_C318_no_cookie_export_on_stale_profile_or_refusal(self):
        for landing, status, valid in [(BASE+"/auth/login", 200, True), (LOCALIZED, 403, True),
                                       (LOCALIZED, 200, False)]:
            self.page.url = "about:blank"
            self.landing, self.status = landing, status
            self.page.evaluate.return_value = valid
            self.assertFalse(await self.check_session())
        self.context.cookies.assert_not_awaited()
        self.check.assert_not_awaited()
        self.assertTrue(any("403" in item for item in self.notes))
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=old")

    async def test_C319_service_probe_failure_and_concurrent_change_never_overwrite(self):
        self.page.url = LOCALIZED + "?season=1"
        self.check.side_effect = UserError("测试网站拒绝访问 403")
        self.assertFalse(await self.check_session())
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=old")
        self.assertEqual(self.page.goto.await_args.args[0], LOCALIZED)

        async def concurrent(*args):
            self.file.write_text("sample=manually-changed", encoding="utf8")
            return True

        self.check.side_effect = concurrent
        self.assertFalse(await self.check_session())
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=manually-changed")

    async def test_C320_denials_are_specific_and_block_all_cached_reads(self):
        for status, location, word in [(401, "", "登录"), (403, "", "403"),
                                       (302, BASE + "/zh-hans/auth/loginep", "登录"),
                                       (302, "https://another.invalid/auth/login?sample=private", "跳转")]:
            self.statuses.append(httpx.Response(status, headers={"location": location}))
            db = AsyncMock()
            upstream = self.upstream()
            service = client.PlayerService(upstream, db)
            for refresh in [True, False]:
                with self.assertRaisesRegex(UserError, word) as caught:
                    await service.get(SID, refresh=refresh)
                self.assertNotIn("private", str(caught.exception))
            db.cached.assert_not_called()
            await service.close()
        self.assertEqual(len(self.calls), 4)

    async def test_C321_one_renewal_across_players_then_retry_once(self):
        entered, resume = asyncio.Event(), asyncio.Event()

        async def renew():
            entered.set()
            await resume.wait()
            self.file.write_text("sample=new-session", encoding="utf8")
            return True

        self.statuses.append(httpx.Response(401))
        callback = AsyncMock(side_effect=renew)
        service = client.PlayerService(self.upstream(callback), AsyncMock())
        first = asyncio.create_task(service.get(SID, refresh=True, include_matches=False))
        await asyncio.wait_for(entered.wait(), 1)
        second = asyncio.create_task(service.get(OTHER, refresh=True, include_matches=False))
        await asyncio.sleep(0)
        resume.set()
        data = await asyncio.gather(first, second)
        self.assertEqual([x.player_id for x in data], [SID, OTHER])
        callback.assert_awaited_once()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[-1].headers["cookie"], "sample=new-session")
        await service.close()

    async def test_C322_silent_failure_cooled_down_and_manual_login_works(self):
        for exc in [None, RuntimeError("sensitive browser error"), asyncio.TimeoutError()]:
            callback = AsyncMock(return_value=False, side_effect=exc)
            upstream = self.upstream(callback)
            self.statuses.append(httpx.Response(302, headers={"location": "/6/buckler/auth/loginep"}))
            for _ in range(3):
                with self.assertRaisesRegex(UserError, "登录") as caught:
                    await upstream.fetch(SID, include_matches=False)
                self.assertNotIn("sensitive", str(caught.exception))
            callback.assert_awaited_once()
            self.file.write_text("sample=" + str(time.time_ns()) + str(exc is None), encoding="utf8")
            self.assertEqual((await upstream.fetch(SID, include_matches=False)).player_id, SID)

    async def test_C323_denial_throttle_untrusted_input_never_renew_or_replay(self):
        callback = AsyncMock()
        for status in [403, 302, 429]:
            self.statuses.append(httpx.Response(status, headers={"location": "https://outside.invalid/auth/login"}))
            upstream = self.upstream(callback)
            for _ in range(2):
                with self.assertRaises(UserError):
                    await upstream.fetch(SID)
        upstream = self.upstream(callback)
        with self.assertRaises(UserError):
            await upstream.fetch("abc")
        upstream.base = "https://outside.invalid"
        with self.assertRaises(UserError):
            await upstream.fetch(SID)
        self.assertEqual(len(self.calls), 3)
        callback.assert_not_awaited()

    async def test_C324_missing_and_old_session_can_recover_without_prompt(self):
        async def renew():
            self.file.write_text("sample=renewed", encoding="utf8")
            return True

        for missing in (True, False):
            if missing:
                self.file.unlink()
            else:
                os.utime(self.file, (1, 1))
            callback = AsyncMock(side_effect=renew)
            upstream = self.upstream(callback)
            for _ in range(2):
                self.assertEqual((await upstream.fetch(SID, include_matches=False)).player_id, SID)
            callback.assert_awaited_once()

    async def test_C325_candidate_probe_checks_identity_once_without_writing(self):
        upstream = self.upstream()
        for result in (response(OTHER), httpx.Response(200, text="sign in"), httpx.Response(403),
                       httpx.Response(302, headers={"location":"https://untrusted.invalid"})):
            self.statuses.append(result)
            with self.assertRaises(UserError):
                await upstream.verify_profile(SID, "sample=candidate")
        self.assertTrue(await upstream.verify_profile(SID, "sample=candidate"))
        self.assertEqual(len(self.calls), 5)
        for request in self.calls:
            self.assertEqual(str(request.url), TARGET)
            self.assertEqual(request.headers["cookie"], "sample=candidate")
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=old")

    def test_C326_cli_returns_actionable_safe_feedback_and_checks_service(self):
        import setup_session
        from contextlib import redirect_stdout
        from io import StringIO
        stream = StringIO()
        with patch("sys.argv", ["setup_session.py", "--refresh"]), redirect_stdout(stream):
            with patch.object(setup_session, "setup", AsyncMock(return_value=True)) as driver:
                self.assertEqual(setup_session.main(), 0)
                self.assertFalse(driver.await_args.kwargs["interactive"])
                self.assertIs(driver.await_args.kwargs["verify"], session.verify_profile)
            with patch.object(setup_session, "setup", AsyncMock(side_effect=RuntimeError("private"))):
                self.assertEqual(setup_session.main(), 1)
        self.assertNotIn("private", stream.getvalue())

    async def test_C327_running_service_uses_origin_rotation_without_browser(self):
        from src import service, runtime
        from src.config import Settings
        settings = Settings("official", "app", "token")
        with patch.object(service, "BucklerClient", side_effect=RuntimeError("wired")) as build:
            with patch.object(session, "setup", AsyncMock(return_value=True)) as setup:
                with self.assertRaisesRegex(RuntimeError, "wired"):
                    storage = SimpleNamespace(recent_messages=AsyncMock(return_value=[]))
                    await service.run(settings, runtime.Health(None, "official"), storage=storage)
                setup.assert_not_awaited()
                self.assertIsNone(build.call_args.kwargs.get("renew"))
                self.assertIs(build.call_args.kwargs["rotate"], True)
                self.launch.assert_not_called()

    async def test_C328_server_renewal_verified_by_next_normal_query_only(self):
        callback = AsyncMock()
        upstream = self.upstream(callback)
        issued = response()
        issued.headers["set-cookie"] = "sample=rotated; Secure; HttpOnly; Path=/6/buckler"
        self.statuses.append(issued)
        await upstream.fetch(SID, include_matches=False)
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=old")
        self.assertEqual(len(self.calls), 1)
        await upstream.fetch(OTHER, include_matches=False)
        self.assertEqual(self.calls[1].headers["cookie"], "sample=rotated")
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=rotated")
        self.assertEqual(len(self.calls), 2)
        callback.assert_not_awaited()

    async def test_C329_unsafe_changes_wrong_identity_and_denials_are_not_persisted(self):
        upstream = self.upstream(AsyncMock())
        for value in ("other=unrelated; Path=/", "sample=wrong; Domain=.example.invalid; Path=/",
                      "sample=wrong; Path=/6/buckler/other", "sample=; Max-Age=0; Path=/"):
            item = response()
            item.headers["set-cookie"] = value
            self.statuses.append(item)
            await upstream.fetch(SID, include_matches=False)
        bad = response(OTHER)
        bad.headers["set-cookie"] = "sample=wrong; Path=/"
        self.statuses.append(bad)
        with self.assertRaises(UserError):
            await upstream.fetch(SID, include_matches=False)
        self.assertTrue(all(r.headers["cookie"] == "sample=old" for r in self.calls))
        issued = response()
        issued.headers["set-cookie"] = "sample=next; Path=/"
        self.statuses.extend([issued, httpx.Response(403)])
        await upstream.fetch(SID, include_matches=False)
        with self.assertRaisesRegex(UserError, "403"):
            await upstream.fetch(SID, include_matches=False)
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=old")

    async def test_C330_pending_update_loses_to_manual_change_and_parallel_reads_complete(self):
        upstream = self.upstream(AsyncMock())
        issued = response()
        issued.headers["set-cookie"] = "sample=replace; Path=/"
        self.statuses.append(issued)
        await upstream.fetch(SID, include_matches=False)
        self.file.write_text("sample=manual", encoding="utf8")
        second = response()
        second.headers["set-cookie"] = "sample=second; Path=/"
        self.statuses.append(second)
        await upstream.fetch(SID, include_matches=False)
        self.assertEqual(self.calls[-1].headers["cookie"], "sample=manual")
        data = await asyncio.gather(*(upstream.fetch(s, include_matches=False) for s in (SID, OTHER, SID)))
        self.assertEqual(len(data), 3)
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=second")

    async def test_C331_real_sign_in_page_with_status_200_triggers_one_renewal(self):
        def renew():
            self.file.write_text("sample=confirmed", encoding="utf8")
            return True

        callback = AsyncMock(side_effect=renew)
        upstream = self.upstream(callback)
        self.statuses.append(httpx.Response(200, text='<script id="__NEXT_DATA__">{"page":"/profile/auth"}</script>'))
        self.assertEqual((await upstream.fetch(SID, include_matches=False)).player_id, SID)
        callback.assert_awaited_once()
        other = self.upstream(callback)
        self.statuses.append(httpx.Response(200, text="Unknown"))
        with self.assertRaises(UserError):
            await other.fetch(SID)
        callback.assert_awaited_once()

    async def test_C332_abort_or_bad_candidate_preserves_last_known_state(self):
        self.page.url = LOCALIZED
        self.check.return_value = False
        self.assertFalse(await self.check_session())
        self.check.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.check_session()
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=old")
        self.assertEqual(self.context.close.await_count, 2)
        self.file.unlink()
        callback = AsyncMock(return_value=False)
        upstream = self.upstream(callback)
        for _ in range(2):
            with self.assertRaises(UserError):
                await upstream.fetch(SID)
        callback.assert_awaited_once()
        self.assertEqual(self.calls, [])

    async def test_C333_rotation_permission_error_does_not_drop_a_valid_response(self):
        upstream = self.upstream(AsyncMock())
        issued = response()
        issued.headers["set-cookie"] = "sample=rotated; Path=/"
        self.statuses.append(issued)
        await upstream.fetch(SID, include_matches=False)
        with patch("os.replace", side_effect=PermissionError("private")) as replace:
            self.assertEqual((await upstream.fetch(SID, include_matches=False)).player_id, SID)
            replace.assert_called_once()
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=old")
        self.assertEqual(list(self.directory.iterdir()), [self.file])

    async def test_C334_profile_without_any_numeric_identity_cannot_confirm_session(self):
        upstream = self.upstream(AsyncMock())
        props = {"fighter_banner_info": {"personal_info": {"fighter_id": "Sample"}}, "play": {"wins": 1}}
        raw = json.dumps({"props": {"pageProps": props}})
        html = '<script id="__NEXT_DATA__">' + raw + '</script>'
        self.statuses.append(httpx.Response(200, text=html))
        with self.assertRaises(UserError):
            await upstream.verify_profile(SID, "sample=candidate")
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=old")

    async def test_C335_malformed_fresh_session_recovers_before_first_request(self):
        def recover():
            self.file.write_text("sample=recovered", encoding="utf8")
            return True

        self.file.write_text("# broken", encoding="utf8")
        restore = AsyncMock(side_effect=recover)
        self.assertEqual((await self.upstream(restore).fetch(SID, include_matches=False)).player_id, SID)
        restore.assert_awaited_once()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0].headers["cookie"], "sample=recovered")

    async def test_C336_later_denial_invalidates_even_a_successful_profile(self):
        upstream = self.upstream(AsyncMock())
        issued = response()
        issued.headers["set-cookie"] = "sample=next; Path=/"
        self.statuses.extend([issued, response(), httpx.Response(403)])
        await upstream.fetch(SID, include_matches=False)
        with self.assertRaisesRegex(UserError, "403"):
            await upstream.fetch(SID)
        self.assertEqual(self.file.read_text(encoding="utf8"), "sample=old")
        self.assertTrue(upstream.rejected)

    async def test_C337_old_response_does_not_reject_manual_replacement(self):
        async def changed(request):
            self.file.write_text("sample=manually-confirmed", encoding="utf8")
            return httpx.Response(401)

        callback = AsyncMock()
        async with httpx.AsyncClient(transport=httpx.MockTransport(changed)) as http:
            upstream = client.BucklerClient(http, cookie_file=self.file, interval=0, renew=callback)
            with self.assertRaisesRegex(UserError, "更新"):
                await upstream.fetch(SID, include_matches=False)
        self.assertFalse(upstream.rejected)
        callback.assert_not_awaited()
