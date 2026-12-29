import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from src import config
from src.commands import Commands
from src.database import SimpleDB
from src.messaging import DeliveryError, Disconnected, Message, StopService, UserError


class Link:
    def __init__(self):
        self.receipts = []
        self.fail = False
        self.hang = asyncio.Event()

    async def send_text(self, msg, text):
        self.receipts.append((msg.message_id, text))
        if self.fail:
            raise DeliveryError("timeout")

    async def send_image(self, msg, path):
        self.receipts.append((msg.message_id, path))


def event(seq, text="/help", user="abc", group="g"):
    return Message(group, user, str(seq), text, mentioned=True)


class Runtime(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertTrue((config.ROOT_DIR / "src/runtime.py").is_file(), "Need service lifetime management")
        from src import runtime

        self.rt = runtime
        self.root = TemporaryDirectory()
        self.folder = Path(self.root.name)
        self.db = SimpleDB(self.folder / "test.db")
        self.health = runtime.Health(self.folder / "health.json", "official")
        self.app = Commands(
            config.Settings("official", app_id="1", groups=frozenset(("g",))), self.db, None
        )
        self.link = Link()
        self.dispatcher = runtime.Dispatcher(self.app, self.link, self.health)
        self.dispatcher.start()

    async def asyncTearDown(self):
        if hasattr(self, "root"):
            await self.dispatcher.close()
            await self.app.close()
            self.root.cleanup()

    async def drain(self, seconds=4):
        await asyncio.wait_for(self.dispatcher.drain(), seconds)

    async def test_C073_duplicate_or_disallowed_never_reaches_handler(self):
        for _ in range(45):
            self.dispatcher.submit(event(1))
        self.dispatcher.submit(event(2, group="unknown"))
        await self.drain()
        self.assertEqual(len(self.link.receipts), 1)
        again = self.rt.Dispatcher(self.app, self.link, self.health)
        again.start()
        try:
            again.submit(event(1))
            await asyncio.wait_for(again.drain(), 1)
            self.assertEqual(len(self.link.receipts), 1)
        finally:
            await again.close()

    async def test_C074_timeout_never_causes_second_reply(self):
        self.link.fail = True
        self.dispatcher.submit(event(1))
        await self.drain()
        self.assertEqual(len(self.link.receipts), 1)
        self.assertEqual(self.health.counts["send_error"], 1)
        self.link.fail = False
        self.dispatcher.submit(event(2, user="other"))
        await self.drain()
        self.assertEqual(len(self.link.receipts), 2)

    async def test_C075_backpressure_bounded_under_flood(self):
        for i in range(2000):
            self.dispatcher.submit(event(i, "/dashboard", user=str(i)))
        self.assertLessEqual(self.dispatcher.queued, 24)
        self.assertGreater(self.health.counts["dropped"], 1900)
        self.assertLessEqual(len(asyncio.all_tasks()), 12)

    async def test_C076_light_commands_respond_while_fetch_is_stuck(self):
        done = asyncio.Event()
        old = self.app.execute

        async def hang(msg, link):
            if msg.text == "/help":
                result = await old(msg, link)
                done.set()
                return result
            await self.link.hang.wait()

        self.app.execute = hang
        for i in range(5):
            self.dispatcher.submit(event(i, "/card", user=str(i)))
        self.dispatcher.submit(event("fast", "/help"))
        await asyncio.wait_for(done.wait(), 1.5)
        self.link.hang.set()
        await self.drain()
        self.assertEqual(self.link.receipts[0][0], "fast")

    async def test_C077_failures_are_sanitized_and_workers_survive(self):
        async def dispatch(msg, link):
            if msg.sender == "a":
                raise RuntimeError("PRIVATE_TEST_DETAIL")
            if msg.sender == "b":
                raise UserError("未找到该玩家")
            return "正常"

        self.app.execute = dispatch
        for user in ("a", "b", "c"):
            self.dispatcher.submit(event(user, user=user))
        await self.drain()
        self.assertEqual(len(self.link.receipts), 3)
        self.assertNotIn("PRIVATE_TEST_DETAIL", str(self.link.receipts))
        self.assertIn("未找到该玩家", str(self.link.receipts))
        self.assertIn("正常", str(self.link.receipts))

    async def test_C078_permanent_rejection_is_not_restarted(self):
        times = []

        async def connect():
            times.append(1)
            raise StopService("onebot_kicked")

        with self.assertRaises(StopService):
            await asyncio.wait_for(self.rt.reconnect(connect, self.health), 1)
        self.assertEqual(len(times), 1)

    async def test_C079_transport_errors_back_off_with_ceiling_and_retry_after(self):
        waits = []

        async def delay(seconds):
            waits.append(seconds)

        async def connect():
            if not waits:
                raise Disconnected("rate_limit", 60)
            if len(waits) < 9:
                raise OSError("PRIVATE")
            raise StopService("finish")

        with self.assertRaises(StopService):
            await self.rt.reconnect(connect, self.health, sleep=delay)
        self.assertGreaterEqual(waits[0], 60)
        self.assertGreater(waits[3], waits[1])
        self.assertLessEqual(max(waits), 300)

    async def test_C080_lock_exclusive_reusable_after_release(self):
        lock = self.folder / "bot.lock"
        with self.rt.instance(lock):
            with self.assertRaises(StopService):
                with self.rt.instance(lock):
                    self.fail("two owners")
        with self.rt.instance(lock):
            self.assertTrue(lock.exists())

    async def test_C081_health_no_secrets_and_staleness_detected(self):
        self.health.set("online")
        self.health.write()
        active = self.rt.health_status(self.health.path)
        self.assertEqual(active["state"], "online")
        self.assertNotIn("PRIVATE", str(active))
        with patch("src.runtime.time.time", return_value=active["updated"] + 120):
            self.assertEqual(self.rt.health_status(self.health.path)["state"], "stale")
        self.health.path.write_text("invalid", encoding="utf8")
        self.assertEqual(self.rt.health_status(self.health.path)["state"], "unknown")

    async def test_C082_inflight_timeout_yields_one_public_response(self):
        async def stuck(msg, link):
            await self.link.hang.wait()

        self.app.execute = stuck
        with patch.dict(self.rt.TIMEOUTS, {"card": 0.04}):
            self.dispatcher.submit(event(1, "/card"))
            await self.drain()
        self.assertEqual(len(self.link.receipts), 1)
        self.assertIn("超时", self.link.receipts[0][1])

    async def test_C083_real_socket_closure_code_policy(self):
        for code in (4004, 4914, 4915):
            with self.assertRaises(StopService):
                self.rt.classify_close(code)
        with self.assertRaises(Disconnected) as wait:
            self.rt.classify_close(4008)
        self.assertGreaterEqual(wait.exception.delay, 60)
        for code in (1000, 1006, 4009):
            with self.assertRaises(Disconnected):
                self.rt.classify_close(code)
