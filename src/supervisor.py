"""Optional foreground supervisor for the official transport. No scheduled jobs or login actions."""

import logging
import subprocess
import time
from collections import deque

from src.runtime import health_status

LOG = logging.getLogger(__name__)
POLL_SECONDS = 5
STALL_SECONDS = 120
CRASH_WINDOW = 30 * 60
RETRY_DELAYS = (15, 60)
# Normal exits, command-line/configuration errors and console interrupts on Unix/Windows.
_TERMINAL = {0, 2, 78, 130, -2, -15, 143, 3221225786, -1073741510}


def _stop(child):
    """Use just the process handle that we created, never the PID read from disk."""
    if child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=10)


def _monitor(child, status, clock):
    last_progress = clock()
    last_stamp = None
    while True:
        try:
            return child.wait(timeout=POLL_SECONDS)
        except subprocess.TimeoutExpired:
            snapshot = health_status(status)
            if snapshot.get("pid") == child.pid and snapshot["updated"] != last_stamp:
                last_stamp = snapshot["updated"]
                last_progress = clock()
            if clock() - last_progress >= STALL_SECONDS:
                LOG.warning("worker_health_stalled")
                _stop(child)
                return 1


def supervise(command, status, *, spawn=subprocess.Popen, clock=time.monotonic, pause=time.sleep):
    """Run a single child at a time. Authentication and manual stops are final."""
    crashes = deque()
    while True:
        child = spawn(command, stdin=subprocess.DEVNULL)
        try:
            code = _monitor(child, status, clock)
        finally:
            _stop(child)
        if code in _TERMINAL:
            return code
        now = clock()
        while crashes and now - crashes[0] >= CRASH_WINDOW:
            crashes.popleft()
        if len(crashes) >= len(RETRY_DELAYS):
            LOG.error("worker_crash_limit")
            return 1
        delay = RETRY_DELAYS[len(crashes)]
        crashes.append(now)
        LOG.warning("worker_exited code=%d restart_in_seconds=%d", code, delay)
        pause(delay)
