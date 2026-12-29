"""Real response shapes with synthetic identity, counters and sessions only."""

import asyncio
import json
import unittest
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

import httpx

from src.buckler import client, parser
from src.messaging import UserError
from test_buckler import SID, log_entry, page, profile


def profile_json():
    props = profile()["props"]["pageProps"]
    props["sid"] = int(SID)
    props["common"] = {
        "isError": False, "statusCode": 200,
        "loginUser": {"fighterId": "never-share-the-viewer", "shortId": 1000000002},
    }
    return {"pageProps": props, "__N_SSP": True}


class ProfileData(unittest.TestCase):
    def test_C361_next_document_and_top_level_profile_yield_same_results(self):
        doc = profile_json()
        out = parser.next_data(json.dumps(doc))
        self.assertIsNotNone(out, "Next.js profile response was ignored")
        for src in (out, doc, parser.next_data(page({"props": doc}))):
            result = parser.parse_profile(src, SID)
            self.assertIsNotNone(result)
            self.assertEqual(result.player_id, SID)
            self.assertEqual(result.username, "回归样本")
            self.assertEqual(result.tech_stats.games_played, 13)
            self.assertEqual(sum(c.wins for c in result.characters), 6)
            self.assertNotIn("never-share-the-viewer", str(asdict(result)))

    def test_C362_disagreeing_sid_cannot_be_hidden_by_matching_banner(self):
        doc = profile_json()
        doc["pageProps"]["sid"] = 1000000002
        for value in (doc, {"query": {"sid": SID}, "props": doc}):
            self.assertIsNone(parser.parse_profile(value, SID))
            self.assertFalse(client._identifies(value, SID))

    def test_C363_business_errors_with_profile_fields_are_not_playable(self):
        for marker in ({"statusCode": 403}, {"isError": True}, {"statusCode": 500}):
            doc = profile_json()
            doc["pageProps"]["common"].update(marker)
            self.assertIsNone(parser.parse_profile({"props": doc}, SID))
            self.assertIsNone(parser.parse_profile(doc, SID))

    def test_C364_card_teaser_and_missing_profile_id_are_not_a_profile(self):
        card = {"sid": int(SID), "fighter_name": "summary", "lp": 12345, "mr": 1500}
        self.assertIsNone(parser.next_data(json.dumps(card)))
        doc = profile_json()
        del doc["pageProps"]["sid"]
        del doc["pageProps"]["fighter_banner_info"]["personal_info"]["short_id"]
        self.assertIsNone(parser.parse_profile(doc, SID))
        self.assertFalse(client._identifies(doc, SID))

    def test_C365_empty_character_totals_do_not_invent_wins_or_matchups(self):
        doc = profile_json()
        play = doc["pageProps"]["play"]
        for row in play["character_win_rates"]:
            row.update(battle_count=0, win_count=0)
        for group in play["character_win_rates_by_rival_character"]:
            for row in group["rival_character_win_rates"]:
                row.update(battle_count=0, win_count=0)
        data = parser.parse_profile(doc, SID)
        self.assertIsNotNone(data)
        self.assertEqual(data.tech_stats.games_played, 13)
        self.assertTrue(data.characters)
        self.assertEqual(sum(r.total for r in data.characters), 0)
        self.assertEqual(data.overall_matchups, [])


class QueryFlow(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.txt"
        self.path.write_text("example=first; example2=two==", encoding="utf8")
        self.requests = []

    async def test_C366_current_stats_season_peak_and_match_history_stay_live(self):
        n = 0

        def send(req):
            nonlocal n
            self.requests.append(req)
            if req.url.path.endswith("/battlelog"):
                return httpx.Response(200, text=page({"props": {"pageProps": {"replay_list": [log_entry(n)]}}}))
            if req.url.params.get("season") == "1":
                past = profile()
                past["props"]["pageProps"]["play"]["character_league_infos"][0]["league_info"]["master_rating"] = 1755
                return httpx.Response(200, text=page(past))
            n += 1
            doc = profile_json()
            play = doc["pageProps"]["play"]
            play["season_ids"] = [2, 1]
            play["current_season_id"] = 2
            play["battle_stats"]["rank_match_play_count"] = n
            return httpx.Response(200, json=doc)

        db = AsyncMock()
        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
            upstream = client.BucklerClient(http, cookie_file=self.path, interval=0, rotate=True)
            players = client.PlayerService(upstream, db, live=True)
            try:
                first, second = await players.get(SID), await players.get(SID)
            finally:
                await players.close()
        self.assertEqual((first.tech_stats.games_played, second.tech_stats.games_played), (4, 5))
        self.assertTrue(first.rank_history)
        self.assertIn("1755MR", first.characters[0].rank)
        self.assertEqual(len(first.recent_matches), 1)
        self.assertEqual(len(self.requests), 6)
        self.assertTrue(all(r.headers["Cookie"] == "example=first; example2=two==" for r in self.requests))
        db.cached.assert_not_called()

    async def test_C367_verified_player_uses_target_not_common_login_user(self):
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=profile_json()))) as http:
            upstream = client.BucklerClient(http, cookie_file=self.path, interval=0)
            self.assertTrue(await upstream.verify_profile(SID, "example=new"))
            with self.assertRaises(UserError):
                await upstream.verify_profile("1000000002", "example=new")

    async def test_C368_access_denial_stops_without_second_route_or_cookie_change(self):
        def send(request):
            self.requests.append(request)
            return httpx.Response(403, json=profile_json(), headers={"Set-Cookie": "example=bad; Path=/"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
            upstream = client.BucklerClient(http, cookie_file=self.path, interval=0, rotate=True)
            for _ in range(2):
                with self.assertRaises(client.AccessDenied):
                    await upstream.fetch(SID)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.path.read_text(encoding="utf8"), "example=first; example2=two==")

    async def test_C407_http_ok_with_denial_in_body_stops_until_login_change(self):
        for flags, expected in (({"statusCode": 403}, "403"), ({"statusCode": 401}, "登录"),
                                ({"loginUser": False}, "登录"), ({"loginUser": None}, "登录")):
            with self.subTest(flags=flags):
                doc = profile_json()
                doc["pageProps"]["common"].update(flags)
                calls = []

                def send(request):
                    calls.append(request)
                    return httpx.Response(200, json=doc, headers={"Set-Cookie": "example=wrong; Path=/"})

                async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
                    upstream = client.BucklerClient(http, cookie_file=self.path, interval=0, rotate=True)
                    for _ in range(2):
                        with self.assertRaisesRegex(client.AccessDenied, expected):
                            await upstream.fetch(SID)
                    self.assertEqual(len(calls), 1)
                    self.assertTrue(upstream.rejected)
                    self.assertIsNone(parser.parse_profile(doc, SID))
                self.assertEqual(self.path.read_text(encoding="utf8"), "example=first; example2=two==")

    async def test_C408_embedded_rate_limit_in_html_honors_backoff_without_relabeling_login(self):
        doc = profile_json()
        doc["pageProps"]["common"].update(isError=True, statusCode=429, loginUser=None)

        def send(request):
            self.requests.append(request)
            return httpx.Response(200, text=page({"props": doc}), headers={"Retry-After": "240"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
            upstream = client.BucklerClient(http, cookie_file=self.path, interval=0)
            before = client.time.monotonic()
            for _ in range(2):
                with self.assertRaises(client.TemporaryFailure):
                    await upstream.fetch(SID)
            self.assertFalse(upstream.rejected)
            self.assertGreaterEqual(upstream._backoff, before + 240)
        self.assertEqual(len(self.requests), 1)

    async def test_C409_denied_season_does_not_publish_partial_or_fetch_matches(self):
        doc = profile_json()
        doc["pageProps"]["play"].update(season_ids=[5, 4, 3], current_season_id=5)
        denied = profile_json()
        denied["pageProps"]["common"].update(statusCode=403, loginUser=None)

        def send(request):
            self.requests.append(request)
            return httpx.Response(200, json=doc if len(self.requests) == 1 else denied)

        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
            upstream = client.BucklerClient(http, cookie_file=self.path, interval=0)
            with self.assertRaisesRegex(client.AccessDenied, "403"):
                await upstream.fetch(SID)
            self.assertEqual(len(self.requests), 2)
            self.assertTrue(upstream.rejected)


class BrowserChannel(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "browser.enabled"
        self.path.write_text("enabled", encoding="ascii")

    async def test_C369_browser_accepts_only_whitelisted_fighter_queries(self):
        from src.buckler.browser import browser_command
        url = "https://www.streetfighter.com/6/buckler/profile/" + SID
        for tail, expected in (("", "profile 1000000001"), ("?season=12", "season 1000000001 12"),
                               ("/battlelog", "matches 1000000001 1"),
                               ("/battlelog?page=3", "matches 1000000001 3")):
            self.assertEqual(browser_command(httpx.Request("GET", url + tail)), expected)
        for bad in (url + "?sid=1", url + "?season=1&season=2", url + "?season=-1",
                    url + "/battlelog?page=0", url + "/battlelog?page=4", url + "/battlelog?season=1",
                    url.replace("www.", "login."), url.replace(".com/", ".com.evil.invalid/"),
                    url.replace("https:", "http:"), url.replace(SID, "auth"), url + "#fragment"):
            with self.assertRaises(UserError):
                browser_command(httpx.Request("GET", bad))
        for req in (httpx.Request("POST", url), httpx.Request("GET", url, headers={"Cookie": "forbidden=1"}),
                    httpx.Request("GET", url, headers={"Authorization": "forbidden"})):
            with self.assertRaises(UserError):
                browser_command(req)

    async def test_C370_browser_session_has_no_cookie_file_dependency_and_rechecks_each_query(self):
        from src.buckler.browser import BrowserTransport
        calls = []
        async def request(command):
            calls.append(command)
            if command.startswith("matches "):
                raw = {"__N_SSP": True, "pageProps": {"sid": int(SID), "replay_list": [log_entry(0)]}}
            else:
                raw = profile_json()
            return 200, json.dumps(raw).encode()

        async with httpx.AsyncClient(transport=BrowserTransport(request)) as http:
            api = client.BucklerClient(http, cookie_file=self.path, browser_session=True, interval=0)
            for _ in range(2):
                data = await api.fetch(SID)
                self.assertEqual(len(data.recent_matches), 1)
        self.assertEqual(calls, ["profile 1000000001", "matches 1000000001 1"] * 2)
        self.assertEqual(self.path.read_text(encoding="ascii"), "enabled")

    async def test_C371_browser_denial_stops_and_a_manual_session_change_recovers(self):
        from src.buckler.browser import BrowserTransport
        request = AsyncMock(side_effect=[(403, b""), (200, json.dumps(profile_json()).encode())])
        async with httpx.AsyncClient(transport=BrowserTransport(request)) as http:
            api = client.BucklerClient(http, cookie_file=self.path, browser_session=True, interval=0)
            for _ in range(2):
                with self.assertRaisesRegex(client.AccessDenied, "403"):
                    await api.fetch(SID, include_matches=False)
            self.path.write_text("new-version", encoding="ascii")
            self.assertEqual((await api.fetch(SID, include_matches=False)).player_id, SID)
            self.assertEqual(request.await_count, 2)

    async def test_C372_browser_mismatched_profile_cannot_enable_session(self):
        from src.buckler.browser import verify_document
        data = profile_json()
        self.assertFalse(verify_document(SID, b"not json"))
        self.assertFalse(verify_document(SID, b"{}"))
        self.assertTrue(verify_document(SID, json.dumps(data).encode()))
        data["pageProps"]["sid"] = 1000000002
        self.assertFalse(verify_document(SID, json.dumps(data).encode()))

    async def test_C373_wrong_battlelog_page_cannot_contribute_any_matches(self):
        def send(request):
            if request.url.path.endswith("/battlelog"):
                raw = {"__N_SSP": True, "pageProps": {"sid": 1000000002, "replay_list": [log_entry(1)]}}
            else:
                raw = profile_json()
            return httpx.Response(200, json=raw)
        self.path.write_text("example=one", encoding="ascii")
        async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as http:
            api = client.BucklerClient(http, cookie_file=self.path, interval=0)
            result = await api.fetch(SID)
        self.assertEqual(result.recent_matches, [])
        self.assertIn("未完整", result.note)

    async def test_C374_saving_login_requires_verified_data_and_unchanged_marker(self):
        from src.buckler.browser import enable_session
        from src.buckler.session_store import identity
        prev = identity(self.path)
        self.assertFalse(enable_session(b"{}", self.path, prev))
        self.assertEqual(self.path.read_text(encoding="ascii"), "enabled")
        doc = profile_json()
        accepted = json.dumps(doc).encode()
        self.assertTrue(enable_session(accepted, self.path, prev))
        self.assertNotIn("100000000", self.path.read_text(encoding="ascii"))
        self.assertNotIn("viewer", self.path.read_text(encoding="ascii"))
        self.assertFalse(enable_session(accepted, self.path, prev))

    async def test_C375_browser_frame_length_and_truncation_are_checked(self):
        from src.buckler.browser import _packet
        for invalid in (b"200 12582913\n", b"jumbled frame\n", b"200 27\n{}"):
            reader = asyncio.StreamReader()
            reader.feed_data(invalid)
            reader.feed_eof()
            with self.assertRaises((ValueError, EOFError)):
                await _packet(reader)
        reader = asyncio.StreamReader()
        reader.feed_data(b"200 2\n{}401 0\n")
        self.assertEqual(await _packet(reader), (200, b"{}"))
        self.assertEqual(await _packet(reader), (401, b""))

    async def test_C376_explicit_browser_activation_routes_the_next_request_only(self):
        from src.buckler.browser import ActiveProfiles, enable_session
        self.path.unlink()
        direct, browser = AsyncMock(), AsyncMock()
        direct.fetch.return_value = "direct"
        browser.fetch.return_value = "verified browser"
        direct.rejected = browser.rejected = False
        router = ActiveProfiles(direct, browser, self.path)
        self.assertEqual(await router.fetch(SID, include_matches=False), "direct")
        self.assertTrue(enable_session(json.dumps(profile_json()).encode(), self.path, None))
        self.assertEqual(await router.fetch(SID, include_matches=False), "verified browser")
        browser.fetch.side_effect = client.AccessDenied("403")
        with self.assertRaises(client.AccessDenied):
            await router.fetch(SID)
        self.assertEqual(direct.fetch.await_count, 1)
        browser.rejected = True
        self.assertTrue(router.rejected)
        self.path.unlink()
        self.assertFalse(router.rejected)

    async def test_C377_discard_data_when_selected_session_changes_in_flight(self):
        from src.buckler.browser import ActiveProfiles, enable_session
        self.path.unlink()
        async def update(*args, **kwargs):
            enable_session(json.dumps(profile_json()).encode(), self.path, None)
            return "stale"
        direct = AsyncMock()
        direct.fetch.side_effect = update
        router = ActiveProfiles(direct, AsyncMock(), self.path)
        with self.assertRaises(UserError):
            await router.fetch(SID)

    async def test_C378_refuse_unverified_browser_state_even_if_file_exists(self):
        from src.buckler.browser import ActiveProfiles
        direct = AsyncMock()
        direct.fetch.return_value = "manual file"
        router = ActiveProfiles(direct, AsyncMock(), self.path)
        self.assertEqual(await router.fetch(SID), "manual file")

    async def test_C379_no_login_prompt_or_raw_http_crossover_for_non_browser_mode(self):
        from src.buckler.browser import ActiveProfiles
        self.path.unlink()
        direct = AsyncMock()
        direct.rejected = True
        direct.rejection_message = "403"
        direct.fetch.side_effect = client.AccessDenied("403")
        other = AsyncMock()
        router = ActiveProfiles(direct, other, self.path)
        self.assertTrue(router.rejected)
        self.assertEqual(router.rejection_message, "403")
        with self.assertRaises(client.AccessDenied):
            await router.fetch(SID)
        other.fetch.assert_not_awaited()

    async def test_C380_login_window_close_preserves_marker_and_reaps_reader(self):
        from unittest.mock import patch
        from src.buckler.browser import login_in_window
        reader = asyncio.StreamReader()
        reader.feed_eof()
        proc = AsyncMock()
        proc.stdout = reader
        proc.stdin = None
        proc.wait.return_value = 0
        with patch("src.buckler.browser._launch", AsyncMock(return_value=proc)):
            self.assertFalse(await login_in_window(state=self.path.parent))
        self.assertEqual(self.path.read_text(encoding="ascii"), "enabled")
        proc.wait.assert_awaited_once()

    async def test_C381_explicit_file_login_replaces_browser_choice_only_on_success(self):
        from src.buckler.browser import enable_session
        from src.buckler.bridge import validate_and_save
        from src.buckler.session_store import identity
        self.assertTrue(enable_session(json.dumps(profile_json()).encode(), self.path, identity(self.path)))
        cookie_path = self.path.parent / "verified.txt"
        for yes in (False, True):
            res = await validate_and_save(SID, "fixture=one", target=cookie_path,
                                          verify=AsyncMock(return_value=yes), browser_marker=self.path)
            self.assertEqual(res.ok, yes)
            self.assertEqual(self.path.exists(), not yes)
        self.assertEqual(cookie_path.read_text(encoding="ascii"), "fixture=one")

    async def test_C382_latest_browser_authorization_wins_over_earlier_file_login(self):
        from src.buckler.browser import enable_session
        from src.buckler.bridge import validate_and_save
        from src.buckler.session_store import identity
        cookie_path = self.path.parent / "old.txt"
        cookie_path.write_text("fixture=previous", encoding="ascii")
        async def verify(sid, header):
            enable_session(json.dumps(profile_json()).encode(), self.path, identity(self.path))
            return True
        res = await validate_and_save(SID, "fixture=one", target=cookie_path, verify=verify, browser_marker=self.path)
        self.assertFalse(res.ok)
        self.assertTrue(self.path.is_file())
        self.assertEqual(cookie_path.read_text(encoding="ascii"), "fixture=previous")

    def test_C383_installed_window_is_opt_in_without_starting_browser_automation(self):
        import setup_session
        from unittest.mock import patch
        with patch("sys.argv", ["setup_session.py", "--browser-login"]), patch(
                "src.buckler.browser.login_in_window", AsyncMock(return_value=True)) as signin, patch.object(
                setup_session, "setup", new_callable=AsyncMock) as old:
            self.assertEqual(setup_session.main(), 0)
            signin.assert_awaited_once()
            old.assert_not_called()

    async def test_C384_unused_window_allocates_no_client_and_closes_on_exit(self):
        from unittest.mock import patch
        from src.buckler.browser import BrowserProfiles
        backend = BrowserProfiles(state=self.path.parent)
        with patch.object(httpx, "AsyncClient", side_effect=AssertionError("unused client")):
            self.assertFalse(backend.rejected)
            await backend.close()
        with patch("src.buckler.browser.BrowserWorker.request", AsyncMock(return_value=(403, b""))) as query:
            with self.assertRaises(client.AccessDenied):
                await backend.fetch(SID)
            self.assertTrue(backend.rejected)
            self.assertIn("403", backend.rejection_message)
            query.assert_awaited_once_with("profile " + SID)
            await backend.close()

    async def test_C385_denied_navigation_stops_waiting_queries_before_they_reach_window(self):
        from src.buckler.browser import BrowserTransport
        calls = []
        async def denied(command):
            calls.append(command)
            await asyncio.sleep(0.04)
            return 403, b""
        async with httpx.AsyncClient(transport=BrowserTransport(denied), trust_env=False) as http:
            api = client.BucklerClient(http, cookie_file=self.path, interval=0, browser_session=True)
            results = await asyncio.gather(api.fetch(SID), api.fetch("1000000002"), return_exceptions=True)
        self.assertTrue(all(isinstance(r, client.AccessDenied) for r in results))
        self.assertEqual(calls, ["profile " + SID])

    async def test_C386_desktop_window_reports_success_and_does_not_publish_after_cancel(self):
        import queue
        import threading
        from unittest.mock import patch
        from src.buckler.login_window import _authorize_browser
        results, stop = queue.Queue(), threading.Event()
        with patch("src.buckler.browser.login_in_window", AsyncMock(return_value=True)) as signin:
            loop = asyncio.get_running_loop()
            await loop.run_in_executor(None, _authorize_browser, results, stop)
            self.assertTrue(results.get_nowait().ok)
            signin.assert_awaited_once_with(cancelled=stop)
            stop.set()
            await loop.run_in_executor(None, _authorize_browser, results, stop)
            self.assertTrue(results.empty())
            signin.assert_awaited_once()
