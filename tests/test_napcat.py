"""OneBot v11 compatibility without a personal login."""

import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from src import config
from src.messaging import DeliveryError, Message, StopService


class Socket:
    def __init__(self):
        self.writes = asyncio.Queue()
        self.frames = asyncio.Queue()

    async def send(self, data):
        await self.writes.put(json.loads(data))

    async def recv(self):
        return await self.frames.get()

    async def frame(self, data):
        await self.frames.put(json.dumps(data))

    async def request(self, action):
        data = await asyncio.wait_for(self.writes.get(), 1)
        if data["action"] != action:
            raise AssertionError(data["action"])
        return data

    async def reply(self, req, data):
        await self.frame({"status": "ok", "retcode": 0, "data": data, "echo": req["echo"]})


def msg(text, **options):
    result = {
        "post_type": "message",
        "message_type": "group",
        "self_id": 42,
        "group_id": 18,
        "message_id": 99,
        "user_id": 7,
        "sender": {"card": "春日"},
        "raw_message": text,
    }
    result.update(options)
    return result


class Nap(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertTrue((config.ROOT_DIR / "src/napcat.py").is_file(), "Missing NapCat adapter")
        from src import napcat

        self.napcat = napcat
        self.sock = Socket()
        self.events = []
        self.states = []
        self.nap = napcat.NapCat(self.sock, status=self.states.append)
        self.task = None

    async def asyncTearDown(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)

    async def start(self):
        online = asyncio.Event()
        self.task = asyncio.create_task(self.nap.listen(self.events.append, ready=online.set))
        request = await self.sock.request("get_status")
        await self.sock.reply(request, {"good": True, "online": True})
        await asyncio.wait_for(online.wait(), 1)

    async def wait_for_state(self, predicate):
        async def check():
            while not predicate():
                if self.task.done():
                    await self.task
                await asyncio.sleep(0.002)

        await asyncio.wait_for(check(), 1)

    async def test_C024_array_messages_preserve_mentions_and_command(self):
        data = msg(
            "ignore",
            message=[
                {"type": "at", "data": {"qq": "42"}},
                {"type": "text", "data": {"text": " /card "}},
                {"type": "at", "data": {"qq": "9"}},
            ],
        )
        event = self.napcat.parse_message(data)
        self.assertEqual(
            (event.sender, event.target, event.text, event.mentioned), ("7", "9", "/card", True)
        )
        self.assertEqual(event.nickname, "春日")
        self.assertEqual(self.napcat.parse_message(msg("[CQ:at,qq=42,name=robot] 你好")).text, "你好")
        self.assertEqual(self.napcat.parse_message(msg("/dashboard [CQ:at,qq=9]")).target, "9")
        self.assertIsNone(self.napcat.parse_message(msg("/help", user_id=42)))
        self.assertIsNone(self.napcat.parse_message(msg("/help", message_type="private")))

    async def test_C025_batched_packets_survive_malformed_frame(self):
        await self.start()
        await self.sock.frames.put("unparseable")
        await self.sock.frame([None, "no", {}, msg("/help"), msg("/myid", message_id=100)])
        await self.wait_for_state(lambda: len(self.events) == 2)
        self.assertEqual([ev.message_id for ev in self.events], ["99", "100"])

    async def test_C026_silent_offline_pauses_no_login_requests(self):
        await self.start()

        def beat(online):
            return {
                "post_type": "meta_event",
                "meta_event_type": "heartbeat",
                "status": {"online": online, "good": True},
            }

        await self.sock.frame([beat(False), msg("/help"), beat(True), msg("/card", message_id=101)])
        await self.wait_for_state(lambda: len(self.events) > 0)
        self.assertEqual([m.text for m in self.events], ["/card"])
        self.assertIn("account_offline", self.states)
        self.assertTrue(self.sock.writes.empty())

    async def test_C027_kick_stops_without_reauthentication(self):
        await self.start()
        await self.sock.frame({"post_type": "notice", "notice_type": "bot_offline", "reason": "sensitive"})
        with self.assertRaises(StopService) as stopped:
            await asyncio.wait_for(self.task, 1)
        self.assertNotIn("sensitive", str(stopped.exception))
        self.assertTrue(self.sock.writes.empty())

    async def test_C028_echo_out_of_order_text_is_always_literal(self):
        await self.start()
        literal = "[CQ:at,qq=all] [CQ:image,file=remote]"
        a = asyncio.create_task(self.nap.send_text(Message("18", "7", "m", "/ai"), literal))
        b = asyncio.create_task(self.nap.send_text(Message("18", "8", "n", "/ai"), "hello"))
        first = await self.sock.request("send_group_msg")
        second = await self.sock.request("send_group_msg")
        self.assertEqual(
            first["params"]["message"],
            [{"type": "at", "data": {"qq": "7"}}, {"type": "text", "data": {"text": " " + literal}}],
        )
        await self.sock.reply(second, {"message_id": 1})
        await asyncio.wait_for(b, 1)
        self.assertFalse(a.done())
        await self.sock.reply(first, {"message_id": 2})
        await asyncio.wait_for(a, 1)
        self.assertFalse(self.nap.pending)

    async def test_C029_disconnected_drops_old_receipts_fast(self):
        await self.start()
        call = asyncio.create_task(self.nap.send_text(Message("18", "7", "m", "/ai"), "hello"))
        await self.sock.request("send_group_msg")
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        with self.assertRaises(DeliveryError):
            await asyncio.wait_for(call, 1)
        self.assertFalse(self.nap.pending)

    async def test_C030_send_failure_no_retry_or_raw_error(self):
        await self.start()
        with TemporaryDirectory() as d:
            path = Path(d) / "a.png"
            path.write_bytes(b"\x89PNG\r\n\x1a\npng")
            call = asyncio.create_task(self.nap.send_image(Message("18", "7", "m", "/card"), path))
            req = await self.sock.request("send_group_msg")
            self.assertEqual(req["params"]["message"][-1]["type"], "image")
            await self.sock.frame(
                {"status": "failed", "retcode": 1200, "wording": "unsafe", "echo": req["echo"]}
            )
            with self.assertRaises(DeliveryError) as exc:
                await asyncio.wait_for(call, 1)
            self.assertNotIn("unsafe", str(exc.exception))
            self.assertTrue(self.sock.writes.empty())

    async def test_C031_timeout_frees_pending_without_resend(self):
        await self.start()
        with self.assertRaises(DeliveryError):
            await self.nap.call("get_status", {}, timeout=0.04)
        self.assertEqual(self.sock.writes.qsize(), 1)
        self.assertFalse(self.nap.pending)

    async def test_C032_scope_member_list_and_history(self):
        await self.start()
        members = asyncio.create_task(self.nap.members("18"))
        request = await self.sock.request("get_group_member_list")
        self.assertEqual(request["params"], {"group_id": 18})
        await self.sock.reply(request, [{"user_id": 7, "card": "A"}, {"user_id": 8, "nickname": "B"}])
        self.assertEqual(await members, {"7": "A", "8": "B"})
        event = self.napcat.parse_message(msg("【问题】"))
        history = asyncio.create_task(self.nap.history(event))
        req = await self.sock.request("get_group_msg_history")
        await self.sock.reply(
            req,
            {
                "messages": [
                    msg("other", message_id=4, group_id=2),
                    msg("self", message_id=1, user_id=42),
                    msg("【问题】"),
                    msg("[CQ:at,qq=9]练升龙", message_id=2),
                ]
            },
        )
        self.assertEqual(await history, "春日: 练升龙")

    async def test_C159_offline_heartbeat_cannot_destroy_pending_status_ack(self):
        self.task = asyncio.create_task(self.nap.listen(self.events.append))
        request = await self.sock.request("get_status")
        await self.sock.frame(
            {"post_type": "meta_event", "meta_event_type": "heartbeat", "status": {"online": False}}
        )
        await self.sock.reply(request, {"online": False})
        await self.wait_for_state(lambda: self.nap.checked)
        self.assertFalse(self.task.done())
        self.assertFalse(self.nap.online)
        await self.sock.frame([{"meta_event_type": "heartbeat", "status": {"online": True}}, msg("/help")])
        await self.wait_for_state(lambda: bool(self.events))
        self.assertTrue(self.sock.writes.empty())

    async def test_C160_newer_offline_heartbeat_wins_over_old_status_response(self):
        self.task = asyncio.create_task(self.nap.listen(self.events.append))
        request = await self.sock.request("get_status")
        await self.sock.frame({"meta_event_type": "heartbeat", "status": {"online": False}})
        await self.sock.reply(request, {"online": True})
        await self.wait_for_state(lambda: self.nap.checked)
        self.assertFalse(self.nap.online)
        with self.assertRaises(DeliveryError):
            await self.nap.send_text(Message("7", "99", "1", "/help"), "answer")
        self.assertTrue(self.sock.writes.empty())

    async def test_C161_unconfigured_first_heartbeat_never_becomes_a_second_login_info_call(self):
        await self.sock.frame({"meta_event_type": "heartbeat", "status": {"online": True}, "self_id": 42})
        self.task = asyncio.create_task(self.nap.listen(self.events.append))
        await self.wait_for_state(lambda: self.nap.checked or not self.sock.writes.empty())
        if not self.sock.writes.empty():
            q = await self.sock.request("get_status")
            await self.sock.reply(q, {"online": True})
        await self.wait_for_state(lambda: self.nap.checked)
        self.assertEqual(self.nap.self_id, "42")

    async def test_C162_explicit_pin_checked_before_any_message_is_dispatched(self):
        nap = self.napcat.NapCat(self.sock, expected_self="42")
        self.task = asyncio.create_task(nap.listen(self.events.append))
        q = await self.sock.request("get_login_info")
        await self.sock.frame(msg("/help", self_id=42))
        await self.sock.reply(q, {"user_id": 41})
        with self.assertRaisesRegex(StopService, "account_mismatch"):
            await asyncio.wait_for(self.task, 1)
        self.assertFalse(self.events)

    async def test_C163_offline_transition_invalidates_inflight_send_receipts(self):
        await self.start()
        send = asyncio.create_task(self.nap.send_text(Message("18", "7", "x", "/help"), "answer"))
        req = await self.sock.request("send_group_msg")
        await self.sock.frame({"meta_event_type": "heartbeat", "status": {"online": False}})
        with self.assertRaises(DeliveryError):
            await send
        await self.sock.reply(req, {"message_id": 1})
        await asyncio.sleep(0.02)
        self.assertFalse(self.nap.pending)
        self.assertTrue(self.sock.writes.empty())

    async def test_C164_offline_probe_is_a_terminal_result_without_dispatch(self):
        self.task = asyncio.create_task(self.nap.listen(None, probe=True))
        req = await self.sock.request("get_status")
        await self.sock.reply(req, {"online": False})
        with self.assertRaisesRegex(StopService, "onebot_account_offline"):
            await self.task

    async def test_C165_reconnection_keeps_first_account_pin_for_service_lifetime(self):
        from unittest.mock import AsyncMock, patch

        from src import runtime, service
        from src.database import SimpleDB
        from src.messaging import Disconnected

        links = []

        async def retry(connect, health):
            return await runtime.reconnect(connect, health, sleep=AsyncMock())

        class Wire:
            def __init__(self, *args, **kwargs):
                links.append(self)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        pins = []

        class Adapter:
            def __init__(inner, ws, expected_self="", status=None):
                pins.append(expected_self)
                inner.self_id = expected_self

            async def listen(inner, emit, ready=None):
                if len(pins) == 1:
                    inner.self_id = "42"
                    raise Disconnected("test")
                raise StopService("test_done")

        with TemporaryDirectory() as work, patch.object(service, "_DirectConnection", Wire), patch.object(
            service, "NapCat", Adapter
        ), patch.object(service, "reconnect", retry), self.assertLogs("src.runtime"):
            with self.assertRaisesRegex(StopService, "test_done"):
                await service.run(
                    config.Settings("napcat", ws_url="ws://127.0.0.1:1"),
                    runtime.Health(None, "napcat"),
                    storage=SimpleDB(Path(work) / "unit.db"),
                )
        self.assertEqual(pins, ["", "42"])
