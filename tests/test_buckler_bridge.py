"""The normal account sign-in stays in Edge. Bot tests use only local, synthetic traffic."""

import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from src.buckler import client
from src.buckler.models import PlayerData
from src.commands import Commands
from src.config import Settings
from src.leaderboard import current_week_id
from src.messaging import Message, UserError

SID = "1000000001"
OTHER = "1000000002"


def page(sid=SID):
    props = {"fighter_banner_info": {"personal_info": {"fighter_id": "示例", "short_id": int(sid)}},
             "play": {"battle_stats": {"rank_match_play_count": 2}}}
    raw = {"props": {"pageProps": props}, "query": {"sid": sid}}
    return httpx.Response(200, text='<script id="__NEXT_DATA__">' + json.dumps(raw) + '</script>')


class OrdinaryBrowser(TestCase):
    def test_C338_default_entry_does_not_launch_browser_automation(self):
        import setup_session
        with patch.object(setup_session, "run_window", return_value=0) as start, patch.object(
            setup_session, "setup", new_callable=AsyncMock
        ) as old, patch("sys.argv", ["setup_session.py"]):
            self.assertEqual(setup_session.main(), 0)
            start.assert_called_once_with()
            old.assert_not_awaited()

    def test_C339_normal_edge_gets_only_the_official_url(self):
        from src.buckler import bridge
        with patch.object(bridge.os, "startfile", create=True) as start:
            bridge.open_official()
            start.assert_called_once_with("microsoft-edge:https://www.streetfighter.com/6/buckler/zh-hans/profile/auth")

    def test_C340_accept_only_a_single_cookie_header(self):
        from src.buckler.bridge import normalize
        self.assertEqual(normalize("Cookie: sample=one; another=two=="), "sample=one; another=two==")
        self.assertEqual(normalize("sample=one; a=b;"), "sample=one; a=b")
        for bad in ["", " ", "token", "abc=1\r\nnew=2", "Cookie: x=y\nHeader: a",
                    "Set-Cookie: abc=a", "name =x", "a=1; b", "a=1; a=2", "a=1\0",
                    "x=" + "x" * 65536, "a=测试", "Bearer text", "GET / HTTP/1.1"]:
            with self.assertRaises(ValueError):
                normalize(bad)


class Login(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "session.txt"
        self.path.write_text("sample=before", encoding="utf8")
        self.verify = AsyncMock(return_value=True)

    async def update(self, header="sample=new", sid=SID):
        from src.buckler.bridge import validate_and_save
        return await validate_and_save(sid, header, target=self.path, verify=self.verify)

    async def test_C341_requires_a_verified_profile_before_atomic_save(self):
        result = await self.update("Cookie: sample=after")
        self.assertTrue(result.ok)
        self.verify.assert_awaited_once_with(SID, "sample=after")
        self.assertEqual(self.path.read_text(encoding="utf8"), "sample=after")
        self.assertNotIn("sample=", repr(result))
        for bad in ["", "001", SID + "/..", "１２３４５６７８９０"]:
            self.assertFalse((await self.update(sid=bad)).ok)
        self.verify.assert_awaited_once()

    async def test_C342_denial_throttle_and_unknown_data_keep_previous_session(self):
        for exc in (client.AccessDenied("403"), client.AccessDenied("请登录"),
                    client.TemporaryFailure("限流"), client.ProfileUnavailable("错人"),
                    UserError("格式错误"), asyncio.TimeoutError()):
            self.verify.side_effect = exc
            result = await self.update()
            self.assertFalse(result.ok)
            self.assertEqual(self.path.read_text(encoding="utf8"), "sample=before")
        self.verify.side_effect = None
        self.verify.return_value = False
        self.assertFalse((await self.update()).ok)

    async def test_C343_concurrent_update_and_write_failure_are_safe(self):
        def concurrent(*args):
            self.path.write_text("sample=manual-change", encoding="utf8")
            return True

        self.verify.side_effect = concurrent
        self.assertFalse((await self.update()).ok)
        self.verify.side_effect = None
        with patch("os.replace", side_effect=PermissionError()):
            self.assertFalse((await self.update()).ok)
        self.assertEqual(self.path.read_text(encoding="utf8"), "sample=manual-change")
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    async def test_C344_saved_cookie_recheck_and_missing_file(self):
        self.assertTrue((await self.update("")).ok)
        self.verify.assert_awaited_once_with(SID, "sample=before")
        self.path.unlink()
        self.assertFalse((await self.update("")).ok)
        self.verify.assert_awaited_once()
        self.assertFalse(self.path.exists())

    async def test_C345_no_private_exception_or_credentials_in_messages(self):
        for exc in [RuntimeError("private"), OSError("private"), UserError("private"), ValueError("private")]:
            self.verify.side_effect = exc
            result = await self.update("sample=private")
            self.assertFalse(result.ok)
            self.assertNotIn("private", str(result))
            self.assertNotIn(SID, str(result))

    async def test_C351_origin_rotation_works_without_browser_refresh(self):
        issued = page()
        issued.headers["set-cookie"] = "sample=renewed; Secure; Path=/6/buckler"
        headers = []

        def serve(req):
            headers.append(req.headers.get("cookie"))
            return issued if len(headers) == 1 else page()

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as http:
            upstream = client.BucklerClient(http, cookie_file=self.path, rotate=True, interval=0)
            self.assertIsNone(upstream._renew)
            await upstream.fetch(SID, include_matches=False)
            self.assertEqual(self.path.read_text(encoding="utf8"), "sample=before")
            await upstream.fetch(SID, include_matches=False)
        self.assertEqual(headers, ["sample=before", "sample=renewed"])
        self.assertEqual(self.path.read_text(encoding="utf8"), "sample=renewed")

    async def test_C353_cross_origin_and_identity_mismatch_cannot_save(self):
        calls = []
        results = [httpx.Response(302, headers={"location": "https://untrusted.invalid/auth"}), page(OTHER),
                   httpx.Response(403), httpx.Response(429)]
        def serve(request):
            self.assertEqual(request.url.host, "www.streetfighter.com")
            calls.append(1)
            return results.pop(0)

        async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as http:
            upstream = client.BucklerClient(http, cookie_file=self.path, interval=0)
            self.verify = upstream.verify_profile
            for _ in range(4):
                result = await self.update()
                self.assertFalse(result.ok)
                self.assertNotIn("untrusted", str(result))
            upstream.base = "https://untrusted.invalid"
            self.assertFalse((await self.update()).ok)
            self.assertEqual(len(calls), 4)
        self.assertEqual(self.path.read_text(encoding="utf8"), "sample=before")


class Live(IsolatedAsyncioTestCase):
    def setUp(self):
        self.upstream = AsyncMock()
        self.db = AsyncMock()
        self.db.cached.return_value = {"format": 6, "player": {"player_id": SID, "username": "旧快照"}}

    def players(self):
        return client.PlayerService(self.upstream, self.db, live=True)

    async def test_C346_separate_queries_fetch_each_time_no_cache(self):
        players = self.players()
        self.upstream.fetch.side_effect = [PlayerData(username=str(i), player_id=SID) for i in range(4)]
        for i in range(4):
            row = await players.get(SID, include_matches=i < 2)
            self.assertEqual(row.username, str(i))
        self.assertEqual(self.upstream.fetch.await_count, 4)
        self.db.cached.assert_not_called()
        self.db.cache.assert_not_called()
        self.assertFalse(players._summaries)
        await players.close()

    async def test_C347_live_errors_never_show_cached_players(self):
        players = self.players()
        for exc in (client.TemporaryFailure("busy"), asyncio.TimeoutError(), client.AccessDenied("403")):
            self.upstream.fetch.side_effect = exc
            with self.assertRaises(UserError):
                await players.get(SID)
        self.db.cached.assert_not_called()
        await players.close()

    async def test_C348_only_inflight_requests_share_work(self):
        players = self.players()
        entered, release = asyncio.Event(), asyncio.Event()

        async def fetch(*args, **kwargs):
            entered.set()
            await release.wait()
            return PlayerData(player_id=SID, username="live")

        self.upstream.fetch.side_effect = fetch
        a = asyncio.create_task(players.get(SID))
        await asyncio.wait_for(entered.wait(), 1)
        b = asyncio.create_task(players.get(SID, refresh=True))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(a, b)
        self.upstream.fetch.assert_awaited_once()
        await players.get(SID)
        self.assertEqual(self.upstream.fetch.await_count, 2)
        await players.close()

    def board(self):
        self.db.members.return_value = {"a": (SID, "玩家"), "b": (OTHER, "乙")}
        self.db.weekly.return_value = [self.row("a", SID, "旧数据"), self.row("b", OTHER, "旧数据")]
        self.db.previous.return_value = []
        app = Commands(Settings("official"), self.db, self.players(), model=MagicMock())
        app._snapshot = AsyncMock()
        return app

    def row(self, user, sid, name):
        return {"qq_id": user, "sf6_id": sid, "nickname": name, "rank_label": "Master 1500MR",
                "rank": 1, "character": "Ken", "score": 150000, "recorded_at": 1800000000}

    async def test_C349_live_policy_never_overrides_weekly_snapshots(self):
        app = self.board()
        app._snapshot.return_value = ([self.row("a", SID, "实时甲"), self.row("b", OTHER, "实时乙")], 0)
        for _ in range(2):
            rows, note = await app._board(current_week_id(), "g", None, False)
            self.assertEqual({r["nickname"] for r in rows}, {"旧数据"})
        app._snapshot.assert_not_awaited()
        rows, note = await app._board(current_week_id(), "g", None, True)
        self.assertEqual({r["nickname"] for r in rows}, {"实时甲", "实时乙"})
        app._snapshot.assert_awaited_once()
        self.assertTrue(app._snapshot.await_args.args[1])
        self.db.save_weekly.assert_awaited_once()
        await app.close()

    async def test_C350_failed_weekly_refresh_does_not_truncate_the_last_snapshot(self):
        app = self.board()
        app._snapshot.return_value = ([self.row("a", SID, "当前")], 1)
        rows, note = await app._board(current_week_id(), "g", None, True)
        self.assertEqual(len(rows), 2)
        self.assertIn("上次", note)
        self.db.save_weekly.assert_not_awaited()
        self.db.weekly.return_value = []
        rows, note = await app._board(current_week_id(), "g", None, False)
        self.assertEqual(len(rows), 1)
        self.assertIn("暂缺", note)
        self.assertTrue(rows[0]["partial"])
        self.db.save_weekly.assert_not_awaited()
        await app.close()

    async def test_C352_production_service_selects_live_policy(self):
        from src import service, runtime
        storage = SimpleNamespace(recent_messages=AsyncMock(return_value=[]))
        with patch.object(service, "PlayerService", side_effect=RuntimeError("wired")) as build:
            with self.assertRaisesRegex(RuntimeError, "wired"):
                await service.run(Settings("official", "app", "token"), runtime.Health(None, "official"), storage=storage)
        self.assertIs(build.call_args.kwargs.get("live"), True)
        self.assertIsNone(build.call_args.args[0]._renew)

    async def test_C354_first_success_once_per_group_and_week_across_restarts(self):
        app = self.board()
        snapshots = {}
        self.db.weekly.side_effect = lambda week, group: snapshots.get((week, group), [])

        def save(week, group, rows, **kwargs):
            snapshots[week, group] = rows
            return True

        self.db.save_weekly.side_effect = save
        app._snapshot.return_value = ([self.row("a", SID, "甲"), self.row("b", OTHER, "乙")], 0)
        with patch("src.commands.current_week_id", return_value="2026-W52"):
            await app._board("2026-W52", "g", None, False)
            await app.close()
            new = Commands(Settings("official"), self.db, self.players(), model=MagicMock())
            new._snapshot = app._snapshot
            await new._board("2026-W52", "g", None, False)
            new._snapshot.assert_awaited_once()
            await new._board("2026-W52", "other", None, False)
        with patch("src.commands.current_week_id", return_value="2026-W53"):
            await new._board("2026-W53", "g", None, False)
            await new._board("2026-W53", "g", None, False)
        self.assertEqual(new._snapshot.await_count, 3)
        self.assertEqual(len(snapshots), 3)
        await new.close()

    async def test_C355_changed_members_neither_leak_nor_trigger_new_public_refresh(self):
        app = self.board()
        self.db.members.return_value = {"a": (SID, "甲"), "late": ("1000000003", "新人")}
        rows, note = await app._board(current_week_id(), "g", None, False)
        self.assertEqual([x["sf6_id"] for x in rows], [SID])
        self.assertIn("暂缺", note)
        self.db.members.return_value = {"a": (OTHER, "换绑")}
        with self.assertRaisesRegex(UserError, "快照"):
            await app._board(current_week_id(), "g", None, False)
        app._snapshot.assert_not_awaited()
        self.db.save_weekly.assert_not_awaited()
        await app.close()

    async def test_C356_private_command_hidden_from_help_and_errors_but_no_role_check(self):
        app = self.board()
        app.charts = AsyncMock()
        app.charts.weekly.return_value = "ok"
        for text in ("/help", "/weekly -1", "/weekly x", "/weekly 0", "/weekly 1234"):
            result = await app.execute(Message("g", "guest", "m", text), None)
            self.assertNotIn("weekrefresh", result.lower())
            self.assertIn("/weekly", result)
        app._snapshot.return_value = ([self.row("a", SID, "甲"), self.row("b", OTHER, "乙")], 0)
        reply = await app.execute(Message("g", "guest", "r", "/weekrefresh"), None)
        self.assertEqual(reply, "ok")
        app._snapshot.assert_awaited_once()
        self.assertTrue(app._snapshot.await_args.args[1])
        await app.close()

    async def test_C357_closed_dialog_cannot_write_a_late_verification(self):
        from src.buckler.bridge import validate_and_save
        from threading import Event
        cancelled = Event()
        with TemporaryDirectory() as temp:
            file = Path(temp) / "state.txt"
            async def verify(*args):
                cancelled.set()
                return True
            result = await validate_and_save(SID, "sample=new", target=file, verify=verify, cancelled=cancelled)
            self.assertFalse(result.ok)
            self.assertFalse(file.exists())

    async def test_C358_distinguish_refusal_limit_and_expiry(self):
        from src.buckler.bridge import validate_and_save
        with TemporaryDirectory() as temp:
            for exc, text in ((client.AccessDenied("403"), "403"), (client.AccessDenied("登录"), "登录"),
                              (client.TemporaryFailure("限流"), "限流")):
                result = await validate_and_save(SID, "sample=new", target=Path(temp)/"state",
                                                 verify=AsyncMock(side_effect=exc))
                self.assertIn(text, result.message)
                self.assertNotIn("sample", result.message)
                self.assertFalse(result.ok)

    async def test_C359_each_dashboard_card_and_coach_action_requests_live_profile(self):
        players = self.players()
        self.db.binding.return_value = SID
        self.upstream.fetch.side_effect = [PlayerData(username=str(i), player_id=SID) for i in range(6)]
        charts = AsyncMock()
        app = Commands(Settings("official"), self.db, players, charts, model=MagicMock())
        with patch("src.commands.ai.ask_sf6", new_callable=AsyncMock, return_value="ok"), patch(
                "src.commands.ai.build_player_context", return_value="context") as build:
            for i, command in enumerate(["/dashboard", "/dashboard", "/card", "/card", "/ai 练习", "/ai 练习"]):
                await app.execute(Message("g", "u", str(i), command), None)
            self.assertEqual([call.args[0].username for call in build.call_args_list], ["4", "5"])
        self.assertEqual([call.args[0].username for call in charts.dashboard.await_args_list], ["0", "1"])
        self.assertEqual([call.args[0].username for call in charts.card.await_args_list], ["2", "3"])
        self.assertEqual(self.upstream.fetch.await_count, 6)
        self.db.cached.assert_not_called()
        await app.close()
        await players.close()

    async def test_C360_no_local_profile_cache_for_real_http_client(self):
        paths = []
        def serve(request):
            self.assertEqual(request.url.host, "www.streetfighter.com")
            paths.append(request.url.path)
            if request.url.path.endswith("/battlelog"):
                raw = {"props": {"pageProps": {"replay_list": []}}}
                return httpx.Response(200, text='<script id="__NEXT_DATA__">' + json.dumps(raw) + '</script>')
            return page()
        with TemporaryDirectory() as temp:
            path = Path(temp) / "session.txt"
            path.write_text("sample=valid", encoding="utf8")
            async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as http:
                players = client.PlayerService(client.BucklerClient(http, cookie_file=path, rotate=True, interval=0),
                                               self.db, live=True)
                await players.get(SID)
                await players.get(SID)
                await players.close()
        one = "/6/buckler/profile/" + SID
        self.assertEqual(paths, [one, one + "/battlelog", one, one + "/battlelog"])
        self.db.cached.assert_not_called()
