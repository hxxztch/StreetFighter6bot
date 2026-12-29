"""Process lifetime uses only synthetic child handles and one isolated Python subprocess."""

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from src import config


class FakeProcess:
    def __init__(self, owner, events, pid):
        self.owner, self.events, self.pid = owner, iter(events), pid
        self.returncode = None
        self.terminated = self.killed = False
        self.progress = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        if not self.owner.stubborn:
            self.returncode = -15

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout):
        if self.returncode is not None:
            return self.returncode
        event = next(self.events, None)
        self.owner.elapsed += timeout
        if event == "stop":
            raise KeyboardInterrupt()
        if event == "pulse":
            self.owner.report(self.pid)
        if event == "other":
            self.owner.report(self.pid + 1)
        if isinstance(event, int):
            self.returncode = event
            return event
        raise subprocess.TimeoutExpired("worker", timeout)


class Supervision(unittest.TestCase):
    def setUp(self):
        self.assertTrue((config.ROOT_DIR / "src/supervisor.py").exists(), "Missing supervisor policy")
        from src import supervisor

        self.mod = supervisor
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.status = Path(temp.name) / "health.json"
        self.elapsed = 0
        self.delays = []
        self.children = []
        self.stubborn = False
        self.command = ["no-real-bot"]
        silence = patch.object(self.mod.LOG, "warning")
        silence.start()
        self.addCleanup(silence.stop)

    def report(self, pid):
        self.status.write_text(
            json.dumps(dict(state="online", pid=pid, updated=time.time() + self.elapsed)), encoding="utf8"
        )

    def supervise(self, *runs):
        runs = iter(runs)

        def create(command, **kwargs):
            self.assertEqual(command, self.command)
            child = FakeProcess(self, next(runs), 101 + len(self.children))
            self.children.append(child)
            return child

        def sleep(value):
            self.delays.append(value)
            self.elapsed += value

        return self.mod.supervise(
            self.command, self.status, spawn=create, clock=lambda: self.elapsed, pause=sleep
        )

    def test_C131_stop_on_auth_refusal_or_normal_termination(self):
        for code in (0, 78, 2, 130, -2, 3221225786):
            result = self.supervise([code])
            self.assertIn(result, (0, 78, 2, 130, -2, 3221225786))
        self.assertEqual(self.delays, [])

    def test_C132_crash_loop_has_a_hard_ceiling(self):
        self.assertEqual(self.supervise([1], [1], [1]), 1)
        self.assertEqual(self.delays, [15, 60])
        self.assertEqual(len(self.children), 3)

    def test_C133_steady_health_resets_the_crash_budget(self):
        result = self.supervise([1], ["pulse"] * 375 + [1], [0])
        self.assertEqual(result, 0)
        self.assertEqual(self.delays, [15, 15])
        self.assertFalse(any(c.terminated for c in self.children))

    def test_C134_unresponsive_child_reclaimed_before_replacement(self):
        self.stubborn = True
        result = self.supervise(["pulse"] + [None] * 40, [0])
        self.assertEqual(result, 0)
        self.assertTrue(self.children[0].terminated and self.children[0].killed)
        self.assertFalse(self.children[1].terminated)
        self.assertEqual(self.delays, [15])

    def test_C135_unrelated_health_cannot_mask_stalled_child(self):
        result = self.supervise(["other"] * 40, [78])
        self.assertEqual(result, 78)
        self.assertTrue(self.children[0].terminated)
        self.assertEqual(len(self.children), 2)

    def test_C136_manual_interrupt_stops_owned_child_no_relaunch(self):
        with self.assertRaises(KeyboardInterrupt):
            self.supervise(["pulse", "stop"])
        self.assertTrue(self.children[0].terminated)
        self.assertEqual(len(self.children), 1)
        self.assertEqual(self.delays, [])

    def test_C137_spawn_one_real_offline_child_for_each_attempt(self):
        marker = self.status.with_suffix(".txt")
        code = (
            "from pathlib import Path; import sys; p=Path(sys.argv[1]); "
            "first=not p.exists(); p.write_text('1' if first else '2'); sys.exit(int(first))"
        )
        status = self.mod.supervise(
            [sys.executable, "-B", "-I", "-c", code, str(marker)], self.status, pause=self.delays.append
        )
        self.assertEqual(status, 0)
        self.assertEqual(marker.read_text(), "2")
        self.assertEqual(self.delays, [15])
