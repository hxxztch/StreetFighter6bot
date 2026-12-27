"""Optional NapCat / OneBot v11 forward WebSocket adapter. No login or restart controls."""

import asyncio
import json
import re
import time
import uuid
from html import unescape

from src.messaging import DeliveryError, Disconnected, Message, StopService, encoded_image

_CQ = re.compile(r"\[CQ:([a-zA-Z_]+)(?:,([^\]]*))?\]")
_NUMBER = re.compile(r"[1-9][0-9]{0,19}")


def _uid(value):
    key = str(value)
    return key if _NUMBER.fullmatch(key) else ""


def _parts(event):
    """Trust structured segments first. Never interpret CQ-like text inside a text segment."""
    segments = event.get("message")
    if isinstance(segments, list):
        for part in segments:
            if not isinstance(part, dict) or not isinstance(part.get("data"), dict):
                continue
            kind = part.get("type")
            if kind == "at":
                yield "at", str(part["data"].get("qq", ""))
            elif kind == "text":
                yield "text", str(part["data"].get("text", ""))
        return
    raw = event.get("raw_message") or segments or ""
    if not isinstance(raw, str):
        return
    start = 0
    for code in _CQ.finditer(raw):
        yield "text", unescape(raw[start : code.start()])
        if code[1] == "at":
            fields = dict(item.split("=", 1) for item in (code[2] or "").split(",") if "=" in item)
            yield "at", fields.get("qq", "")
        start = code.end()
    yield "text", unescape(raw[start:])


def _nickname(record):
    sender = record.get("sender")
    if not isinstance(sender, dict):
        sender = {}
    return str(
        sender.get("card") or sender.get("nickname") or record.get("card") or record.get("nickname") or ""
    )[:80]


def parse_message(event):
    if event.get("post_type") != "message" or event.get("message_type") != "group":
        return None
    group = _uid(event.get("group_id"))
    sender = _uid(event.get("user_id"))
    bot = _uid(event.get("self_id"))
    key = event.get("message_id")
    if (
        not group
        or not sender
        or not bot
        or sender == bot
        or not isinstance(key, (str, int))
        or not str(key)
        or len(str(key)) > 128
    ):
        return None
    text, targets, at = [], set(), False
    for kind, value in _parts(event):
        if kind == "text":
            text.append(value)
        elif value == bot:
            at = True
        elif _uid(value):
            targets.add(value)
        else:
            text.append(" @未知成员")
    if len(targets) > 1:
        text.append(" @多人")
    body = "".join(text).strip()
    if len(body) > 4096:
        return None
    return Message(
        group,
        sender,
        str(key),
        body,
        next(iter(targets)) if len(targets) == 1 else None,
        at,
        _nickname(event),
    )


class NapCat:
    """All receipts, state and tasks are owned by exactly one WebSocket."""

    def __init__(self, ws, *, expected_self="", status=None):
        self.ws = ws
        self.pending = {}
        self._control = set()
        self._generation = 0
        self._expected_self = expected_self
        self.self_id = expected_self
        self._status = status
        self.online = False
        self.checked = False
        self.last_beat = 0.0
        self._closed = False

    def _fail_pending(self, *, preserve_checks=False):
        for echo, future in list(self.pending.items()):
            if preserve_checks and echo in self._control:
                continue
            if not future.done():
                future.set_exception(DeliveryError("onebot_disconnected"))
            self.pending.pop(echo, None)

    def _account(self, status):
        if not isinstance(status, dict) or not isinstance(status.get("online"), bool):
            return
        self._generation += 1
        self.last_beat = time.monotonic()
        self.online = status["online"] and status.get("good") is not False
        if not self.online:
            self._fail_pending(preserve_checks=True)
        if self._status:
            self._status("online" if self.online else "account_offline")

    async def call(self, action, params, timeout=15):
        if self._closed or (not self.online and action not in ("get_status", "get_login_info")):
            raise DeliveryError("onebot_offline")
        echo = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[echo] = future
        if action in ("get_login_info", "get_status"):
            self._control.add(echo)
        try:
            request = json.dumps({"action": action, "params": params, "echo": echo}, ensure_ascii=False)
            await asyncio.wait_for(self.ws.send(request), timeout=min(8, timeout))
            response = await asyncio.wait_for(future, timeout)
            if response.get("status") != "ok" or response.get("retcode") != 0:
                raise DeliveryError("onebot_rejected")
            return response.get("data")
        except DeliveryError:
            raise
        except Exception:
            # An expired receipt may refer to a message already delivered to QQ.
            raise DeliveryError("onebot_unconfirmed") from None
        finally:
            self.pending.pop(echo, None)
            self._control.discard(echo)
            if not future.done():
                future.cancel()
            elif not future.cancelled():
                future.exception()

    async def _reader(self, emit):
        while True:
            raw = await self.ws.recv()
            try:
                payload = json.loads(raw)
            except (ValueError, TypeError, UnicodeError, RecursionError):
                continue
            for event in payload if isinstance(payload, list) else (payload,):
                if not isinstance(event, dict):
                    continue
                echo = event.get("echo")
                if isinstance(echo, str):
                    fut = self.pending.get(echo)
                    if fut is not None and not fut.done():
                        fut.set_result(event)
                    continue
                bot = _uid(event.get("self_id"))
                if bot:
                    if self.self_id and self.self_id != bot:
                        raise StopService("onebot_account_mismatch")
                    self.self_id = bot
                if event.get("notice_type") == "bot_offline":
                    self.online = False
                    raise StopService("onebot_kicked")
                if event.get("meta_event_type") == "heartbeat":
                    self._account(event.get("status"))
                elif self.checked and self.online and emit is not None:
                    msg = parse_message(event)
                    if msg:
                        emit(msg)

    async def _watch(self, ready, probe):
        try:
            if self._expected_self:
                result = await self.call("get_login_info", {})
                if not isinstance(result, dict) or _uid(result.get("user_id")) != self.self_id:
                    raise StopService("onebot_account_mismatch")
            while True:
                if not self.last_beat or time.monotonic() - self.last_beat >= 90:
                    sequence = self._generation
                    status = await self.call("get_status", {}, timeout=12)
                    if not isinstance(status, dict) or not isinstance(status.get("online"), bool):
                        raise Disconnected("onebot_status_unknown")
                    # A heartbeat may have updated the account while get_status was in flight.
                    if self._generation == sequence:
                        self._account(status)
                if not self.checked:
                    self.checked = True
                    if self.online and ready:
                        ready()
                    if probe:
                        if not self.online:
                            raise StopService("onebot_account_offline")
                        return
                await asyncio.sleep(30)
        except DeliveryError:
            raise Disconnected("onebot_status_no_ack") from None

    async def listen(self, emit, *, ready=None, probe=False):
        reader = asyncio.create_task(self._reader(emit))
        watch = asyncio.create_task(self._watch(ready, probe))
        try:
            done, _ = await asyncio.wait([reader, watch], return_when=asyncio.FIRST_COMPLETED)
            await (reader if reader in done else watch)
        finally:
            self._closed = True
            self.online = False
            self._fail_pending()
            reader.cancel()
            watch.cancel()
            await asyncio.gather(reader, watch, return_exceptions=True)

    async def _reply(self, msg, segment, timeout):
        if msg.direct or not _uid(msg.sender) or not _uid(msg.group):
            raise DeliveryError("invalid_destination")
        parts = [{"type": "at", "data": {"qq": msg.sender}}, segment]
        res = await self.call("send_group_msg", {"group_id": int(msg.group), "message": parts}, timeout)
        if not isinstance(res, dict) or res.get("message_id") is None:
            raise DeliveryError("onebot_unconfirmed")

    async def send_text(self, msg, text):
        await self._reply(msg, {"type": "text", "data": {"text": " " + text}}, 15)

    async def send_image(self, msg, path):
        # Inline data also works when NapCat has a separate filesystem.
        value = "base64://" + await encoded_image(path)
        await self._reply(msg, {"type": "image", "data": {"file": value}}, 60)

    async def members(self, group):
        data = await self.call("get_group_member_list", {"group_id": int(group)})
        if not isinstance(data, list):
            raise DeliveryError("members_unavailable")
        return {
            _uid(row["user_id"]): _nickname(row)
            for row in data
            if isinstance(row, dict) and _uid(row.get("user_id"))
        }

    async def history(self, msg):
        res = await self.call("get_group_msg_history", {"group_id": int(msg.group), "count": 30})
        items = res.get("messages") if isinstance(res, dict) else []
        lines = []
        for row in items[-30:] if isinstance(items, list) else []:
            if (
                not isinstance(row, dict)
                or str(row.get("group_id", msg.group)) != msg.group
                or _uid(row.get("user_id")) in ("", self.self_id, _uid(row.get("self_id")))
                or str(row.get("message_id")) == msg.message_id
            ):
                continue
            body = "".join(text for kind, text in _parts(row) if kind == "text").strip()
            if body and not body.startswith("/"):
                lines.append((_nickname(row) or "群友") + ": " + body[:300])
        return "\n".join(lines)[-3000:]
