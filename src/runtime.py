"""Process lifetime, health, bounded work admission and recovery policy."""

import asyncio
import json
import logging
import math
import os
import random
import re
import time
from collections import Counter, OrderedDict, deque
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from src.commands import FAST, action
from src.database import REPLAY_LIMIT, REPLAY_SECONDS, message_digest
from src.messaging import DeliveryError, Disconnected, StopService, UnboundPlayer, UploadDenied, UserError
from src.progress import TITLES, QueryBook, observe

LOG = logging.getLogger(__name__)
TIMEOUTS = {"weekly": 210, "weekrefresh": 210, "card": 180, "dashboard": 180, "ai": 210, "chat": 50}
NOTICE_DELAY = 0.6  # Avoid a second message for instant results and validation failures.
REPLY_RESERVE = 65  # Token refresh, file upload and final passive message.


@contextmanager
def instance(path):
    """An OS lock dies with the process. Never use a stale PID as a lock."""
    path = Path(path)
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise StopService("instance_already_running") from None
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


_STATES = {
    "starting",
    "online",
    "connecting",
    "reconnecting",
    "account_offline",
    "manual_action",
    "stopped",
}
_COUNTS = {
    "accepted",
    "query_ack",
    "query_ack_error",
    "delivered",
    "dropped",
    "rate_limited",
    "queue_full",
    "paused",
    "media_blocked",
    "image_ready",
    "image_uploaded",
    "image_delivered",
    "expired",
    "duplicate",
    "error",
    "unavailable",
    "timeout",
    "send_error",
    "heartbeats",
    "sessions",
    "resumes",
    "reconnects",
    "outages",
    "recoveries",
    "cancelled",
}
_REASONS = {
    "channel_error",
    "gateway_access_rejected",
    "gateway_hello",
    "gateway_bad_ready",
    "gateway_ready_timeout",
    "gateway_identify_rejected",
    "gateway_invalid_origin",
    "gateway_not_available",
    "gateway_format",
    "gateway_limited",
    "gateway_network",
    "gateway_reconnect",
    "gateway_redirect_rejected",
    "gateway_tls_invalid",
    "gateway_unavailable",
    "gateway_unexpected_resume",
    "handshake_failed",
    "heartbeat_timeout",
    "instance_already_running",
    "official_credentials_rejected",
    "onebot_account_mismatch",
    "onebot_account_offline",
    "onebot_kicked",
    "onebot_status_no_ack",
    "onebot_status_unknown",
    "resume_batch_limit",
    "session_expired",
    "session_token_expired",
    "token_cooldown",
    "token_format",
    "token_expiry_invalid",
    "token_limited",
    "token_network",
    "token_unavailable",
    "transport_ended",
    "TimeoutError",
    "ConnectionRefusedError",
    "ConnectionResetError",
    "OSError",
}


def _known_reason(reason):
    return isinstance(reason, str) and (
        reason in _REASONS or re.fullmatch(r"gateway_(closed|rejected)_[0-9]{3,4}", reason)
    )


def _public_counts(counts):
    return {k: v for k, v in counts.items() if k in _COUNTS and type(v) is int and v >= 0}


def health_status(path):
    """Read only the public status contract. Don't print arbitrary JSON from a local file."""

    def number(value):
        return type(value) in (int, float) and math.isfinite(value)

    try:
        with Path(path).open(encoding="utf8") as file:
            raw = json.loads(file.read(16384))
        if not isinstance(raw, dict) or not number(raw.get("updated")) or raw.get("state") not in _STATES:
            raise ValueError()
        result = {"state": raw["state"], "updated": raw["updated"]}
        if result["state"] not in ("stopped", "manual_action") and abs(time.time() - raw["updated"]) > 45:
            result["state"] = "stale"
        if raw.get("transport") in ("official", "napcat"):
            result["transport"] = raw["transport"]
        for key in (
            "started",
            "last_heartbeat",
            "pid",
            "last_disconnect",
            "last_recovered",
            "last_outage_seconds",
        ):
            if number(raw.get(key)):
                result[key] = raw[key]
        for key in ("reason", "last_disconnect_reason"):
            if _known_reason(raw.get(key)):
                result[key] = raw[key]
        counts = raw.get("counts")
        if isinstance(counts, dict):
            result["counts"] = _public_counts(counts)
        return result
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        return {"state": "unknown"}


class Health:
    def __init__(self, path, transport):
        self.path = Path(path) if path is not None else None
        self.transport = transport
        self.state = "starting"
        self.started = time.time()
        self.last_beat = None
        self.reason = ""
        self.counts = Counter()
        self._interrupted = None
        self._outage = {}

    def set(self, state, reason=""):
        if state not in _STATES:
            raise ValueError("unknown health state")
        if reason and not _known_reason(reason):
            reason = "channel_error"
        if (self.state, self.reason) == (state, reason):
            return
        if self.state == "online" and state in ("reconnecting", "account_offline", "manual_action"):
            self.counts["outages"] += 1
            self._interrupted = time.monotonic()
            self._outage = {
                "last_disconnect": time.time(),
                "last_disconnect_reason": reason
                or ("onebot_account_offline" if state == "account_offline" else "channel_error"),
            }
        elif state == "online" and self._interrupted is not None:
            self.counts["recoveries"] += 1
            self._outage.update(
                last_recovered=time.time(),
                last_outage_seconds=round(time.monotonic() - self._interrupted, 3),
            )
            self._interrupted = None
        LOG.info("transport=%s state=%s reason=%s", self.transport, state, reason or "-")
        self.state, self.reason = state, reason
        self.write()

    def beat(self):
        self.last_beat = time.time()
        self.counts["heartbeats"] += 1

    def write(self):
        if self.path is None:
            return
        snapshot = {
            "pid": os.getpid(),
            "transport": self.transport,
            "state": self.state,
            "reason": self.reason,
            "updated": time.time(),
            "started": self.started,
            "last_heartbeat": self.last_beat,
            "counts": _public_counts(self.counts),
            **self._outage,
        }
        tmp = self.path.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf8")
            os.replace(tmp, self.path)
        except OSError:
            LOG.warning("health_write_failed")

    async def maintain(self):
        while True:
            self.write()
            await asyncio.sleep(15)


def classify_close(code, gateway=None, *, expired=False):
    if code == 4004 and gateway and expired:
        # Only the old session token expired. A fresh credential rejection still stops.
        raise Disconnected("session_token_expired", 5)
    if code in (4004, 4914, 4915, 1008, 400, 401, 403, 404, 405, 407, 410, 426):
        raise StopService(f"gateway_rejected_{code}")
    if gateway and (code in (4006, 4007) or 4900 <= code <= 4913):
        gateway.reset()
    if code in (4008, 429):
        raise Disconnected("gateway_limited", 60)
    raise Disconnected(f"gateway_closed_{code}")


async def reconnect(connect, health, sleep=asyncio.sleep):
    """Only transient channel failures reconnect. Stable sessions reset the exponent."""
    failures = 0
    while True:
        started = time.monotonic()
        health.set("connecting")
        try:
            await connect()
            raise Disconnected("transport_ended")
        except StopService as exc:
            health.set("manual_action", str(exc))
            raise
        except (Disconnected, OSError, asyncio.TimeoutError) as exc:
            reason = str(exc) if isinstance(exc, Disconnected) else type(exc).__name__
            minimum = exc.delay if isinstance(exc, Disconnected) else 0
        if time.monotonic() - started >= 300:
            failures = 0
        base = min(240, 3 * (2 ** min(failures, 7)))
        seconds = max(minimum, base * random.uniform(1, 1.2))
        failures += 1
        health.counts["reconnects"] += 1
        health.set("reconnecting", reason)
        LOG.warning("channel_retry_after_seconds=%.1f", seconds)
        await sleep(seconds)


class Admission:
    """Bound both replay memory and the amount of work one sender or group can trigger."""

    def __init__(self, recent=()):
        self.seen = OrderedDict(recent)
        self.next_allowed = OrderedDict()
        self.groups = OrderedDict()

    @staticmethod
    def _put(cache, key, value, maximum):
        cache[key] = value
        cache.move_to_end(key)
        while len(cache) > maximum:
            cache.popitem(last=False)

    def refusal(self, msg, cmd, *, full=False, digest=None):
        """Count duplicate frames separately, even if the original met a full queue."""
        now = time.monotonic()
        key = msg.key if digest is None else digest
        if self.seen.get(key, 0) > now:
            return "duplicate"
        self._put(self.seen, key, now + REPLAY_SECONDS, REPLAY_LIMIT)
        if full:
            return "queue_full"
        room = (msg.direct, msg.group)
        kind = "light" if cmd in FAST else "heavy"
        owner = (room, msg.sender, kind)
        if self.next_allowed.get(owner, 0) > now:
            return "rate_limited"
        if cmd == "weekrefresh" and self.next_allowed.get((room, cmd), 0) > now:
            return "rate_limited"
        recent = self.groups.get(room, deque())
        while recent and recent[0] <= now - 60:
            recent.popleft()
        if len(recent) >= 20:
            return "rate_limited"
        recent.append(now)
        self._put(self.groups, room, recent, 256)
        self._put(self.next_allowed, owner, now + (0.7 if cmd in FAST else 5), 4096)
        if cmd == "weekrefresh":
            self._put(self.next_allowed, (room, cmd), now + 180, 4096)
        return None


class Dispatcher:
    """Fast commands have a reserved worker. No work is spawned by an unbounded receive loop."""

    def __init__(self, commands, link, health, admission=None, *, can_reply=None):
        self.app = commands
        self.link = link
        self.health = health
        self.limiter = admission or Admission()
        self.can_reply = can_reply
        self.fast = asyncio.Queue(10)
        self.slow = asyncio.Queue(14)
        self.intake = asyncio.Queue(14)
        self._checking = 0
        self.queries = QueryBook()
        self._workers = []
        self._next_send = 0
        self._pacer = asyncio.Lock()
        self.fatal = asyncio.get_running_loop().create_future()

    @property
    def queued(self):
        return self.fast.qsize() + self.slow.qsize() + self.intake.qsize() + self._checking

    def start(self):
        for queue in (self.fast, self.intake, self.slow, self.slow, self.slow):
            self._workers.append(asyncio.create_task(self._worker(queue)))

    def submit(self, msg):
        if msg.expired():
            self.health.counts["expired"] += 1
            return
        if not self.app.accepts(msg):
            return
        cmd, _ = action(msg)
        queue = self.fast if cmd in FAST else self.slow
        if self.app.settings.transport == "official" and cmd in TITLES:
            queue = self.intake
        key = json.dumps([self.app.settings.transport, self.app.room(msg), msg.key])
        full = queue.full() if queue is self.fast else self.queued - self.fast.qsize() >= self.slow.maxsize
        reason = self.limiter.refusal(msg, cmd, full=full, digest=message_digest(key))
        if reason:
            self.health.counts[reason] += 1
            if reason != "duplicate":
                self.health.counts["dropped"] += 1
            return
        queue.put_nowait((time.monotonic(), cmd, msg, key, None))
        self.health.counts["accepted"] += 1

    async def _notice(self, msg, job):
        # A bounded intake worker has already claimed this event in SQLite.
        try:
            await asyncio.wait_for(job.result_ready.wait(), NOTICE_DELAY)
            return
        except asyncio.TimeoutError:
            pass
        await self._pace()
        if job.result_ready.is_set() or msg.expired() or (self.can_reply and not self.can_reply(msg)):
            return
        if msg.expires_at and msg.expires_at - time.time() <= REPLY_RESERVE:
            return
        # Reserve seq 1 before I/O, including when QQ's receipt is lost.
        job.notice_attempted = True
        try:
            await self.link.send_text(msg, job.acknowledgement(msg.direct))
            self.health.counts["query_ack"] += 1
        except StopService as exc:
            if not self.fatal.done():
                self.fatal.set_result(exc)
            raise
        except Exception as exc:
            self.health.counts["query_ack_error"] += 1
            LOG.warning("query_notice_unconfirmed type=%s", type(exc).__name__)

    async def _worker(self, queue):
        while True:
            queued, cmd, msg, key, job = await queue.get()
            if queue is self.intake:
                self._checking += 1
            outcome = "cancelled"
            try:
                if (not job and time.monotonic() - queued > 60) or msg.expired():
                    self.health.counts["expired"] += 1
                    outcome = "expired"
                    continue
                if job is None and not await self.app.db.claim(key):
                    self.health.counts["duplicate"] += 1
                    continue
                media = cmd in ("weekly", "weekrefresh", "card", "dashboard", "help_image")
                if self.can_reply and not self.can_reply(msg, media=media):
                    if media and self.can_reply(msg, media=False):
                        await self._deliver(await self._final_message(msg, job), self._media_notice())
                    else:
                        self.health.counts["paused"] += 1
                    outcome = "blocked" if media else "failed"
                    continue
                if queue is self.intake:
                    pending = self.queries.begin(msg, cmd, queued)
                    pending.notice = asyncio.create_task(self._notice(msg, pending))
                    self.slow.put_nowait((queued, cmd, msg, key, pending))
                    continue
                if job:
                    job.stage = "正在核对查询条件"
                with observe(job):
                    outcome = await self._run(msg, cmd, job)
            except StopService as exc:
                if not self.fatal.done():
                    self.fatal.set_result(exc)
                return
            except DeliveryError as exc:
                outcome = "unconfirmed"
                self.health.counts["send_error"] += 1
                LOG.warning("reply_unconfirmed kind=%s", str(exc))
            except Exception as exc:
                outcome = "failed"
                self.health.counts["error"] += 1
                LOG.error("job_error type=%s", type(exc).__name__)
            finally:
                if queue is self.intake:
                    self._checking -= 1
                if job:
                    if not job.notice.done():
                        job.notice.cancel()
                    self.queries.finish(job, outcome)
                    if cmd in ("card", "dashboard"):
                        source = "mention" if msg.target else ("explicit" if action(msg)[1] else "self")
                        LOG.info("query_end command=%s source=%s outcome=%s seconds=%.1f",
                                 cmd, source, outcome, time.monotonic() - queued)
                queue.task_done()

    async def _final_message(self, msg, job):
        if not job:
            return msg
        job.result_ready.set()
        await job.notice
        if job.notice_attempted and self.can_reply and not self.can_reply(msg):
            # A missing acknowledgement can start a transport cooldown. The
            # final result has never been sent, so wait once if time permits.
            delay = self.link.reply_delay(msg) if hasattr(self.link, "reply_delay") else 0
            remaining = msg.expires_at - time.time() - REPLY_RESERVE if msg.expires_at else 90
            if 0 < delay <= min(90, remaining):
                job.stage = "结果已就绪，正在等待 QQ 恢复发送"
                await asyncio.sleep(delay)
        job.stage = "正在发送结果，等待 QQ 确认"
        return replace(msg, reply_seq=2) if job.notice_attempted else msg

    async def _run(self, msg, cmd, job=None):
        outcome = "sent"
        try:
            budget = TIMEOUTS.get(cmd, 10)
            if job:
                budget -= time.monotonic() - job.started
                if msg.expires_at:
                    budget = min(budget, msg.expires_at - time.time() - REPLY_RESERVE)
                if budget <= 0:
                    raise asyncio.TimeoutError()
            if cmd == "progress":
                reply = self.queries.describe(msg)
            else:
                reply = await asyncio.wait_for(self.app.execute(msg, self.link), budget)
        except asyncio.TimeoutError:
            outcome = "timeout"
            reply = "处理超时，请稍后重新查询。"
            self.health.counts["timeout"] += 1
        except UserError as exc:
            outcome = "timeout" if "超时" in str(exc) else "failed"
            if isinstance(exc, UnboundPlayer):
                outcome = "unbound"
            reply = str(exc)
            self.health.counts["unavailable"] += 1
        except (DeliveryError, StopService):
            raise
        except Exception as exc:
            outcome = "failed"
            LOG.error("command_error command=%s type=%s", cmd, type(exc).__name__)
            self.health.counts["error"] += 1
            reply = "这次处理失败，请稍后再试。"
        if not reply:
            return "failed"
        status = await self._deliver(await self._final_message(msg, job), reply)
        return outcome if status == "sent" else status

    def _media_notice(self):
        self.health.counts["media_blocked"] += 1
        return "当前会话暂时无法上传图片，请管理员核对机器人富媒体权限。文字指令仍可使用。"

    async def _pace(self):
        async with self._pacer:
            pause = self._next_send - time.monotonic()
            if pause > 0:
                await asyncio.sleep(pause)
            self._next_send = time.monotonic() + 0.7

    async def _deliver(self, msg, reply):
        await self._pace()
        if msg.expired():
            self.health.counts["expired"] += 1
            return "expired"
        result = "sent"
        if isinstance(reply, (Path, bytes)):
            self.health.counts["image_ready"] += 1
            try:
                await self.link.send_image(msg, reply)
                self.health.counts["image_delivered"] += 1
            except UploadDenied:
                # No final message was submitted. Reuse its reserved sequence for text.
                result = "blocked"
                await self.link.send_text(msg, self._media_notice())
        else:
            text = str(reply).replace("\x00", "").strip()
            if len(text) > 1500:
                text = text[:1490] + "…（已截短）"
            if not text:
                return "failed"
            await self.link.send_text(msg, text)
        self.health.counts["delivered"] += 1
        return result

    async def drain(self):
        await self.intake.join()
        await asyncio.gather(self.fast.join(), self.slow.join())

    async def close(self):
        notices = [j.notice for j in self.queries.active.values()]
        for notice in notices:
            notice.cancel()
        for task in self._workers:
            task.cancel()
        await asyncio.gather(*self._workers, *notices, return_exceptions=True)
        self._workers.clear()
        self.queries.active.clear()
        for queue in (self.fast, self.intake, self.slow):
            while not queue.empty():
                queue.get_nowait()
                queue.task_done()
        if not self.fatal.done():
            self.fatal.cancel()
