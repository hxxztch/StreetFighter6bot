"""Quantify intentional refusals independently of network and worker errors."""

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from test_runtime import event

from src.commands import Commands
from src.config import Settings
from src.messaging import Message
from src.runtime import Admission, Dispatcher, Health, health_status


class Limits(unittest.TestCase):
    def test_C200_admission_memory_bounded_on_fifty_thousand_distinct_rooms(self):
        gate = Admission()
        for i in range(50000):
            msg = event(str(i), "/card", str(i), str(i))
            self.assertIsNone(gate.refusal(msg, "card"))
        self.assertLessEqual(len(gate.groups), 256)
        self.assertLessEqual(len(gate.next_allowed), 4096)
        self.assertLessEqual(len(gate.seen), 4096)
        self.assertEqual(gate.refusal(msg, "card"), "duplicate")

    def test_C201_room_refresh_and_owner_limits_are_independent(self):
        gate = Admission()
        with patch("src.runtime.time.monotonic", return_value=10) as clock:
            self.assertIsNone(gate.refusal(event(1), "weekrefresh"))
            self.assertEqual(gate.refusal(event(2), "ai"), "rate_limited")
            self.assertIsNone(gate.refusal(event(3), "help"))
            self.assertEqual(gate.refusal(event(4, user="x"), "weekrefresh"), "rate_limited")
            self.assertIsNone(gate.refusal(event(5, user="x", group="other"), "weekrefresh"))
            self.assertIsNone(gate.refusal(Message("g", "abc", "1", "/card", direct=True), "card"))
            clock.return_value = 16
            self.assertIsNone(gate.refusal(event(6), "card"))
            clock.return_value = 190
            self.assertIsNone(gate.refusal(event(7, user="x"), "weekrefresh"))

    def test_C202_sliding_window_expires_exactly_on_boundary(self):
        gate = Admission()
        with patch("src.runtime.time.monotonic", return_value=100) as clock:
            for n in range(20):
                self.assertIsNone(gate.refusal(event(n, user=str(n)), "help"))
            self.assertEqual(gate.refusal(event(21, user="x"), "help"), "rate_limited")
            self.assertIsNone(gate.refusal(event(22, user="x", group="other"), "help"))
            clock.return_value = 160
            self.assertEqual(gate.refusal(event(21, user="x"), "help"), "duplicate")
            self.assertIsNone(gate.refusal(event(23, user="x"), "help"))


class CounterDisplay(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.status = Path(root.name) / "health.json"
        self.health = Health(self.status, "official")
        self.link = AsyncMock()
        self.app = Commands(Settings("official", app_id="1"), AsyncMock(), None)
        self.app.db.claim.return_value = True
        self.worker = Dispatcher(self.app, self.link, self.health)

    async def asyncTearDown(self):
        await self.worker.close()
        await self.app.close()

    async def test_C203_full_queue_reported_separately_from_replays_and_cooldowns(self):
        self.worker.submit(event(0, user="0"))
        self.worker.submit(event(1, user="0"))
        for i in range(2, 11):
            self.worker.submit(event(i, user=str(i)))
        self.worker.submit(event(0, user="0"))
        self.worker.submit(event(11, user="11"))
        self.worker.submit(event(11, user="11"))
        self.health.write()
        counts = health_status(self.status)["counts"]
        self.assertEqual(counts["accepted"], 10)
        self.assertEqual(counts.get("duplicate"), 2)
        self.assertEqual(counts.get("queue_full"), 1)
        self.assertEqual(counts.get("rate_limited"), 1)
        self.assertEqual(counts["dropped"], 2)
        self.assertEqual(self.worker.queued, 10)
        self.app.db.claim.assert_not_called()

    async def test_C204_persistent_and_memory_replays_counted_once(self):
        self.app.db.claim.return_value = False
        self.worker.start()
        self.worker.submit(event(1))
        self.worker.submit(event(1))
        await asyncio.wait_for(self.worker.drain(), 2)
        self.assertEqual(self.health.counts["duplicate"], 2)
        self.assertFalse(self.health.counts["dropped"])
        self.assertEqual(self.app.db.claim.await_count, 1)
        self.link.send_text.assert_not_awaited()

    async def test_C205_blank_result_cannot_raise_delivery_counter(self):
        self.app.execute = AsyncMock(return_value="  \x00  ")
        self.worker.start()
        self.worker.submit(event(1))
        await asyncio.wait_for(self.worker.drain(), 2)
        self.assertFalse(self.health.counts["delivered"])
        self.link.send_text.assert_not_awaited()
