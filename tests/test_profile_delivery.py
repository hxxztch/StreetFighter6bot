"""Group command artwork, replay timestamps and receipt accounting, without live traffic."""

import asyncio
import base64
import io
import json
import time
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from PIL import Image

from src import official, runtime
from src.commands import Commands, FAST, action
from src.config import Settings
from src.messaging import DeliveryError, Disconnected, MAX_IMAGE, Message
from test_official import FakeSocket


def message(text):
    return Message("group", "sender", "event", text, mentioned=True)


class MediaPath(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.players = AsyncMock()
        self.storage = AsyncMock()
        self.app = Commands(Settings("official", app_id="1", secret="fixture"), self.storage, self.players,
                            model=Mock())
        self.health = SimpleNamespace(counts=Counter())

    async def test_C387_picture_guide_is_real_png_and_never_calls_player_lookup(self):
        plain = await self.app.execute(message("/help"), None)
        self.assertIsInstance(plain, str)
        self.assertIn("每周首次", plain)
        self.assertNotIn("weekrefresh", plain)
        art = await self.app.execute(message("/help 图片"), None)
        self.assertIsInstance(art, bytes)
        self.assertLessEqual(len(art), MAX_IMAGE)
        with Image.open(io.BytesIO(art)) as img:
            self.assertEqual(img.format, "PNG")
            self.assertEqual(img.width, 1440)
            self.assertLess(img.height, 2600)
            img.verify()
        self.players.get.assert_not_awaited()
        self.storage.binding.assert_not_awaited()

    async def test_C388_preflight_for_guide_uses_image_queue_and_respects_file_hold(self):
        msg = message("/help 图片")
        self.assertNotIn(action(msg)[0], FAST)
        self.assertIn(action(message("/help"))[0], FAST)
        self.assertEqual(action(message("/help_image")), ("", ""))
        link = AsyncMock()
        can_reply = Mock(side_effect=lambda m, media=False: not media)
        worker = runtime.Dispatcher(self.app, link, self.health, can_reply=can_reply)
        worker.submit(msg)
        self.assertEqual((worker.fast.qsize(), worker.slow.qsize()), (0, 1))
        worker.start()
        try:
            await asyncio.wait_for(worker.drain(), 3)
            link.send_image.assert_not_awaited()
            link.send_text.assert_awaited_once()
            self.assertEqual(self.health.counts["media_blocked"], 1)
        finally:
            await worker.close()

    async def test_C389_separate_render_upload_and_final_receipt_evidence(self):
        for response_kind in ("ok", "missing_reference", "missing_ack", "files_denied"):
            counters = self.health.counts
            counters.clear()
            calls = []
            async def respond(req):
                if req.url.path.endswith("/getAppAccessToken"):
                    return httpx.Response(200, json={"access_token": "test", "expires_in": 7200})
                obj = json.loads(req.content)
                methods = req.url.path.split("/")[-1]
                calls.append(methods)
                if methods == "files":
                    self.assertFalse(obj["srv_send_msg"])
                    self.assertTrue(base64.b64decode(obj["file_data"]).startswith(b"\x89PNG\r\n\x1a\n"))
                    if response_kind == "files_denied":
                        return httpx.Response(403)
                    info = " " if response_kind == "missing_reference" else "ok"
                    return httpx.Response(200, json={"file_info": info})
                self.assertEqual(obj["msg_id"], "event")
                self.assertEqual(obj["msg_seq"], 1)
                self.assertEqual(obj["msg_type"], 0 if response_kind == "files_denied" else 7)
                return httpx.Response(200, json={"id": "" if response_kind == "missing_ack" else "receipt"})
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
                api = official.OfficialAPI("1", "fixture", http, counters=counters)
                worker = runtime.Dispatcher(self.app, api, self.health)
                msg = message("/help 图片")
                if response_kind in ("missing_reference", "missing_ack"):
                    with self.assertRaises(DeliveryError):
                        await worker._run(msg, action(msg)[0])
                else:
                    await worker._run(msg, action(msg)[0])
            self.assertEqual(counters["image_ready"], 1)
            self.assertEqual(counters["image_uploaded"], int(response_kind in ("ok", "missing_ack")))
            self.assertEqual(counters["image_delivered"], int(response_kind == "ok"))
            self.assertEqual(counters["media_blocked"], int(response_kind == "files_denied"))
            self.assertEqual(calls, ["files"] if response_kind == "missing_reference" else ["files", "messages"])

    def test_C390_qq_repeated_command_hint_does_not_require_retyping_fighter_id(self):
        for cmd, text in (("bind", "1000000001"), ("dashboard", "1000000001"), ("weekly", "2"),
                          ("card", "1000000001")):
            self.assertEqual(action(message("/%s /%s %s" % (cmd, cmd, text))), (cmd, text))
        self.assertEqual(action(message("/ai /ai 我的问题")), ("ai", "/ai 我的问题"))
        self.assertEqual(action(message("/unbind /unbind")), ("unbind", "/unbind"))
        self.assertEqual(action(message("/bind /unbind")), ("bind", "/unbind"))


class EventTime(unittest.IsolatedAsyncioTestCase):
    def test_C391_exact_group_and_dm_window_is_expired_including_milliseconds(self):
        now = 1800000000
        for direct, window in ((False, 300), (True, 3600)):
            for mult in (1, 1000):
                with patch("time.time", return_value=now):
                    end = official._expiry((now - window) * mult, direct)
                    at = Message("g", "s", "m", "/help", expires_at=end)
                    self.assertTrue(at.expired())
                with patch("time.time", return_value=now - .001):
                    self.assertFalse(at.expired())

    async def test_C392_incomplete_replays_do_not_gain_a_new_passive_reply_window(self):
        def item(seq, stamp):
            data = dict(author={"member_openid": "u"}, id="e%d" % seq, group_openid="g", content="/bind 1000000001")
            if stamp is not None:
                data["timestamp"] = stamp
            return {"op": 0, "s": seq, "t": "GROUP_AT_MESSAGE_CREATE", "d": data}
        gateway = official.Gateway()
        gateway.session, gateway.seq = "test", 1
        items = [item(i, t) for i, t in enumerate((None, "bad time", "NaN", True, int(time.time())), 2)]
        socket = FakeSocket({"op": 10, "d": {"heartbeat_interval": 30000}}, *items,
                            {"op": 0, "t": "RESUMED", "d": {}, "s": 7}, item(8, None), {"op": 7})
        received = []
        with self.assertRaises(Disconnected):
            await gateway.listen(socket, "sample", received.append)
        self.assertEqual([m.message_id for m in received], ["e6", "e8"])
        self.assertEqual(gateway.seq, 8)

def project_page(raw):
    """Exercise the shipping WebView projection on a JSON document, without opening a website."""
    import os
    import re
    import shutil
    import subprocess
    from src.config import ROOT_DIR

    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("Node.js required for the offline script fixture")
    source = (ROOT_DIR / "tools" / "buckler_view" / "Program.cs").read_text(encoding="utf-8-sig")
    script = re.search(r'const string Projection = @"(.*?)";', source, re.S).group(1).replace('""', '"')
    harness = """const fs = require('node:fs');
const document = {getElementById(id) {
    if (id !== '__NEXT_DATA__') throw new Error('unexpected element');
    return {textContent:fs.readFileSync(0, 'utf8')};
}};
const result = """ + script + """;
process.stdout.write(JSON.stringify(result));"""
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    result = subprocess.run([node, "-e", harness], input=json.dumps(raw).encode(), capture_output=True,
                            env=env, timeout=10, check=True)
    return json.loads(result.stdout)


class Projection(unittest.TestCase):
    def test_C393_native_projection_preserves_measurements_and_excludes_viewer(self):
        from dataclasses import asdict
        from test_buckler_profile import SID, profile_json
        from src.buckler import parser
        fixture = profile_json()
        props = fixture["pageProps"]
        props["play"]["ignore_this"] = "never-export"
        props["play"]["base_info"]["ignore_this"] = "never-export"
        props["play"]["battle_stats"]["ignore_this"] = "never-export"
        projected = project_page({"props": fixture, "query": {"sid": SID}})
        self.assertNotIn("never-", json.dumps(projected))
        with patch("time.time", return_value=1234):
            self.assertEqual(asdict(parser.parse_profile(projected, SID)), asdict(parser.parse_profile(fixture, SID)))

    def test_C394_full_banner_cannot_mask_recent_fights_when_both_are_returned(self):
        from test_buckler_profile import SID, log_entry, profile_json
        from src.buckler import parser
        fixture = profile_json()
        props = fixture["pageProps"]
        props["replay_list"] = [log_entry(0)]
        projected = project_page({"props": fixture, "query": {"sid": SID}})
        self.assertTrue(projected["pageProps"].get("replay_list"))
        row = projected["pageProps"]["replay_list"][0]
        self.assertEqual(parser.parse_match(row, SID), parser.parse_match(props["replay_list"][0], SID))
        self.assertIsNone(project_page({"props": fixture, "query": {"sid": "1000000002"}}))

    def test_C395_login_and_denial_documents_cannot_become_empty_player_profiles(self):
        from test_buckler_profile import profile_json
        self.assertEqual(project_page({"page": "/profile/auth", "props": {}}), 401)
        for status in (401, 403, 429):
            fixture = profile_json()
            fixture["pageProps"]["common"]["statusCode"] = status
            self.assertEqual(project_page({"props": fixture}), status)
        fixture = profile_json()
        fixture["pageProps"]["common"]["loginUser"] = None
        self.assertEqual(project_page({"props": fixture}), 401)

    def test_C396_local_check_distinguishes_confirmed_window_from_plain_cookie_without_network(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from src.buckler import browser
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            stamp = base / "browser.enabled"
            cookie = base / "cookie"
            exe = base / "window"
            cookie.write_text("sample=1", encoding="ascii")
            self.assertIn("文件就绪", browser.session_status(cookie, stamp, exe))
            stamp.write_text("webview2-" + "a" * 32, encoding="ascii")
            self.assertIn("未安装", browser.session_status(cookie, stamp, exe))
            exe.touch()
            self.assertIn("专用窗口已启用", browser.session_status(cookie, stamp, exe))
            self.assertIn("未联网", browser.session_status(cookie, stamp, exe))

    def test_C397_compatibility_refresh_never_overwrites_active_window_selection(self):
        import setup_session
        with patch("sys.argv", ["setup_session.py", "--refresh"]), patch(
                "src.buckler.browser.browser_enabled", return_value=True), patch.object(
                setup_session, "setup", new_callable=AsyncMock) as auto:
            self.assertEqual(setup_session.main(), 1)
            auto.assert_not_awaited()


class GroupWorkflow(unittest.IsolatedAsyncioTestCase):
    """A single group, isolated SQLite, real renderers and in-process response boundaries."""

    async def asyncSetUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from src.buckler import browser, client
        from src.database import SimpleDB
        from test_buckler_profile import SID, log_entry, profile_json
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        marker = base / "browser.enabled"
        self.assertTrue(browser.enable_session(json.dumps(profile_json()).encode(), marker, None))
        self.storage = SimpleDB(base / "test.db")
        self.calls = []
        self.status = 200
        self.sid = SID
        async def query(command):
            self.calls.append(command)
            doc = profile_json()
            if command.startswith("matches "):
                doc = {"pageProps":{"sid": SID, "replay_list":[log_entry(1)]}, "__N_SSP":True}
            else:
                doc["pageProps"]["play"].update(current_season_id=4, season_ids=[4,3,2,1])
            return self.status, json.dumps(doc).encode()
        self.http = httpx.AsyncClient(transport=browser.BrowserTransport(query), trust_env=False)
        native = client.BucklerClient(self.http, interval=0, cookie_file=marker, browser_session=True)
        self.direct = AsyncMock()
        router = browser.ActiveProfiles(self.direct, native, marker)
        self.players = client.PlayerService(router, self.storage, live=True)
        self.app = Commands(Settings("official", app_id="1", secret="fixture"), self.storage,
                            self.players, model=Mock())
        self.group = self.app.room(message("/myid"))

    async def asyncTearDown(self):
        await self.app.close()
        await self.players.close()
        await self.http.aclose()
        self.direct.fetch.assert_not_awaited()

    async def execute(self, text):
        return await self.app.execute(message(text), None)

    async def chart(self, text):
        png = await self.execute(text)
        self.assertIsInstance(png, bytes)
        self.assertLessEqual(len(png), MAX_IMAGE)
        with Image.open(io.BytesIO(png)) as image:
            self.assertEqual((image.format, image.width), ("PNG",1440))
            image.verify()
        return png

    async def test_C398_real_commands_use_new_pages_per_player_query_and_keep_scope(self):
        self.assertIn("绑定成功", await self.execute("/bind /bind " + self.sid))
        self.assertIn("已绑定", await self.execute("/bind " + self.sid))
        self.assertIn(self.sid, await self.execute("/myid"))
        pages = ["profile " + self.sid] + ["season %s %d" % (self.sid, s) for s in (3,2,1)]
        reads = pages + ["matches " + self.sid + " 1"]
        for idx, cmd in enumerate(("/dashboard", "/card", "/dashboard " + self.sid), 1):
            await self.chart(cmd)
            self.assertEqual(self.calls, reads * idx)
        with patch("src.commands.ai.ask_sf6", new_callable=AsyncMock, return_value="回答") as question:
            self.assertEqual(await self.execute("/ai 如何练习对空"), "回答")
            self.assertEqual(self.calls, reads * 4)
            self.assertTrue(question.await_args.args[1])
            self.assertNotIn(self.sid, question.await_args.args[1])
        self.assertIsNone(await self.storage.cached(self.sid, max_age=86400))
        self.assertIn("已解除绑定", await self.execute("/unbind"))
        self.assertIn("请先", await self.execute("/myid"))
        self.assertFalse(await self.storage.members(self.group))
        self.assertIn("绑定成功", await self.execute("/bind " + self.sid))

    async def test_C399_first_complete_weekly_is_reused_until_explicit_rebuild_and_retained_on_denial(self):
        from src.leaderboard import current_week_id
        await self.execute("/bind " + self.sid)
        week = current_week_id()
        await self.chart("/weekly")
        snapshot = await self.storage.weekly(week, self.group)
        self.assertEqual(len(snapshot), 1)
        self.assertEqual(len(self.calls), 4)
        self.assertFalse(any(s.startswith("matches") for s in self.calls))
        await self.chart("/weekly 1")
        self.assertEqual(self.calls.count("profile " + self.sid), 1)
        self.assertEqual(await self.storage.weekly(week, self.group), snapshot)
        await self.chart("/weekrefresh")
        rebuilt = await self.storage.weekly(week, self.group)
        self.assertGreater(rebuilt[0]["recorded_at"], snapshot[0]["recorded_at"])
        self.assertEqual(len(self.calls), 8)
        self.status = 403
        await self.chart("/weekrefresh")
        self.assertEqual(len(self.calls), 9)
        self.assertEqual(await self.storage.weekly(week, self.group), rebuilt)
        await self.chart("/weekly")
        self.assertEqual(len(self.calls), 9)
        self.assertNotIn("weekrefresh", await self.execute("/help"))

    async def test_C400_denial_halts_live_queries_but_does_not_disable_text_or_coach(self):
        from src.buckler.client import AccessDenied
        from src.messaging import UserError
        await self.execute("/bind " + self.sid)
        self.status = 403
        for cmd in ("/dashboard", "/card"):
            with self.assertRaisesRegex(AccessDenied, "403"):
                await self.execute(cmd)
        with self.assertRaises(UserError):
            await self.execute("/weekly")
        self.assertIn(self.sid, await self.execute("/myid"))
        self.assertIn("/bind", await self.execute("/help"))
        with patch("src.commands.ai.ask_sf6", new_callable=AsyncMock, return_value="回答") as coach:
            self.assertIn("通用建议", await self.execute("/ai 怎样对空"))
            self.assertEqual(coach.await_args.args[1], "")
        self.assertEqual(self.calls, ["profile " + self.sid])
