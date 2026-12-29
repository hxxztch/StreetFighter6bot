"""Offline inbound event to final wire format with real charts, SQLite and reply IDs."""

import asyncio
import base64
import json
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image
from samples import board, player

from src.charts import output_path
from src.commands import Commands
from src.config import Settings
from src.database import SimpleDB
from src.messaging import DeliveryError, Message, UserError
from src.napcat import NapCat, parse_message
from src.official import OfficialAPI, parse_event
from src.runtime import Dispatcher, Health


class Delivery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name)
        self.disk = self.path / "charts"
        location = patch.object(output_path, "CHART_OUTPUT_DIR", self.disk)
        location.start()
        self.addCleanup(location.stop)
        self.db = SimpleDB(self.path / "test.db")
        self.players = AsyncMock()
        self.players.get.return_value = player()
        self.sent = []
        self.ready = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.status = 200
        self.file_status = 200

        async def fake(req):
            self.sent.append((req.url.path, json.loads(req.content)))
            if req.url.path == "/app/getAppAccessToken":
                self.ready.set()
                await self.release.wait()
                return httpx.Response(200, json={"access_token": "sample", "expires_in": 7200})
            if req.url.path.endswith("files"):
                return httpx.Response(self.file_status, json={"file_info": "temp-upload"})
            return httpx.Response(self.status, json={"id": "sample-message"})

        self.client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
        self.api = OfficialAPI("12", "sample", self.client)
        self.app = Commands(Settings("official", app_id="12"), self.db, self.players)
        self.health = Health(self.path / "h", "official")

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.app.close()

    def image(self, encoded):
        binary = base64.b64decode(encoded, validate=True)
        self.assertLessEqual(len(binary), 4194304)
        with Image.open(BytesIO(binary)) as png:
            self.assertEqual((png.format, png.width), ("PNG", 1440))
            png.verify()
        self.assertFalse(self.disk.exists(), "Bot should not persist player charts")

    async def dispatch(self, msg, link):
        worker = Dispatcher(self.app, link, self.health)
        worker.start()
        try:
            worker.submit(msg)
            worker.submit(msg)
            await asyncio.wait_for(worker.drain(), 10)
            self.assertEqual(self.health.counts["delivered"], 1)
        finally:
            await worker.close()

    async def test_C100_official_c2c_card_scoped_upload_and_reply(self):
        msg = parse_event(
            "C2C_MESSAGE_CREATE",
            {"id": "evt-100", "content": "/card 1000000001", "author": {"user_openid": "tester"}},
        )
        await self.dispatch(msg, self.api)
        self.assertEqual(
            [p for p, _ in self.sent],
            ["/app/getAppAccessToken", "/v2/users/tester/files", "/v2/users/tester/messages"],
        )
        self.image(self.sent[1][1]["file_data"])
        self.assertFalse(self.sent[1][1]["srv_send_msg"])
        self.assertEqual(
            self.sent[2][1],
            dict(content=" ", msg_type=7, media={"file_info": "temp-upload"}, msg_id="evt-100", msg_seq=1),
        )

    async def test_C101_napcat_dashboard_target_and_inline_attachment(self):
        self.app = Commands(Settings("napcat"), self.db, self.players)
        nap = NapCat(None)
        nap.call = AsyncMock(return_value={"message_id": 1})
        msg = parse_message(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 18,
                "user_id": 32,
                "message_id": 24,
                "self_id": 55,
                "raw_message": "[CQ:at,qq=55] /dashboard 1000000001",
            }
        )
        await self.dispatch(msg, nap)
        action, body, _ = nap.call.await_args.args
        self.assertEqual((action, body["group_id"]), ("send_group_msg", 18))
        mention, media = body["message"]
        self.assertEqual(mention, {"type": "at", "data": {"qq": "32"}})
        encoded = media["data"]["file"]
        self.assertTrue(encoded.startswith("base64://"))
        self.image(encoded.split("//", 1)[1])

    async def test_C102_no_upload_for_empty_or_oversize_image(self):
        nap = NapCat(None)
        nap.call = AsyncMock()
        for link in [self.api, nap]:
            for data in [b"", b"\0" * 4194305]:
                with self.assertRaisesRegex(DeliveryError, "image_size_invalid"):
                    await link.send_image(Message("12", "55", "e", "/card"), data)
        self.assertEqual(self.sent, [])
        nap.call.assert_not_called()

    async def test_C103_weekly_overflow_has_all_members_via_pages(self):
        rows = board(53)
        calls = []
        from src.charts import weekly_renderer as weekly

        original = weekly._row

        def collect(page, entry):
            calls.append(entry["rank"])
            original(page, entry)

        self.app._board = AsyncMock(return_value=(rows, ""))
        with patch.object(weekly, "_row", collect):
            for num in (1, 2):
                msg = Message("group", "sender", "e", f"/weekly {num}", mentioned=True)
                result = await self.app.execute(msg, self.api)
                self.assertIsInstance(result, bytes)
                self.image(base64.b64encode(result))
            self.assertEqual(calls, list(range(1, 54)))
            with self.assertRaises(UserError):
                await self.app.execute(Message("group", "sender", "e", "/weekly 3"), self.api)
            for arg in ("0", "负一", "999999", "-1"):
                result = await self.app.execute(Message("group", "sender", "e", "/weekly " + arg), self.api)
                self.assertIn("页", str(result)[:50])

    async def test_C104_concurrent_first_sends_share_token_without_dropping_one(self):
        self.release.clear()
        msg = Message("group", "alice", "first", "/help")
        first = asyncio.create_task(self.api.send_text(msg, "hello"))
        await asyncio.wait_for(self.ready.wait(), 2)
        second = asyncio.create_task(self.api.send_text(Message("group", "bob", "second", "/help"), "hi"))
        await asyncio.sleep(0.01)
        self.release.set()
        await asyncio.gather(first, second)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual({body["msg_id"] for _, body in self.sent[1:]}, {"first", "second"})

    async def test_C105_send_429_suppresses_more_sends_but_not_heartbeat_token(self):
        self.status = 429
        with self.assertRaises(DeliveryError):
            await self.api.send_text(Message("x", "u", "1", "/help"), "first")
        with self.assertRaises(DeliveryError):
            await self.api.send_text(Message("y", "v", "2", "/help"), "other")
        self.assertEqual(await self.api.token(), "sample")
        self.assertEqual(len(self.sent), 2)

    async def test_C106_all_or_ambiguous_mention_never_looks_up_self(self):
        source = {"author": {"member_openid": "a"}, "id": "e", "group_openid": "g"}
        for addition in [
            {"content": "/card <@all>"},
            {"content": "/card", "mentions": [{"scope": "all"}]},
            {"content": "/card <@alice> <@bob>"},
        ]:
            msg = parse_event("GROUP_AT_MESSAGE_CREATE", dict(source, **addition))
            await self.db.bind(self.app.member(msg), "1000000001")
            with self.assertRaises(UserError):
                await self.app.execute(msg, self.api)
        self.players.get.assert_not_called()

    async def test_C254_platform_cooldown_avoids_silent_mutation_and_expensive_work(self):
        self.status = 429
        with self.assertRaises(DeliveryError):
            await self.api.send_text(Message("g", "p", "m", "/help"), "try")
        worker = Dispatcher(self.app, self.api, self.health, can_reply=self.api.can_reply)
        worker.start()
        try:
            bind = Message("g", "p", "bind", "/bind 1000000001")
            worker.submit(bind)
            worker.submit(Message("g", "p", "card", "/card 1000000001"))
            await asyncio.wait_for(worker.drain(), 2)
            self.assertIsNone(await self.db.binding(self.app.member(bind)))
            self.players.get.assert_not_awaited()
            self.assertEqual(len(self.sent), 2)
            self.assertEqual(self.health.counts["paused"], 2)
            self.assertFalse(self.health.counts["delivered"])
        finally:
            await worker.close()

    async def deliver_card(self, who):
        self.app.charts.card = AsyncMock(return_value=b"png")
        worker = Dispatcher(self.app, self.api, self.health, can_reply=self.api.can_reply)
        worker.start()
        try:
            worker.submit(Message("g", who, "m-" + who, "/card 1000000001"))
            await asyncio.wait_for(worker.drain(), 2)
        finally:
            await worker.close()

    async def test_C255_only_definitive_file_denial_allows_text_instead(self):
        self.file_status = 403
        await self.deliver_card("first")
        await self.deliver_card("second")
        paths = [path for path, _ in self.sent]
        self.assertEqual(
            paths[1:], ["/v2/groups/g/files", "/v2/groups/g/messages", "/v2/groups/g/messages"]
        )
        messages = [body for path, body in self.sent if path.endswith("messages")]
        self.assertEqual([b["msg_id"] for b in messages], ["m-first", "m-second"])
        for body in messages:
            self.assertEqual((body["msg_seq"], body["msg_type"]), (1, 0))
            self.assertIn("图片", body["content"])
        self.players.get.assert_awaited_once()
        self.assertEqual(self.health.counts["media_blocked"], 2)
        self.assertEqual(self.health.counts["delivered"], 2)

    async def test_C256_uncertain_upload_never_falls_back_or_resubmits(self):
        self.file_status = 503
        await self.deliver_card("first")
        self.assertEqual([p for p, _ in self.sent][1:], ["/v2/groups/g/files"])
        self.assertEqual(self.health.counts["delivered"], 0)
        self.assertEqual(self.health.counts["send_error"], 1)

    async def test_C257_after_media_submission_no_second_passive_reply(self):
        self.status = 403
        await self.deliver_card("first")
        self.assertEqual([p for p, _ in self.sent][1:], ["/v2/groups/g/files", "/v2/groups/g/messages"])
        self.assertEqual(self.sent[-1][1]["msg_type"], 7)
        self.assertEqual(self.health.counts["delivered"], 0)
        self.assertEqual(self.health.counts["send_error"], 1)
