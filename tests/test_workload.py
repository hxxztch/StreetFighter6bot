"""Real local sockets and mixed stalled commands. No QQ, Capcom or model traffic."""

import asyncio
import base64
import json
import os
import time
from contextlib import ExitStack
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx
from PIL import Image
from test_buckler import SID, page, profile
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from src import runtime, service
from src.ai import sf6_ai
from src.buckler.client import BucklerClient
from src.config import Settings
from src.database import SimpleDB

# room, sender, input, expected text fragment (None for PNG)
EVENTS = (
    ("east", "a", "/dashboard", None),
    ("", "b", "/card " + SID, None),
    ("west", "c", "/ai 肯2MK被防", "模拟回答"),
    ("", "d", "/help", "/bind"),
    ("east", "e", "/myid", SID),
    ("east", "f", "/weekly", None),
    ("", "g", "/bind " + SID, "绑定成功"),
    ("west", "h", "/card " + SID, None),
    ("east", "i", "/help", "/dashboard"),
    ("west", "j", "/weekly", "没有已绑定"),
    ("east", "k", "/weekrefresh", None),
    ("", "l", "怎么拆投", "模拟回答"),
)


def packet(n):
    group, sender, command, _ = EVENTS[n]
    body = dict(id="m" + str(n), content=command, timestamp=int(time.time()))
    if group:
        event = "GROUP_AT_MESSAGE_CREATE"
        body.update(group_openid=group, author=dict(member_openid=sender))
    else:
        event = "C2C_MESSAGE_CREATE"
        body.update(author=dict(user_openid=sender))
    return dict(op=0, t=event, s=n + 2, d=body)


class Workload(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = SimpleDB(self.root / "workload.sqlite")
        self.cookie = self.root / "test-cookie"
        self.cookie.write_text("fixture=only", encoding="utf8")
        self.health = runtime.Health(self.root / "status.json", "official")
        self.fetching = asyncio.Event()
        self.thinking = asyncio.Event()
        self.release = asyncio.Event()
        self.messages = {}
        self.uploads = {}
        self.identifies = []
        self.models = 0
        self.faults = []
        for sender in ("a", "e"):
            await self.db.bind("official:1:group:east:" + sender, SID, "official:1:group:east")
        self.metrics = {}

    async def receive(self, req):
        try:
            return await self.route(req)
        except Exception as exc:
            self.faults.append(type(exc).__name__)
            raise

    async def route(self, req):
        path = req.url.path
        if req.url.host == "www.streetfighter.com":
            self.fetching.set()
            await self.release.wait()
            raw = profile() if path.endswith(SID) else {"props": {"pageProps": {"replay_list": []}}}
            return httpx.Response(200, text=page(raw))
        if req.url.host == "model.invalid":
            self.thinking.set()
            body = json.loads(req.content)
            prompt = body["messages"][0]["content"]
            question = body["messages"][-1]["content"]
            if "2MK" in question:
                self.assertIn("Crouch MK", prompt)
            else:
                self.assertNotIn("FAT帧数数据库", prompt)
            self.assertNotIn(SID, json.dumps(body))
            self.models += 1
            await self.release.wait()
            return httpx.Response(200, json={"choices": [{"message": {"content": "模拟回答"}}]})
        self.assertEqual(req.url.host, "api.bot.qq.com")
        if path == "/app/getAppAccessToken":
            return httpx.Response(200, json={"access_token": "fixture", "expires_in": "7200"})
        self.assertEqual(req.headers["authorization"], "QQBot fixture")
        if path == "/gateway":
            return httpx.Response(200, json={"url": "wss://fixture.qq.com"})
        body = json.loads(req.content)
        if path.endswith("/files"):
            self.assertIs(body["srv_send_msg"], False)
            png = base64.b64decode(body["file_data"], validate=True)
            self.assertLessEqual(len(png), 4194304)
            with Image.open(BytesIO(png)) as im:
                self.assertEqual((im.format, im.width), ("PNG", 1440))
                im.verify()
            key = "upload" + str(len(self.uploads))
            self.uploads[key] = path[:-6]
            return httpx.Response(200, json={"file_info": key})
        msg_id = body["msg_id"]
        self.assertNotIn(msg_id, self.messages)
        self.assertEqual(body["msg_seq"], 1)
        group, sender, _, answer = EVENTS[int(msg_id[1:])]
        destination = "/v2/groups/" + group if group else "/v2/users/" + sender
        self.assertEqual(path, destination + "/messages")
        if answer is None:
            self.assertEqual(body["msg_type"], 7)
            self.assertEqual(self.uploads[body["media"]["file_info"]], destination)
        else:
            self.assertEqual(body["msg_type"], 0)
            self.assertIn(answer, body["content"])
        self.messages[msg_id] = time.monotonic()
        return httpx.Response(200, json={"id": "ok-" + msg_id})

    async def gateway(self, ws):
        async def send(frame):
            await ws.send(json.dumps(frame))

        async def confirm():
            beat = json.loads(await asyncio.wait_for(ws.recv(), 3))
            self.assertEqual(beat["op"], 1)
            await send(dict(op=11))

        try:
            await send(dict(op=10, d=dict(heartbeat_interval=1000)))
            auth = json.loads(await asyncio.wait_for(ws.recv(), 5))
            self.identifies.append(auth["op"])
            if len(self.identifies) == 1:
                self.assertEqual(auth["op"], 2)
                await send(dict(op=0, t="READY", s=1, d=dict(session_id="offline")))
                started = time.monotonic()
                for i in range(6):
                    await send(packet(i))
                for _ in range(5):
                    await confirm()
                    if self.fetching.is_set() and self.thinking.is_set() and len(self.messages) == 2:
                        break
                self.assertTrue(self.thinking.is_set() and self.fetching.is_set())
                self.assertEqual(set(self.messages), {"m3", "m4"})
                self.metrics["fast_reply_ms"] = round((max(self.messages.values()) - started) * 1000, 2)
                self.disconnect = time.monotonic()
                await send(dict(op=7))
                await ws.wait_closed()
                return
            self.assertEqual(self.identifies, [2, 6])
            self.assertEqual(auth["d"]["seq"], 7)
            # All six previous commands are replayed before the resume confirmation.
            for i in range(len(EVENTS)):
                await send(packet(i))
            await confirm()
            self.assertEqual(set(self.messages), {"m3", "m4"})
            self.assertEqual(self.health.counts["accepted"], 6)
            await send(dict(op=0, t="RESUMED", s=13, d={}))
            await confirm()
            self.assertEqual(self.health.counts["resumes"], 1)
            self.metrics["resumed_and_ack_seconds"] = round(time.monotonic() - self.disconnect, 3)
            self.release.set()
            while True:
                await confirm()
        except ConnectionClosed:
            pass
        except Exception as exc:
            self.faults.append(type(exc).__name__ + ": " + str(exc)[:130])
            self.release.set()

    async def test_C271_mixed_group_and_dm_commands_survive_a_live_socket_change(self):
        http = httpx.AsyncClient
        connection = service._DirectConnection
        config = Settings("official", app_id="1", secret="fixture")

        def mock_http(*args, **kwargs):
            return http(*args, **kwargs, transport=httpx.MockTransport(self.receive))

        def mock_buckler(client, *, rotate):
            self.assertIs(rotate, True)
            return BucklerClient(client, cookie_file=self.cookie, interval=0, rotate=rotate)

        async with serve(self.gateway, "127.0.0.1", 0) as server:
            dest = "ws://127.0.0.1:" + str(server.sockets[0].getsockname()[1])

            def redirect(url, **kwargs):
                self.assertEqual(url, "wss://fixture.qq.com")
                kwargs.pop("ssl", None)
                return connection(dest, **kwargs)

            with ExitStack() as stack:
                stack.enter_context(patch.object(service, "_DirectConnection", redirect))
                stack.enter_context(patch.object(service, "BucklerClient", mock_buckler))
                stack.enter_context(patch.object(httpx, "AsyncClient", mock_http))
                stack.enter_context(
                    patch.multiple(
                        sf6_ai,
                        AI_ENABLED=True,
                        AI_API_KEY="fixture",
                        AI_MODEL="fixture",
                        AI_BASE_URL="https://model.invalid/v1",
                    )
                )
                worker = asyncio.create_task(service.run(config, self.health, storage=self.db))
                try:
                    end = time.monotonic() + 32
                    while self.health.counts["delivered"] < len(EVENTS):
                        if worker.done():
                            await worker
                            self.fail("worker stopped early")
                        self.assertFalse(self.faults)
                        self.assertLess(time.monotonic(), end)
                        await asyncio.sleep(0.05)
                finally:
                    self.release.set()
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)

        self.assertFalse(self.faults)
        self.assertEqual(self.identifies, [2, 6])
        self.assertEqual(self.health.state, "stopped")
        self.assertEqual(len(self.messages), 12)
        self.assertEqual(self.models, 2)
        self.assertEqual(len(self.uploads), 5)
        self.assertEqual(await self.db.binding("official:1:dm:g"), SID)
        self.assertIsNone(await self.db.binding("official:1:group:west:g"))
        counts = self.health.counts
        self.assertEqual((counts["accepted"], counts["duplicate"], counts["delivered"]), (12, 6, 12))
        self.assertEqual((counts["outages"], counts["recoveries"], counts["resumes"]), (1, 1, 1))
        self.assertGreaterEqual(counts["heartbeats"], 3)
        for k in ("dropped", "paused", "timeout", "expired", "error", "send_error", "cancelled"):
            self.assertEqual(counts[k], 0, k)
        if os.getenv("TEST_EVIDENCE"):
            folder = Path(os.environ["TEST_EVIDENCE"]) / "C271" / os.environ["TEST_BATCH"]
            folder.mkdir(parents=True)
            metrics = dict(
                self.metrics,
                counts=dict(counts),
                images=len(self.uploads),
                models=self.models,
                commands=len(self.messages),
            )
            (folder / "workload.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf8")
