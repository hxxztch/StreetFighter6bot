"""Keep the bot settings out of child process environments."""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src import config


class Startup(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file = self.root / "local.env"
        self.env = dict(os.environ, SF6_ENV_FILE=str(self.file), SF6_DATA_DIR=str(self.root))
        self.source = (
            "import sys,os;sys.path.insert(0,sys.argv[1]);from src import config;s=config.Settings.load();"
        )

    def run_config(self, checks):
        result = subprocess.run(
            [sys.executable, "-B", "-I", "-X", "utf8", "-c", self.source + checks, str(config.ROOT_DIR)],
            env=self.env,
            cwd=str(self.root),
            capture_output=True,
            encoding="utf8",
            timeout=8,
        )
        self.assertEqual(result.returncode, 0, "offline config check failed")

    def test_C239_project_environment_does_not_leak_to_child_processes(self):
        self.file.write_text(
            "QQBOT_APP_ID=1\nQQBOT_APP_SECRET=fixture\nONEBOT_ACCESS_TOKEN=legacy\n"
            "AI_API_KEY=model\nUNRELATED_FIXTURE_KEY=local\n",
            encoding="utf8",
        )
        self.run_config(
            "assert s.secret=='fixture' and config.AI_API_KEY=='model';"
            "assert not set(os.environ).intersection({'QQBOT_APP_ID','QQBOT_APP_SECRET','AI_API_KEY',"
            "'ONEBOT_ACCESS_TOKEN','UNRELATED_FIXTURE_KEY'})"
        )

    def test_C240_bom_and_literal_currency_syntax_safe(self):
        self.file.write_text(
            "QQBOT_APP_ID=1\nQQBOT_APP_SECRET='fee${literal}'\nSF6_FONT=fixture.ttc\n", encoding="utf-8-sig"
        )
        self.run_config("assert s.secret=='fee${literal}' and config.setting('SF6_FONT')=='fixture.ttc'")

    def test_C241_bad_custom_file_or_encoding_fails_cleanly(self):
        self.file.write_bytes(b"\xff\xfeinvalid")
        for attempt in range(2):
            if attempt:
                self.file.unlink()
            proc = subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(config.ROOT_DIR / "bot.py"), "--check"],
                env=dict(self.env, QQBOT_APP_ID="1", QQBOT_APP_SECRET="fixture"),
                capture_output=True,
                encoding="utf8",
                timeout=10,
                cwd=self.root,
            )
            self.assertEqual(proc.returncode, 78)
            self.assertNotIn("Traceback", proc.stderr)
            self.assertNotIn(str(self.file), proc.stderr)
            self.assertIn("SF6_ENV_FILE", proc.stderr)

    def test_C242_malformed_allowlist_refuses_to_run_in_all_groups(self):
        for groups in (",,", ", , ", "g1,invalid group", "*"):
            with patch.dict(
                os.environ,
                {"SF6_ALLOWED_GROUPS": groups, "QQBOT_APP_ID": "1", "QQBOT_APP_SECRET": "unit"},
                clear=True,
            ):
                with self.assertRaisesRegex(ValueError, "SF6_ALLOWED_GROUPS"):
                    config.Settings.load()

    def test_C243_chinese_separator_and_individual_scopes(self):
        env = {
            "SF6_ALLOWED_GROUPS": "g1， g2,g2",
            "QQBOT_APP_ID": "1",
            "QQBOT_APP_SECRET": "unit",
            "ONEBOT_ACCESS_TOKEN": "placeholder",
        }
        with patch.dict(os.environ, env, clear=True):
            self.assertEqual(config.Settings.load().groups, {"g1", "g2"})
            with self.assertRaisesRegex(ValueError, "SF6_ALLOWED_GROUPS"):
                config.Settings.load("napcat")
            os.environ["SF6_ALLOWED_GROUPS"] = "42,81"
            self.assertEqual(config.Settings.load("napcat").groups, {"42", "81"})

    def test_C244_invalid_auth_headers_rejected_in_check(self):
        for value in ("before\r\nafter", "a\x7fb", "非英文"):
            with patch.dict(os.environ, {"ONEBOT_ACCESS_TOKEN": value}, clear=True):
                with self.assertRaisesRegex(ValueError, "ONEBOT_ACCESS_TOKEN"):
                    config.Settings.load("napcat")

    def test_C245_reject_invisible_characters_before_websocket_normalization(self):
        for value in ("ws://127.0.\t0.1:3001", "ws://local\nhost", "ws://localhost/a b"):
            env = {"ONEBOT_ACCESS_TOKEN": "offline", "ONEBOT_WS_URLS": value}
            with patch.dict(os.environ, env, clear=True):
                with self.assertRaisesRegex(ValueError, "ONEBOT_WS_URLS"):
                    config.Settings.load("napcat")
