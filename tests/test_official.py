"""Official QQ API v2 and gateway tests. HTTP is intercepted at the transport."""

import asyncio
import base64
import json
import os
import secrets
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from src import config


class Config(unittest.TestCase):
    def test_C011_cookie_path_normalized_without_double_data(self):
        self.assertTrue(hasattr(config, "cookie_path"), "Cookie path must have a single resolver")
        for value in ("buckler_cookie.txt", "data/buckler_cookie.txt", "data\\buckler_cookie.txt"):
            self.assertEqual(config.cookie_path(value), config.DATA_DIR / "buckler_cookie.txt")
        dest = Path(os.environ["TEMP"]).resolve() / "external.txt"
        self.assertEqual(config.cookie_path(str(dest)), dest)

    def test_C012_no_automatic_fallback_to_personal_account(self):
        self.assertTrue(hasattr(config, "Settings"), "Missing transport selection")
        env = {
            "QQBOT_APP_ID": "12",
            "ONEBOT_ACCESS_TOKEN": secrets.token_hex(10),
            "ONEBOT_WS_URLS": '["ws://localhost:3333"]',
        }
        with patch.dict(os.environ, env, clear=True):
            with self.assertRaises(ValueError):
                config.Settings.load()
            with patch.dict(os.environ, {"QQBOT_APP_SECRET": secrets.token_hex(10)}):
                cfg = config.Settings.load()
                self.assertEqual(cfg.transport, "official")
                self.assertNotIn(os.environ["QQBOT_APP_SECRET"], repr(cfg))
                self.assertNotIn(os.environ["ONEBOT_ACCESS_TOKEN"], repr(cfg))
                compat = config.Settings.load("napcat")
                self.assertEqual(compat.ws_url, "ws://localhost:3333")
                self.assertFalse(compat.secret)

    def test_C013_refuse_insecure_remote_or_ambiguous_endpoint(self):
        self.assertTrue(hasattr(config, "Settings"), "Missing transport validation")
        for invalid in (
            "ws://other.example",
            "ws://localhost:3333/?access_token=x",
            '["ws://localhost:1","ws://localhost:2"]',
            "http://127.0.0.1:1",
            "ws://bot@127.0.0.1:1",
        ):
            with patch.dict(
                os.environ,
                {"ONEBOT_WS_URLS": invalid, "ONEBOT_ACCESS_TOKEN": secrets.token_hex(16)},
                clear=True,
            ):
                with self.assertRaises(ValueError):
                    config.Settings.load("napcat")


class QQAPI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.code = 200
        self.secret = secrets.token_hex(16)
        self.issued = secrets.token_hex(16)
        self.client = httpx.AsyncClient(transport=httpx.MockTransport(self.respond))

    async def asyncTearDown(self):
        await self.client.aclose()

    async def respond(self, req):
        self.calls.append(req)
        self.assertEqual(req.url.host, "api.bot.qq.com")
        if req.url.path == "/app/getAppAccessToken":
            self.assertEqual(req.method, "POST")
            self.assertNotIn("Authorization", req.headers)
            self.assertTrue(json.loads(req.content) == {"appId": "12", "clientSecret": self.secret})
            await asyncio.sleep(0)
            return httpx.Response(200, json={"access_token": self.issued, "expires_in": "7200"})
        self.assertTrue(req.headers.get("Authorization") == "QQBot " + self.issued)
        if self.code != 200:
            return httpx.Response(self.code, json={"message": "unsafe", "code": 12345})
        if req.url.path == "/gateway":
            self.assertEqual(req.method, "GET")
            return httpx.Response(200, json={"url": "wss://api.sgroup.qq.com/websocket"})
        if req.url.path.endswith("/files"):
            return httpx.Response(200, json={"file_info": "img-ref", "ttl": 60, "file_uuid": "f"})
        return httpx.Response(200, json={"id": "ack"})

    def api(self):
        self.assertTrue(
            (Path(config.ROOT_DIR) / "src/official.py").is_file(), "Official QQ transport missing"
        )
        from src.official import OfficialAPI

        return OfficialAPI("12", self.secret, self.client)

    async def test_C014_gateway_shares_access_token(self):
        api = self.api()
        urls = await asyncio.gather(*(api.gateway() for _ in range(12)))
        self.assertEqual(set(urls), {"wss://api.sgroup.qq.com/websocket"})
        self.assertEqual(len(self.calls), 13)

    async def test_C015_passive_text_and_media_target_exact_group(self):
        api = self.api()
        from src.messaging import Message

        msg = Message("group_A", "member_X", "event-1", "/dashboard")
        await api.send_text(msg, "答复")
        with TemporaryDirectory() as d:
            png = Path(d) / "本地 图片.png"
            png.write_bytes(b"\x89PNG\r\n\x1a\npng-body")
            await api.send_image(Message("group_A", "member_X", "event-2", "/card"), png)
        self.assertEqual(
            [req.url.path for req in self.calls[1:]],
            ["/v2/groups/group_A/messages", "/v2/groups/group_A/files", "/v2/groups/group_A/messages"],
        )
        text, upload, post = [json.loads(req.content) for req in self.calls[1:]]
        self.assertEqual(text, {"msg_type": 0, "content": "答复", "msg_seq": 1, "msg_id": "event-1"})
        self.assertFalse(upload["srv_send_msg"])
        self.assertEqual(upload["file_type"], 1)
        self.assertEqual(base64.b64decode(upload["file_data"]), b"\x89PNG\r\n\x1a\npng-body")
        self.assertEqual(post["msg_id"], "event-2")
        self.assertEqual(post["media"], {"file_info": "img-ref"})
        self.assertEqual(post["msg_type"], 7)
        self.assertEqual(post["msg_seq"], 1)

    async def test_C016_rejected_send_never_replayed(self):
        api = self.api()
        from src.messaging import DeliveryError, Message

        self.code = 429
        with self.assertRaises(DeliveryError) as failure:
            await api.send_text(Message("a", "b", "m", "/help"), "ok")
        self.assertNotIn("unsafe", str(failure.exception))
        self.assertEqual(len(self.calls), 2)
        with self.assertRaises(DeliveryError):
            await api.send_text(Message("a", "b", "m2", "/help"), "ok")
        self.assertEqual(len(self.calls), 2)

    async def test_C017_experience_c2c_uses_correct_path(self):
        api = self.api()
        from src.messaging import Message

        await api.send_text(Message("u", "u", "evt", "/help", direct=True), "hi")
        self.assertEqual(self.calls[-1].url.path, "/v2/users/u/messages")

    async def test_C018_reject_untrusted_websocket(self):
        async def bad(req):
            if req.url.path == "/gateway":
                return httpx.Response(200, json={"url": "wss://qq.com.example.org/gateway"})
            return await self.respond(req)

        async with httpx.AsyncClient(transport=httpx.MockTransport(bad)) as client:
            from src.messaging import StopService
            from src.official import OfficialAPI

            with self.assertRaises(StopService):
                await OfficialAPI("12", self.secret, client).gateway()


class FakeSocket:
    def __init__(self, *frames):
        self.incoming = asyncio.Queue()
        self.sent = []
        for obj in frames:
            self.incoming.put_nowait(json.dumps(obj))

    async def recv(self):
        return await self.incoming.get()

    async def send(self, raw):
        self.sent.append(json.loads(raw))


class Gateway(unittest.IsolatedAsyncioTestCase):
    hello = {"op": 10, "d": {"heartbeat_interval": 40000}}
    ready = {"op": 0, "s": 8, "t": "READY", "d": {"session_id": "s", "user": {"id": "robot"}}}
    event = {
        "op": 0,
        "s": 9,
        "t": "GROUP_AT_MESSAGE_CREATE",
        "d": {
            "id": "m",
            "group_openid": "g",
            "author": {"member_openid": "p"},
            "content": " /card <@v>",
            "mentions": [{"member_openid": "v"}],
        },
    }

    def gateway(self):
        self.assertTrue((Path(config.ROOT_DIR) / "src/official.py").is_file(), "Missing gateway")
        from src.official import Gateway

        return Gateway()

    async def test_C019_handshake_waits_for_ready_then_resumes(self):
        gw = self.gateway()
        from src.messaging import Disconnected

        first = FakeSocket(self.hello, self.ready, self.event, {"op": 7})
        seen = []
        token = secrets.token_hex(10)
        with self.assertRaises(Disconnected):
            await gw.listen(first, token, seen.append)
        self.assertEqual(first.sent[0]["op"], 2)
        self.assertEqual(first.sent[0]["d"]["intents"], 1 << 25)
        self.assertTrue(first.sent[0]["d"]["token"] == "QQBot " + token)
        self.assertEqual(len(seen), 1)
        self.assertEqual(
            (seen[0].group, seen[0].sender, seen[0].target, seen[0].text), ("g", "p", "v", "/card")
        )
        retry = FakeSocket(self.hello, {"op": 0, "t": "RESUMED", "s": 10, "d": {}}, {"op": 9, "d": False})
        with self.assertRaises(Disconnected):
            await gw.listen(retry, token, seen.append)
        self.assertEqual(retry.sent[0]["op"], 6)
        self.assertEqual(retry.sent[0]["d"]["session_id"], "s")
        self.assertEqual(retry.sent[0]["d"]["seq"], 9)
        third = FakeSocket(self.hello, self.ready)
        await gw.listen(third, token, seen.append, probe=True)
        self.assertEqual(third.sent[0]["op"], 2)

    async def test_C020_invalid_interval_stops_before_identify(self):
        gw = self.gateway()
        from src.messaging import Disconnected

        ws = FakeSocket({"op": 10, "d": {"heartbeat_interval": 0}})
        with self.assertRaises(Disconnected):
            await asyncio.wait_for(gw.listen(ws, secrets.token_hex(10), lambda m: None), 1)
        self.assertFalse(ws.sent)

    async def test_C021_probe_never_dispatches(self):
        gw = self.gateway()
        seen = []
        sock = FakeSocket(self.hello, self.ready, self.event)
        await gw.listen(sock, secrets.token_hex(10), seen.append, probe=True)
        self.assertEqual(seen, [])
        self.assertEqual(sock.incoming.qsize(), 1)

    async def test_C022_group_permissions_and_self_ignore(self):
        self.gateway()
        from src.official import parse_event

        ev = dict(self.event["d"])
        self.assertIsNone(parse_event("GROUP_MESSAGE_CREATE", ev))
        self.assertIsNone(
            parse_event("GROUP_AT_MESSAGE_CREATE", dict(ev, author={"bot": True, "member_openid": "me"}))
        )
        self.assertIsNone(parse_event("GROUP_AT_MESSAGE_CREATE", dict(ev, group_openid="../x")))
        self.assertIsNone(parse_event("GROUP_AT_MESSAGE_CREATE", dict(ev, id="")))
        self.assertEqual(parse_event("GROUP_MESSAGE_CREATE", ev, full=True).target, "v")
        data = parse_event(
            "C2C_MESSAGE_CREATE", {"id": "d", "author": {"user_openid": "test"}, "content": "问题"}
        )
        self.assertTrue(data.direct)
        self.assertEqual(data.sender, "test")

    async def test_C023_silent_heartbeat_observation_and_timeout(self):
        from src.messaging import Disconnected

        gw = self.gateway()
        socket = FakeSocket({"op": 10, "d": {"heartbeat_interval": 1000}}, self.ready, self.event)
        observed = []
        with patch("src.official.random.uniform", return_value=0.5):
            listen = asyncio.create_task(
                gw.listen(socket, secrets.token_hex(10), None, heartbeat=lambda: observed.append(True))
            )
            await asyncio.sleep(0.8)
            self.assertFalse(listen.done(), "An observer must not dispatch a group message")
            self.assertEqual(socket.sent[-1], {"op": 1, "d": 9})
            socket.incoming.put_nowait('{"op":11}')
            with self.assertRaisesRegex(Disconnected, "heartbeat_timeout"):
                await asyncio.wait_for(listen, 3)
            self.assertEqual(observed, [True])
