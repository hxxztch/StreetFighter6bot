"""CLI and WebSocket integration using only an isolated loopback listener."""

import asyncio
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from websockets.asyncio.server import serve

from src import config
from src.database import SimpleDB
from src.messaging import StopService
from src.runtime import Health


class Entry(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertTrue((config.ROOT_DIR / "src/service.py").is_file(), "Missing service entrypoint")
        from src import service

        self.service = service
        self.work = TemporaryDirectory()
        self.temp = Path(self.work.name)
        self.app_secret = secrets.token_hex(16)
        self.env = dict(
            os.environ,
            QQBOT_APP_ID="1",
            QQBOT_APP_SECRET=self.app_secret,
            SF6_DATA_DIR=str(self.temp),
            SF6_ENV_FILE="",
        )

    async def asyncTearDown(self):
        if hasattr(self, "work"):
            self.work.cleanup()

    async def cli(self, *args, env=None):
        def run():
            return subprocess.run(
                [sys.executable, "-B", "-X", "utf8", str(config.ROOT_DIR / "bot.py"), *args],
                env=env or self.env,
                encoding="utf8",
                capture_output=True,
                timeout=10,
                cwd=str(self.temp),
            )

        result = await asyncio.get_running_loop().run_in_executor(None, run)
        self.assertFalse(self.app_secret in result.stderr + result.stdout)
        return result

    async def test_C084_config_check_offline_no_mutation(self):
        p = await self.cli("--check")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("official", p.stdout)
        self.assertFalse((self.temp / "sf6bot2.db").exists())
        self.assertFalse((self.temp / "charts").exists())

    async def test_C085_configuration_failure_is_permanent(self):
        broken = dict(self.env, QQBOT_APP_SECRET="")
        p = await self.cli("--check", env=broken)
        self.assertEqual(p.returncode, 78)
        self.assertIn("QQBOT_APP_SECRET", p.stdout + p.stderr)

    async def test_C086_onebot_loopback_ack_then_account_stop(self):
        outputs = []
        authorized = []

        async def server(ws):
            authorized.append(ws.request.headers.get("Authorization") == "Bearer " + self.app_secret)
            req = json.loads(await ws.recv())
            self.assertEqual(req["action"], "get_status")
            await ws.send(
                json.dumps({"echo": req["echo"], "status": "ok", "retcode": 0, "data": {"online": True}})
            )
            await asyncio.sleep(0.1)
            event = {
                "post_type": "message",
                "message_type": "group",
                "message_id": 99,
                "user_id": 1,
                "self_id": 2,
                "group_id": 3,
                "message": [{"type": "text", "data": {"text": "/help"}}],
            }
            await ws.send(json.dumps([event, event]))
            req = json.loads(await asyncio.wait_for(ws.recv(), 4))
            outputs.append(req["params"])
            await ws.send(
                json.dumps({"echo": req["echo"], "status": "ok", "retcode": 0, "data": {"message_id": 7}})
            )
            await asyncio.sleep(0.1)
            await ws.send(json.dumps({"post_type": "notice", "notice_type": "bot_offline"}))
            await ws.wait_closed()

        async with serve(server, "127.0.0.1", 0) as listener:
            cfg = config.Settings(
                "napcat",
                ws_url="ws://127.0.0.1:" + str(listener.sockets[0].getsockname()[1]),
                token=self.app_secret,
            )
            health = Health(self.temp / "health.json", "napcat")
            with self.assertRaisesRegex(StopService, "onebot_kicked"):
                await asyncio.wait_for(
                    self.service.run(cfg, health, storage=SimpleDB(self.temp / "test.db")), 8
                )
        self.assertEqual(authorized, [True])
        self.assertEqual(len(outputs), 1)
        self.assertEqual(outputs[0]["group_id"], 3)
        self.assertIn("/card", outputs[0]["message"][1]["data"]["text"])
        self.assertEqual(health.state, "manual_action")
        self.assertEqual(health.counts["delivered"], 1)

    async def test_C087_probe_read_only_no_database(self):
        actions = []

        async def server(ws):
            async for raw in ws:
                req = json.loads(raw)
                actions.append(req["action"])
                await ws.send(
                    json.dumps(
                        {"echo": req["echo"], "status": "ok", "retcode": 0, "data": {"online": True}}
                    )
                )

        async with serve(server, "127.0.0.1", 0) as listener:
            env = dict(
                self.env,
                ONEBOT_WS_URLS="ws://127.0.0.1:" + str(listener.sockets[0].getsockname()[1]),
                ONEBOT_ACCESS_TOKEN=self.app_secret,
            )
            reply = await self.cli("--transport", "napcat", "--probe", env=env)
        self.assertEqual(reply.returncode, 0, reply.stderr)
        self.assertEqual(actions, ["get_status"])
        self.assertFalse((self.temp / "sf6bot2.db").exists())

    async def test_C088_stale_status_is_unhealthy(self):
        (self.temp / "sf6-service.json").write_text('{"state":"online","updated":1}', encoding="utf8")
        p = await self.cli("--status")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("stale", p.stdout)

    async def test_C089_reject_duplicate_service_with_same_data_root(self):
        from src.runtime import instance

        with instance(self.temp / "sf6.lock"):
            p = await self.cli(
                "--probe",
                "--transport",
                "napcat",
                env=dict(self.env, ONEBOT_ACCESS_TOKEN=self.app_secret, ONEBOT_WS_URLS="ws://127.0.0.1:1"),
            )
        self.assertEqual(p.returncode, 78)
        self.assertIn("instance_already_running", p.stdout + p.stderr)

    async def test_C124_onebot_only_environment_requires_explicit_opt_in(self):
        env = dict(
            self.env,
            QQBOT_APP_ID="",
            QQBOT_APP_SECRET="",
            ONEBOT_WS_URLS="ws://127.0.0.1:1",
            ONEBOT_ACCESS_TOKEN=self.app_secret,
        )
        p = await self.cli("--check", env=env)
        self.assertEqual(p.returncode, 78)
        explicit = await self.cli("--check", "--transport", "napcat", env=env)
        self.assertEqual(explicit.returncode, 0)
        self.assertIn("napcat", explicit.stdout)

    async def test_C125_bad_font_diagnostic_does_not_disclose_config_or_touch_charts(self):
        env = dict(self.env, SF6_FONT=str(self.temp / (self.app_secret + ".otf")))
        p = await self.cli("--check", env=env)
        self.assertEqual(p.returncode, 78)
        self.assertIn("SF6_FONT", p.stderr + p.stdout)
        self.assertFalse((self.temp / "charts").exists())

    async def test_C126_check_resolves_project_resources_from_other_working_directory(self):
        p = await self.cli(
            "--check",
            env=dict(
                self.env,
                AI_BASE_URL="https://[bad",
                AI_API_KEY=self.app_secret,
                BUCKLER_BASE_URL="https://[bad",
            ),
        )
        self.assertEqual(p.returncode, 0)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn("图片", p.stdout)
        self.assertIn("不可用", p.stdout)

    async def test_C127_status_never_echoes_unrecognized_fields(self):
        import time

        data = {
            "state": "online",
            "updated": time.time(),
            "transport": "official",
            "counts": {"delivered": 3, self.app_secret: 1, "error": self.app_secret},
            "connection": self.app_secret,
            "reason": self.app_secret,
        }
        (self.temp / "sf6-service.json").write_text(json.dumps(data), encoding="utf8")
        p = await self.cli("--status")
        self.assertEqual(p.returncode, 0)
        result = json.loads(p.stdout)
        self.assertEqual(result["counts"], {"delivered": 3})
        self.assertNotIn("connection", result)

    async def test_C128_probe_leaves_existing_health_unchanged(self):
        path = self.temp / "sf6-service.json"
        path.write_text("existing snapshot", encoding="utf8")

        async def server(ws):
            async for raw in ws:
                req = json.loads(raw)
                await ws.send(
                    json.dumps(
                        {"echo": req["echo"], "status": "ok", "retcode": 0, "data": {"online": True}}
                    )
                )

        async with serve(server, "127.0.0.1", 0) as listener:
            env = dict(
                self.env,
                ONEBOT_WS_URLS="ws://127.0.0.1:" + str(listener.sockets[0].getsockname()[1]),
                ONEBOT_ACCESS_TOKEN=self.app_secret,
            )
            result = await self.cli("--transport", "napcat", "--probe", env=env)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(path.read_text(encoding="utf8"), "existing snapshot")

    async def test_C129_nonfinite_health_times_are_not_considered_active(self):
        for value in (float("nan"), float("inf"), False):
            (self.temp / "sf6-service.json").write_text(
                json.dumps({"state": "online", "updated": value}), encoding="utf8"
            )
            p = await self.cli("--status")
            self.assertNotEqual(p.returncode, 0)

    async def test_C130_config_env_file_precedence_and_no_secret_interpolation(self):
        custom = self.temp / "synthetic.env"
        custom.write_text(
            "QQBOT_APP_ID=1\nQQBOT_APP_SECRET=" + self.app_secret + "\nSF6_TRANSPORT=napcat\n",
            encoding="utf8",
        )
        env = {k: v for k, v in self.env.items() if not k.startswith(("QQBOT_", "SF6_ENV"))}
        env.update(SF6_TRANSPORT="official", SF6_ENV_FILE=str(custom))
        p = await self.cli("--check", env=env)
        self.assertEqual(p.returncode, 0)
        self.assertIn("official", p.stdout)

    async def test_C138_legacy_transport_never_starts_supervisor(self):
        env = dict(self.env, ONEBOT_WS_URLS="ws://127.0.0.1:1", ONEBOT_ACCESS_TOKEN=self.app_secret)
        out = await self.cli("--transport", "napcat", "--supervise", env=env)
        self.assertEqual(out.returncode, 78)
        self.assertIn("官方", out.stderr)
        self.assertFalse((self.temp / "sf6bot2.db").exists())
