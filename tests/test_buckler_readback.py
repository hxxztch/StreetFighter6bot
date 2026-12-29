"""Player IDs and retryable in-place authorization. No real users or remote web requests."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import test_buckler_native as native
from src.buckler import browser, parser
from test_buckler import log_entry
from test_buckler_profile import profile_json
from test_profile_delivery import project_page

LARGE = "4000000001"


def fixture():
    document = profile_json()
    props = document["pageProps"]
    props["sid"] = LARGE
    props["fighter_banner_info"]["personal_info"]["short_id"] = float(LARGE)
    return document


class NumericIdentity(unittest.TestCase):
    def test_C410_integral_json_double_is_the_same_player(self):
        data = fixture()
        self.assertTrue(parser.profile_matches(data, LARGE))
        self.assertEqual(parser.parse_profile(data, LARGE).player_id, LARGE)
        self.assertTrue(browser.verify_document(LARGE, json.dumps(data).encode()))

    def test_C411_refuse_inexact_or_unrelated_ids(self):
        for other in (True, float("nan"), float("inf"), float(LARGE)+.25, float(LARGE)+1,
                      LARGE+".0", " "+LARGE, "4e9", {}, [LARGE]):
            with self.subTest(other=other):
                doc = fixture()
                doc["pageProps"]["fighter_banner_info"]["personal_info"]["short_id"] = other
                self.assertFalse(parser.profile_matches(doc, LARGE))
                self.assertIsNone(parser.parse_match(log_entry(1, p1=other), LARGE))

    def test_C412_large_player_on_either_side_of_replay(self):
        row = log_entry(1, p1=float(LARGE))
        self.assertEqual(parser.parse_match(row, LARGE).result, "win")
        row["player1_info"], row["player2_info"] = row["player2_info"], row["player1_info"]
        self.assertEqual(parser.parse_match(row, LARGE).result, "win")

    def test_C413_webview_serializes_both_fighter_and_match_ids_as_text(self):
        data = fixture()
        data["pageProps"]["replay_list"] = [log_entry(1, p1=int(LARGE))]
        p = project_page({"props": data, "query":{"sid":LARGE}})["pageProps"]
        self.assertEqual(p["fighter_banner_info"]["personal_info"]["short_id"], LARGE)
        self.assertEqual(p["replay_list"][0]["player1_info"]["player"]["short_id"], LARGE)

    def test_C414_integer_valued_numeric_sid_can_verify_without_erasing_leading_zeroes(self):
        data = fixture()
        data["pageProps"]["sid"] = float(LARGE)
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "browser.enabled"
            self.assertTrue(browser.enable_session(json.dumps(data).encode(), marker, None))
            self.assertTrue(browser.browser_enabled(marker))
        self.assertFalse(parser.profile_matches(data, "0"+LARGE[1:]))


class Pipe:
    """Only emulate the window side of the protocol. Never call an actual network service."""

    def __init__(self):
        self.stdout = asyncio.StreamReader()
        self.stdin = self
        self.wait = AsyncMock(return_value=0)
        self.replies = []
        self.returncode = None
        self.send(202)

    def send(self, status):
        self.stdout.feed_data((str(status)+" 10\n"+LARGE).encode())

    def write(self, line):
        self.replies.append(line)
        if line == b"ready\n":
            self.send(204)
        elif line == b"saved\n":
            self.stdout.feed_eof()
        elif len(self.replies) <= 2:
            self.send(202)
        else:
            self.stdout.feed_eof()

    async def drain(self):
        pass

    def close(self):
        self.stdout.feed_eof()


class Confirmation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.window = Pipe()
        self.launch = AsyncMock(return_value=self.window)
        self.marker = self.root / "browser.enabled"

    async def verify(self, read, cancelled=None):
        with patch.object(browser, "_launch", self.launch), patch.object(browser, "_check_profile", read):
            return await asyncio.wait_for(browser.login_in_window(state=self.root, cancelled=cancelled), 5)

    async def test_C415_read_failure_then_success_reuses_the_same_login_window(self):
        read = AsyncMock(side_effect=[(422, b""), (200, json.dumps(fixture()).encode())])
        self.assertTrue(await self.verify(read))
        self.assertEqual(self.window.replies, [b"invalid\n", b"ready\n", b"saved\n"])
        self.assertEqual(self.launch.await_count, 1)
        self.assertEqual(read.await_count, 2)
        self.assertTrue(browser.browser_enabled(self.marker))

    async def test_C416_disk_failure_retains_window_and_allows_explicit_retry(self):
        read = AsyncMock(return_value=(200, json.dumps(fixture()).encode()))
        with patch.object(browser, "enable_session", side_effect=[False, True]):
            self.assertTrue(await self.verify(read))
        self.assertEqual(self.launch.await_count, 1)
        self.assertEqual(self.window.replies, [b"ready\n",b"storage\n",b"ready\n",b"saved\n"])

    async def test_C417_cancel_while_verifying_never_saves_login(self):
        stop = asyncio.Event()

        async def read(*args):
            stop.set()
            return 200, json.dumps(fixture()).encode()

        self.assertFalse(await self.verify(read, stop))
        self.assertFalse(self.marker.exists())


@unittest.skipUnless(os.name == "nt", "requires WebView2")
class NativeRetry(unittest.IsolatedAsyncioTestCase):
    async def test_C418_native_mismatch_then_retry_preserves_the_original_document(self):
        with tempfile.TemporaryDirectory(prefix="sf6-retry-") as work:
            root = Path(work)
            state = root / "C418"
            state.mkdir()
            # A test-only click on a reserved local page. No production domain is compiled.
            script = native._FIXTURE.replace('scenario != "C404"', 'scenario != "C418"').replace(
                'BeginInvoke(new Action(Close));',
                'BeginInvoke(new Action(() => enable.PerformClick()));'
            ).replace(
                'if (key == "profile" && scenario == "C405") key = "wrong-profile";',
                'if (path == prefix + "4000000001") key = !login && '
                'File.Exists(Path.Combine(fixtures, "first")) ? "matching" : "wrong"; '
                'if (key == "wrong") File.WriteAllText(Path.Combine(fixtures, "first"), "1");'
            )
            with patch.object(native, "_FIXTURE", script):
                exe = native.build_test_window(root)
            (root / "welcome.html").write_text(
                '<!doctype html><script>history.pushState({}, "", "/6/buckler/zh-hans/profile/4000000001")</script>',
                encoding="utf-8")
            native.save_fixture(root, "wrong", profile_json())
            native.save_fixture(root, "matching", fixture(), LARGE)
            try:
                with patch.object(browser, "EXECUTABLE", exe):
                    valid = await asyncio.wait_for(browser.login_in_window(state=state), 30)
                self.assertTrue(valid)
                self.assertTrue(browser.browser_enabled(state / "browser.enabled"))
                self.assertEqual((root / "requests.txt").read_text().splitlines(),
                                 ["welcome", "wrong", "unverified", "matching"])
            finally:
                lock = state / "account" / "EBWebView" / "lockfile"
                end = time.monotonic()+12
                while lock.is_file() and time.monotonic() < end:
                    try:
                        with lock.open("rb"):
                            break
                    except PermissionError:
                        await asyncio.sleep(.2)
                await asyncio.sleep(.6)


class MissingBreakdown(unittest.TestCase):
    def header(self, games, wins):
        from src.charts.dashboard_renderer import dashboard
        from test_chart_layout import Probe

        doc = fixture()
        rates = doc["pageProps"]["play"]["character_win_rates"]
        for row in rates:
            row.update(win_count=0, battle_count=0)
        if wins is not None:
            rates[1].update(win_count=wins, battle_count=games)
        data = parser.parse_profile(doc, LARGE)
        data.tech_stats.games_played = 13 if games else 0
        return Probe(dashboard(data)).labels[:26]

    def test_C419_activity_without_character_breakdown_shows_only_reported_count(self):
        labels = self.header(13, None)
        self.assertIn("统计场次", labels)
        self.assertIn("13", labels)
        self.assertNotIn("0.0%", labels)
        self.assertTrue(any("角色胜负明细" in item for item in labels))

    def test_C420_real_zero_wins_is_not_missing_and_uses_the_character_denominator(self):
        labels = self.header(7, 0)
        self.assertIn("总场次", labels)
        self.assertIn("7", labels)
        self.assertIn("0.0%", labels)
        self.assertNotIn("统计场次", labels)
        self.assertNotIn("统计场次", self.header(0, None))


class ReadRejection(unittest.IsolatedAsyncioTestCase):
    async def test_C421_a_refusal_stays_put_until_the_owner_acts(self):
        class UntilClose(Pipe):
            def write(self, line):
                self.replies.append(line)
                self.stdout.feed_eof()

        for code, reason in [(401, b"login\n"), (403, b"denied\n"), (429, b"limited\n")]:
            with self.subTest(status=code), tempfile.TemporaryDirectory() as folder:
                proc = UntilClose()
                read = AsyncMock(return_value=(code, b""))
                with patch.object(browser, "_launch", AsyncMock(return_value=proc)), patch.object(
                    browser, "_check_profile", read
                ):
                    self.assertFalse(await browser.login_in_window(state=Path(folder)))
                self.assertEqual(proc.replies, [reason])
                self.assertEqual(read.await_count, 1)
                self.assertFalse((Path(folder)/"browser.enabled").exists())

    async def test_C422_owner_leaving_the_chosen_profile_cannot_commit_a_result(self):
        class Changed(Pipe):
            def write(self, line):
                self.replies.append(line)
                if line == b"ready\n":
                    self.stdout.feed_data(b"409 0\n")
                else:
                    self.stdout.feed_eof()

        with tempfile.TemporaryDirectory() as folder:
            proc = Changed()
            read = AsyncMock(return_value=(200, json.dumps(fixture()).encode()))
            with patch.object(browser, "_launch", AsyncMock(return_value=proc)), patch.object(
                browser, "_check_profile", read
            ):
                self.assertFalse(await browser.login_in_window(state=Path(folder)))
            self.assertEqual(proc.replies, [b"ready\n", b"changed\n"])
            self.assertFalse((Path(folder)/"browser.enabled").exists())
