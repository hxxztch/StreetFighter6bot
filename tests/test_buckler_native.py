"""Windows integration on a local, reserved test host with only synthetic Next.js pages."""

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src.buckler import browser, client
from src.config import ROOT_DIR
from test_buckler_profile import SID, log_entry, profile_json

# The test assembly uses a reserved domain only. The handler supplies every page locally.
_FIXTURE = r"""
            Text = "SF6 Local Test";
            string fixtures = AppDomain.CurrentDomain.BaseDirectory;
            string scenario = new DirectoryInfo(folder).Parent.Name;
            if (login) {
                if (scenario != "C404" && scenario != "C405" && scenario != "C406")
                    throw new InvalidOperationException();
                bool clicked = false;
                core.NavigationCompleted += (s, e) => {
                    if (clicked || !e.IsSuccess || scenario == "C406") return;
                    clicked = true;
                    BeginInvoke(new Action(() => enable.PerformClick()));
                };
                notice.TextChanged += (s, e) => {
                    if (notice.Text.StartsWith("还未读取到匹配的战绩")) {
                        File.AppendAllText(Path.Combine(fixtures,"requests.txt"), "unverified\n");
                        BeginInvoke(new Action(Close));
                    }
                };
            }
            core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All);
            core.WebResourceRequested += (s, e) => {
                Uri uri = new Uri(e.Request.Uri);
                string key = null;
                if (uri.Host == "sf6.test.invalid" && e.Request.Method == "GET" &&
                    e.ResourceContext == CoreWebView2WebResourceContext.Document) {
                    string path = uri.PathAndQuery;
                    string prefix = "/6/buckler/zh-hans/profile/";
                    if (path == prefix + "1000000001") key = "profile";
                    if (path == prefix + "1000000001?season=3") key = "season";
                    if (path == prefix + "1000000001/battlelog") key = "matches";
                    if (path == prefix + "1000000001/battlelog?page=2") key = "page2";
                    if (path == prefix + "1000000002") key = "denied";
                    if (path == prefix + "1000000003") key = "login-required";
                    if (path == prefix + "1000000004") key = "large";
                    if (login && path == "/6/buckler") key = "welcome";
                    if (key == "profile" && scenario == "C404") key = "verified-profile";
                    if (key == "profile" && scenario == "C405") key = "wrong-profile";
                }
                int code = key == null ? 404 : (key == "denied" ? 403 : 200);
                byte[] data = code != 200 ? new byte[0] :
                    File.ReadAllBytes(Path.Combine(fixtures, key + ".html"));
                if (key != null) File.AppendAllText(Path.Combine(fixtures,"requests.txt"), key + "\n");
                e.Response = core.Environment.CreateWebResourceResponse(
                    new MemoryStream(data), code, code == 200 ? "OK" : "Error",
                    "Content-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\n");
            };
"""


def build_test_window(root):
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if not (compiler.is_file() and browser.EXECUTABLE.is_file()):
        raise unittest.SkipTest("Local WebView2 build required")
    source = (ROOT_DIR / "tools/buckler_view/Program.cs").read_text(encoding="utf-8-sig")
    source = source.replace("www.streetfighter.com", "sf6.test.invalid").replace(
        r"www\.streetfighter\.com", r"sf6\.test\.invalid")
    source = source.replace("capcom.com", "capcom.test.invalid")
    source = source.replace("if (!login) WindowState =", "WindowState =")
    anchor = "core.NavigationStarting += OnStart;"
    if source.count(anchor) != 1 or "streetfighter" in source or "capcom.com" in source:
        raise ValueError("unexpected fixture host or initialization")
    (root / "LocalFixture.cs").write_text(source.replace(anchor, _FIXTURE + anchor), encoding="utf8")
    for name in ("Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll", "WebView2Loader.dll"):
        shutil.copyfile(browser.EXECUTABLE.parent / name, root / name)
    exe = root / "LocalFixture.exe"
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    "/codepage:65001", "/out:LocalFixture.exe", "/r:System.dll", "/r:System.Web.Extensions.dll",
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", "/r:Microsoft.Web.WebView2.Core.dll",
                    "/r:Microsoft.Web.WebView2.WinForms.dll", "LocalFixture.cs"],
                   cwd=str(root), check=True, timeout=20)
    return exe


def save_fixture(root, name, props, sid=SID):
    raw = {"query": {"sid": sid}, "props": props}
    doc = '<!doctype html><meta charset="utf-8"><script type="application/json" id="__NEXT_DATA__">'
    doc += json.dumps(raw, ensure_ascii=False).replace("<", "\\u003c") + "</script>"
    (root / (name + ".html")).write_text(doc, encoding="utf8")


@unittest.skipUnless(os.name == "nt", "requires the Windows WebView2 runtime")
class NativePipe(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="sf6-native-test-")
        cls.addClassCleanup(cls.cleanup)
        cls.root = Path(cls.tmp.name)
        cls.binary = build_test_window(cls.root)
        base = profile_json()
        base["pageProps"]["play"].update(current_season_id=4, season_ids=[4,3])
        save_fixture(cls.root, "profile", base)
        season = profile_json()
        season["pageProps"]["play"]["character_league_infos"][0]["league_info"]["master_rating"] = 1777
        save_fixture(cls.root, "season", season)
        for name, seq in (("matches", range(10)), ("page2", range(9,12))):
            save_fixture(cls.root, name, {"pageProps":{"sid":SID, "replay_list":[log_entry(i) for i in seq]}})
        save_fixture(cls.root, "login-required", {"pageProps":{"common":{"loginUser":None}}}, "1000000003")
        big = profile_json()
        big["pageProps"]["sid"] = "1000000004"
        big["pageProps"]["fighter_banner_info"]["personal_info"]["short_id"] = 1000000004
        big["pageProps"]["play"]["character_win_rates"] *= 500
        save_fixture(cls.root, "large", big, "1000000004")
        # A client-side route change leaves the root document in place until Confirm reloads it.
        (cls.root / "welcome.html").write_text(
            '<!doctype html><script>localStorage.setItem("fixture","ready");'
            'history.pushState({}, "", "/6/buckler/zh-hans/profile/1000000001");</script>',
            encoding="utf8")
        save_fixture(cls.root, "wrong-profile", big, "1000000004")
        guarded = (cls.root / "profile.html").read_text(encoding="utf8") + (
            '<script>if(localStorage.getItem("fixture")!=="ready")'
            'document.getElementById("__NEXT_DATA__").remove();</script>')
        (cls.root / "verified-profile.html").write_text(guarded, encoding="utf8")

    @classmethod
    def cleanup(cls):
        # Python 3.8 detaches the TemporaryDirectory finalizer on the FIRST cleanup call.
        # Wait for the test profile lock to be released before attempting that call.
        for subdir in ("C401", "C402", "C403", "C404", "C405", "C406"):
            path = cls.root / subdir / "account" / "EBWebView" / "lockfile"
            end = time.monotonic() + 12
            while path.is_file() and time.monotonic() < end:
                try:
                    with path.open("rb"):
                        break
                except PermissionError:
                    time.sleep(.2)
        time.sleep(.6)
        cls.tmp.cleanup()

    async def asyncSetUp(self):
        self.state = self.root / self._testMethodName.split("_")[1]
        self.state.mkdir()
        self.log = self.root / "requests.txt"
        self.log.write_text("", encoding="ascii")
        self.assertTrue(browser.enable_session(json.dumps(profile_json()).encode(),
                                               self.state / "browser.enabled", None))
        env = patch.object(browser, "EXECUTABLE", self.binary)
        env.start()
        self.addCleanup(env.stop)
        self.service = browser.BrowserProfiles(state=self.state)

    async def asyncTearDown(self):
        proc = self.service.worker.process
        await self.service.close()
        if proc:
            self.assertEqual(proc.returncode, 0)

    async def test_C401_native_profile_season_and_two_fight_pages_are_projected(self):
        data = await self.service.fetch(SID)
        self.assertEqual(data.username, "回归样本")
        self.assertTrue(data.rank_history)
        self.assertEqual(data.characters[0].rank, "Master 1777MR")
        self.assertEqual(data.characters[0].league_points, 177700)
        self.assertEqual(len(data.recent_matches), 12)
        self.assertFalse(data.note)
        self.assertEqual(self.log.read_text().splitlines(), ["profile", "season", "matches", "page2"])

    async def test_C402_native_pipe_supports_large_utf8_response_and_does_not_cache_the_next_one(self):
        code, payload = await self.service.worker.request("profile 1000000004")
        self.assertEqual(code, 200)
        self.assertGreater(len(payload), 65536)
        self.assertTrue(browser.verify_document("1000000004", payload))
        self.assertNotIn(b"never-share", payload)
        for _ in range(2):
            code, payload = await self.service.worker.request("profile " + SID)
            self.assertEqual(code, 200)
            self.assertTrue(browser.verify_document(SID, payload))
        self.assertEqual(self.log.read_text().splitlines(), ["large", "profile", "profile"])

    async def test_C403_native_denial_and_login_pages_stop_subsequent_requests(self):
        for sid, expected in (("1000000002", "403"), ("1000000003", "登录")):
            with self.assertRaisesRegex(client.AccessDenied, expected):
                await self.service.fetch(sid)
            with self.assertRaisesRegex(client.AccessDenied, expected):
                await self.service.fetch(SID)
            marker = self.state / "browser.enabled"
            marker.write_text("webview2-" + "9"*32, encoding="ascii")
        self.assertEqual(self.log.read_text().splitlines(), ["denied", "login-required"])

    async def test_C404_login_reload_then_new_query_process_reuses_synthetic_profile(self):
        marker = self.state / "browser.enabled"
        marker.unlink()
        self.assertFalse(browser.browser_enabled(marker))
        self.assertTrue(await asyncio.wait_for(browser.login_in_window(state=self.state), 24))
        self.assertTrue(browser.browser_enabled(marker))
        self.assertRegex(marker.read_bytes(), rb"^webview2-[a-f0-9]{32}$")
        result = await self.service.fetch(SID)
        self.assertEqual(result.username, "回归样本")
        self.assertEqual(len(result.recent_matches), 12)
        self.assertEqual(self.log.read_text().splitlines(),
                         ["welcome", "verified-profile", "verified-profile", "season", "matches", "page2"])

    async def test_C405_login_wrong_identity_does_not_replace_previous_selection(self):
        marker = self.state / "browser.enabled"
        before = marker.read_bytes()
        self.assertFalse(await asyncio.wait_for(browser.login_in_window(state=self.state), 24))
        self.assertEqual(marker.read_bytes(), before)
        self.assertEqual(self.log.read_text().splitlines(), ["welcome", "wrong-profile", "unverified"])

    async def test_C406_login_cancel_after_navigation_leaves_no_selection(self):
        marker = self.state / "browser.enabled"
        marker.unlink()
        abort = asyncio.Event()
        launch = asyncio.create_task(browser.login_in_window(state=self.state, cancelled=abort))
        try:
            for _ in range(150):
                if self.log.read_text().strip() or launch.done():
                    break
                await asyncio.sleep(.1)
        finally:
            abort.set()
            self.assertFalse(await asyncio.wait_for(launch, 8))
        self.assertEqual(self.log.read_text().splitlines(), ["welcome"])
        self.assertFalse(marker.exists())
