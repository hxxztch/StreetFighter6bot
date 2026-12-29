"""Rehearse a hard exit at the HTTP boundary in a disposable offline worker."""

import asyncio
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx


def _deny_network(name, args):
    addr = (
        args[1][0] if name == "socket.connect" else args[0] if name == "socket.getaddrinfo" else "127.0.0.1"
    )
    if addr not in ("127.0.0.1", "::1", "localhost"):
        raise AssertionError("offline child attempted network")


def _worker():
    if (
        len(sys.argv) != 3
        or sys.argv[1] != "--offline-worker"
        or os.getenv("SF6_OFFLINE_WORKER") != "fixture"
    ):
        raise SystemExit(2)
    sys.addaudithook(_deny_network)
    folder = Path.cwd()
    if str(folder) != os.environ.get("SF6_DATA_DIR") or os.getenv("SF6_ENV_FILE") != "":
        raise SystemExit(2)
    sys.path.insert(0, sys.argv[2])
    import bot
    from src import service
    from src.messaging import StopService

    receipt = folder / "receipt"
    followup = folder / "new_command"
    first = not receipt.exists()

    class Socket:
        async def __aenter__(self):
            self.complete = asyncio.Event()
            self.pending = [
                {"op": 10, "d": {"heartbeat_interval": 40000}},
                {"op": 0, "t": "READY", "d": {"session_id": "session"}, "s": 1},
            ]
            actions = [("one", "/bind 1000000001")]
            if not first:
                actions.append(("two", "/myid"))
            for i, (key, content) in enumerate(actions, start=2):
                self.pending.append(
                    {
                        "op": 0,
                        "s": i,
                        "t": "C2C_MESSAGE_CREATE",
                        "d": {"id": key, "content": content, "author": {"user_openid": "player"}},
                    }
                )
            return self

        async def __aexit__(self, *exc):
            return False

        async def recv(self):
            if self.pending:
                return json.dumps(self.pending.pop(0))
            try:
                await asyncio.wait_for(self.complete.wait(), 1.8)
            except asyncio.TimeoutError:
                pass
            await asyncio.sleep(0.08)
            raise StopService("gateway_rejected_4914")

        async def send(self, value):
            assert json.loads(value)["op"] == 2

    wire = Socket()

    async def perform(req):
        if req.url.path == "/app/getAppAccessToken":
            return httpx.Response(200, json={"access_token": "fixture", "expires_in": 7200})
        if req.url.path == "/gateway":
            return httpx.Response(200, json={"url": "wss://fixture.qq.com"})
        assert req.url.path == "/v2/users/player/messages"
        payload = json.loads(req.content)
        if payload["msg_id"] == "one":
            with receipt.open("a", encoding="ascii") as f:
                f.write("1")
            if first:
                os._exit(22)
        if payload["msg_id"] == "two":
            followup.write_text("ok" if "1000000001" in payload["content"] else "bad", encoding="ascii")
            wire.complete.set()
        return httpx.Response(200, json={"id": "ok"})

    http = httpx.AsyncClient

    def local_client(**kwargs):
        return http(transport=httpx.MockTransport(perform), **kwargs)

    with patch.object(service, "_DirectConnection", return_value=wire), patch.object(
        service.httpx, "AsyncClient", local_client
    ), patch.object(sys, "argv", ["bot.py", "--transport", "official"]):
        raise SystemExit(bot.main())


class Restart(unittest.TestCase):
    def test_C218_hard_crash_restores_binding_without_suppressing_next_command(self):
        from src import config, supervisor
        from src.runtime import health_status, instance

        with TemporaryDirectory() as folder:
            work = Path(folder)
            env = dict(
                os.environ,
                SF6_DATA_DIR=folder,
                SF6_ENV_FILE="",
                QQBOT_APP_ID="1",
                QQBOT_APP_SECRET="fixture",
                SF6_OFFLINE_WORKER="fixture",
            )
            command = [
                sys.executable,
                "-I",
                "-B",
                "-X",
                "utf8",
                str(Path(__file__).resolve()),
                "--offline-worker",
                str(config.ROOT_DIR),
            ]
            status = work / "sf6-service.json"
            launched = []
            pauses = []

            def spawn(command, **kw):
                proc = subprocess.Popen(command, **kw, env=env, cwd=folder, stdout=subprocess.DEVNULL)
                launched.append(proc)
                return proc

            with patch.object(supervisor, "POLL_SECONDS", 0.1), patch.object(
                supervisor, "STALL_SECONDS", 12
            ):
                result = supervisor.supervise(command, status, spawn=spawn, pause=pauses.append)
            self.assertEqual(result, 78)
            self.assertEqual(pauses, [15])
            self.assertEqual([ch.poll() for ch in launched], [22, 78])
            self.assertEqual((work / "receipt").read_text(encoding="ascii"), "1")
            snapshot = health_status(status)
            self.assertEqual(snapshot["state"], "manual_action")
            self.assertEqual(snapshot["counts"].get("duplicate"), 1)
            self.assertTrue(
                (work / "new_command").is_file(), "the old /bind consumed /myid's rate allowance"
            )
            self.assertEqual((work / "new_command").read_text(encoding="ascii"), "ok")
            self.assertEqual(snapshot["counts"].get("delivered"), 1)
            with instance(work / "sf6.lock"):
                pass


if __name__ == "__main__":
    _worker()
