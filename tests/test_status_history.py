"""Keep enough anonymous history to distinguish retries, downtime and an offline account."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from src import runtime


class StatusHistory(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "service.json"
        self.health = runtime.Health(self.path, "official")
        clock = patch.object(runtime, "time")
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.advance(1)

    def advance(self, tick):
        self.clock.monotonic.return_value = tick
        self.clock.time.return_value = 1800000000 + tick

    def read(self):
        return runtime.health_status(self.path)

    def test_C234_three_retries_one_interruption_preserve_starting_cause(self):
        h = self.health
        h.set("connecting")
        h.set("online")
        self.advance(3)
        h.set("reconnecting", "gateway_reconnect")
        for n in (5, 9):
            self.advance(n)
            h.set("connecting")
            h.set("reconnecting", "gateway_network")
        self.advance(16.5)
        h.set("online")
        h.beat()
        h.write()
        info = self.read()
        self.assertEqual(info["state"], "online")
        self.assertEqual(info.get("last_disconnect_reason"), "gateway_reconnect")
        self.assertEqual(info["last_disconnect"], 1800000003)
        self.assertEqual(info["last_recovered"], 1800000016.5)
        self.assertEqual(info["last_outage_seconds"], 13.5)
        self.assertEqual(info["counts"]["outages"], 1)
        self.assertEqual(info["counts"]["recoveries"], 1)
        self.assertFalse(info.get("reason"))

    def test_C235_no_phantom_recovery_on_startup_or_clean_shutdown(self):
        h = self.health
        for state in ("connecting", "reconnecting", "connecting", "online", "stopped"):
            h.set(state)
        result = self.read()
        self.assertFalse(result["counts"].get("outages"))
        self.assertNotIn("last_disconnect", result)
        self.assertNotIn("last_outage_seconds", result)

    def test_C236_account_offline_is_distinct_from_server_reconnect(self):
        h = runtime.Health(self.path, "napcat")
        h.set("online")
        h.set("account_offline")
        self.advance(23)
        h.set("online")
        self.assertEqual(self.read().get("last_disconnect_reason"), "onebot_account_offline")
        self.assertEqual(self.read()["last_outage_seconds"], 22)
        h.set("manual_action", "onebot_kicked")
        state = self.read()
        self.assertEqual(state["reason"], "onebot_kicked")
        self.assertEqual(state["last_disconnect_reason"], "onebot_kicked")
        self.assertNotIn("last_outage_seconds", state)
        self.assertNotIn("last_recovered", state)

    def test_C237_unknown_upstream_detail_not_persisted_or_logged(self):
        h = self.health
        h.counts["PRIVATE_USER_MESSAGE"] += 1
        h.set("online")
        with self.assertLogs(runtime.LOG, level="INFO") as log:
            h.set("reconnecting", "unknown_PRIVATE_ERROR")
        for output in (self.path.read_text(encoding="utf8"), str(log.output), str(self.read())):
            self.assertNotIn("PRIVATE", output)

    def test_C238_downtime_uses_monotonic_clock_after_wall_clock_correction(self):
        self.health.set("online")
        self.health.set("reconnecting", "gateway_closed_4009")
        self.advance(10)
        self.clock.time.return_value -= 180
        self.health.set("online")
        self.assertEqual(self.read().get("last_outage_seconds"), 9)
        self.assertEqual(self.read()["last_disconnect_reason"], "gateway_closed_4009")
