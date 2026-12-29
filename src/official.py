"""QQ Open Platform v2. One application session, passive replies only.

Protocol reference: tencent-connect/qqbot-nodejs, src/protocol/{api,gateway}.
HTTP and WebSocket have independent lifetimes. A replayed event keeps its message ID.
"""

import asyncio
import json
import math
import random
import re
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx

from src.http_policy import read_bytes, retry_delay
from src.messaging import (
    DeliveryError,
    Disconnected,
    Message,
    StopService,
    UploadDenied,
    encoded_image,
    identifier,
)

BASE = "https://api.bot.qq.com"
GROUP_AND_C2C = 1 << 25
MENTION = re.compile(r"<@!?([A-Za-z0-9_-]{1,128})>")


def _expiry(value, direct, *, replayed=False):
    # The official passive-reply window starts at the original event, including replays.
    now = time.time()
    try:
        if isinstance(value, bool):
            raise ValueError()
        if isinstance(value, str) and not value.isdigit():
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone(timedelta(hours=8)))
            sent = parsed.timestamp()
        else:
            sent = float(value)
            if sent > 10**11:
                sent /= 1000
        if not math.isfinite(sent):
            raise ValueError()
    except (TypeError, ValueError, OverflowError, OSError):
        if replayed:
            return None
        sent = now
    return min(now, sent) + (3600 if direct else 300)


def parse_event(kind, data, *, full=False, self_id="", replayed=False):
    direct = kind == "C2C_MESSAGE_CREATE"
    at = kind == "GROUP_AT_MESSAGE_CREATE"
    if not (direct or at or (full and kind == "GROUP_MESSAGE_CREATE")):
        return None
    if not isinstance(data, dict):
        return None
    author = data.get("author")
    if not isinstance(author, dict) or author.get("bot"):
        return None
    sender = author.get("user_openid" if direct else "member_openid")
    dest = sender if direct else data.get("group_openid")
    msg_id = data.get("id")
    content = data.get("content", "")
    if (
        not identifier(sender)
        or sender == self_id
        or not identifier(dest)
        or not isinstance(msg_id, str)
        or not msg_id
        or len(msg_id) > 512
        or not isinstance(content, str)
        or len(content) > 4096
    ):
        return None
    own = {self_id}
    targets, aliases = set(), {}
    ambiguous = False
    mentions = data.get("mentions")
    for item in mentions if isinstance(mentions, list) else []:
        if not isinstance(item, dict):
            continue
        candidates = [
            item.get(k) for k in ("member_openid", "id", "user_openid") if identifier(item.get(k))
        ]
        if item.get("is_you"):
            at = True
            own.update(candidates)
        elif item.get("scope") == "all" or not candidates:
            ambiguous = True
        elif item.get("bot"):
            if self_id and self_id not in candidates:
                ambiguous = True
            else:
                own.update(candidates)
        else:
            primary = candidates[0]
            aliases.update((value, primary) for value in candidates)
            targets.add(primary)
    # QQ can strip its own prefix in @ events. Never look up this prefix as a player.
    text = content.strip()
    leading = MENTION.match(text)
    if at and leading and text[leading.end() :].lstrip().startswith("/") and leading[1] not in aliases:
        own.add(leading[1])
    inline = set(MENTION.findall(text))
    at = at or bool(inline & own)
    targets.update(aliases.get(value, value) for value in inline if value not in own)
    targets.difference_update(own)
    ambiguous = ambiguous or "all" in targets
    targets.discard("all")
    text = MENTION.sub(" ", text).strip()
    if ambiguous or len(targets) > 1:
        text += " @多人"
    nick = author.get("member_nickname") or author.get("username") or author.get("nickname") or ""
    expires = _expiry(data.get("timestamp"), direct, replayed=replayed)
    if expires is None:
        return None
    return Message(
        dest,
        sender,
        msg_id,
        text,
        next(iter(targets)) if len(targets) == 1 else None,
        at or direct,
        str(nick)[:80],
        direct,
        expires,
    )


def _code(data):
    try:
        return int(data.get("code", 0))
    except (ValueError, TypeError, OverflowError):
        return -1


async def _request(client, method, url, timeout, **kwargs):
    # Per-operation HTTP timeouts alone do not bound slow-drip responses.
    async def receive():
        async with client.stream(
            method, url, timeout=timeout, follow_redirects=False, **kwargs
        ) as response:
            if response.status_code in (401, 403, 408, 429) or response.status_code >= 500:
                return response, {}
            try:
                data = json.loads(await read_bytes(response, 512 * 1024))
            except (ValueError, RecursionError):
                data = {}
            return response, data if isinstance(data, dict) else {}

    return await asyncio.wait_for(receive(), timeout + 2)


class OfficialAPI:
    """An access token belongs to this app only. Do not share cookies with other clients."""

    def __init__(self, app_id, secret, client, *, counters=None):
        self._app_id = app_id
        self._secret = secret
        self.client = client
        self.counters = counters
        self._token = ""
        self._until = 0.0
        self._expires = 0.0
        self._lock = asyncio.Lock()
        self._cool_until = 0.0
        self._send_until = 0.0
        self._hold = OrderedDict()
        self._blocked = None

    def expired(self, token):
        return token != self._token or time.monotonic() >= self._expires

    async def token(self):
        async with self._lock:
            if self._blocked:
                raise StopService(self._blocked)
            now = time.monotonic()
            if now < self._until:
                return self._token
            if now < self._cool_until:
                raise Disconnected("token_cooldown", self._cool_until - now)
            # A failed token request must not cause one new request per queued worker.
            self._cool_until = now + 15
            try:
                response, data = await _request(
                    self.client,
                    "POST",
                    BASE + "/app/getAppAccessToken",
                    10,
                    json={"appId": self._app_id, "clientSecret": self._secret},
                )
            except (httpx.HTTPError, asyncio.TimeoutError):
                raise Disconnected("token_network", 15) from None
            if response.status_code == 429:
                delay = retry_delay(response)
                self._cool_until = time.monotonic() + delay
                raise Disconnected("token_limited", delay)
            if response.status_code == 408 or response.status_code >= 500:
                delay = retry_delay(response, default=15, minimum=15)
                self._cool_until = time.monotonic() + delay
                raise Disconnected("token_unavailable", delay)
            token = data.get("access_token")
            if response.is_success and not data:
                raise Disconnected("token_format", 30)
            if (
                not response.is_success
                or _code(data)
                or not isinstance(token, str)
                or not re.fullmatch(r"[!-~]{1,4096}", token)
            ):
                self._blocked = "official_credentials_rejected"
                raise StopService(self._blocked)
            try:
                ttl = int(data["expires_in"])
                if not 0 < ttl <= 10**9:
                    raise ValueError()
            except (KeyError, ValueError, TypeError, OverflowError):
                raise Disconnected("token_expiry_invalid", 15) from None
            self._expires = now + ttl
            self._token, self._until = token, now + ttl - min(120, ttl / 5)
            self._cool_until = 0.0
            return token

    async def gateway(self):
        token = await self.token()
        try:
            response, data = await _request(
                self.client, "GET", BASE + "/gateway", 10, headers={"Authorization": "QQBot " + token}
            )
        except (httpx.HTTPError, asyncio.TimeoutError):
            raise Disconnected("gateway_network") from None
        if response.status_code == 429:
            raise Disconnected("gateway_limited", retry_delay(response))
        if response.status_code == 408 or response.status_code >= 500:
            raise Disconnected("gateway_unavailable", retry_delay(response, default=5, minimum=5))
        if not response.is_success:
            raise StopService("gateway_access_rejected")
        if not data:
            raise Disconnected("gateway_format", 30)
        url = data.get("url")
        if not isinstance(url, str) or not url:
            raise StopService("gateway_not_available")
        try:
            parsed = urlsplit(url)
            if (
                parsed.scheme != "wss"
                or not (parsed.hostname or "").endswith(".qq.com")
                or parsed.username is not None
                or parsed.password is not None
                or parsed.fragment
                or parsed.port not in (None, 443)
                or not re.fullmatch(r"[!-~]{1,4096}", url)
            ):
                raise ValueError()
        except ValueError:
            raise StopService("gateway_invalid_origin") from None
        return url

    def reply_delay(self, msg, *, media=False):
        """Seconds before a new message can be submitted. Never resubmit a failed one."""
        now = time.monotonic()
        until = max(self._send_until, self._hold.get((msg.direct, msg.group, "messages"), 0))
        if now >= self._until and now < self._cool_until and not self._lock.locked():
            until = max(until, self._cool_until)
        if media:
            until = max(until, self._hold.get((msg.direct, msg.group, "files"), 0))
        return max(0, until - now)

    def can_reply(self, msg, *, media=False):
        """Preflight before spending resources or changing state during a known pause."""
        return not self.reply_delay(msg, media=media)

    def _check_send(self, msg, *, media):
        if not self.can_reply(msg, media=media):
            if media and self.can_reply(msg):
                raise UploadDenied("send_cooldown")
            raise DeliveryError("send_cooldown")

    async def _post(self, msg, method, payload):
        if not identifier(msg.group) or not msg.message_id or (msg.direct and msg.group != msg.sender):
            raise DeliveryError("invalid_destination")
        if msg.expired():
            raise DeliveryError("passive_expired")
        self._check_send(msg, media=method == "files")
        target = "users" if msg.direct else "groups"
        url = BASE + f"/v2/{target}/{msg.group}/{method}"
        try:
            token = await self.token()
            if msg.expired():
                raise DeliveryError("passive_expired")
            self._check_send(msg, media=method == "files")
            response, data = await _request(
                self.client, "POST", url, 25, json=payload, headers={"Authorization": "QQBot " + token}
            )
        except (httpx.HTTPError, asyncio.TimeoutError):
            self._send_until = max(self._send_until, time.monotonic() + 15)
            raise DeliveryError("send_unconfirmed") from None
        except Disconnected:
            raise DeliveryError("send_unconfirmed") from None
        code = _code(data)
        if response.status_code == 429 or code == 22009:
            self._send_until = max(self._send_until, time.monotonic() + retry_delay(response))
            raise DeliveryError("send_limited")
        if response.status_code == 401:
            # Reject this operation. A future event may obtain a fresh token once.
            if token == self._token:
                self._until = 0
            self._send_until = max(self._send_until, time.monotonic() + retry_delay(response, minimum=60))
        if response.status_code in (403, 404):
            # A group without upload permission should not disable text or another group.
            key = msg.direct, msg.group, method
            self._hold[key] = max(
                self._hold.get(key, 0), time.monotonic() + retry_delay(response, minimum=60)
            )
            self._hold.move_to_end(key)
            if len(self._hold) > 512:
                self._hold.popitem(last=False)
            if method == "files":
                raise UploadDenied("image_upload_denied")
        if response.status_code == 408 or response.status_code >= 500:
            delay = retry_delay(response, default=15, minimum=15)
            self._send_until = max(self._send_until, time.monotonic() + delay)
        if not response.is_success or code or not data:
            raise DeliveryError(f"send_rejected_{response.status_code}_{code}")
        return data

    async def _reply(self, msg, payload):
        if type(msg.reply_seq) is not int or not 1 <= msg.reply_seq <= 5:
            raise DeliveryError("invalid_reply_sequence")
        data = await self._post(msg, "messages", dict(payload, msg_id=msg.message_id, msg_seq=msg.reply_seq))
        receipt = data.get("id")
        if not isinstance(receipt, str) or not receipt.strip():
            raise DeliveryError("send_unconfirmed")

    async def send_text(self, msg, text):
        await self._reply(msg, {"content": text, "msg_type": 0})

    async def send_image(self, msg, path):
        self._check_send(msg, media=True)
        result = await self._post(
            msg, "files", {"file_type": 1, "srv_send_msg": False, "file_data": await encoded_image(path)}
        )
        info = result.get("file_info")
        if not isinstance(info, str) or not info.strip():
            raise DeliveryError("image_upload_unconfirmed")
        if self.counters is not None:
            self.counters["image_uploaded"] += 1
        await self._reply(msg, {"content": " ", "msg_type": 7, "media": {"file_info": info}})


class Gateway:
    """One receive loop owns the session, sequence and heartbeat. Emit never waits on business I/O."""

    def __init__(self, *, full=False, self_id=""):
        self.full = full
        self.self_id = self_id
        self.reset()

    def reset(self):
        self.session = ""
        self.resumed = False
        self.seq = None

    @staticmethod
    async def _send(ws, op, data):
        await asyncio.wait_for(ws.send(json.dumps({"op": op, "d": data})), 8)

    @staticmethod
    async def _recv(ws, timeout):
        raw = await asyncio.wait_for(ws.recv(), timeout)
        try:
            packet = json.loads(raw)
            if not isinstance(packet, dict):
                raise ValueError()
            return packet
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise Disconnected("gateway_format") from None

    async def listen(self, ws, token, emit, *, probe=False, ready=None, heartbeat=None):
        hello = await self._recv(ws, 15)
        body = hello.get("d")
        interval = body.get("heartbeat_interval") if isinstance(body, dict) else None
        if (
            hello.get("op") != 10
            or not isinstance(interval, (int, float))
            or not 1000 <= interval <= 300000
        ):
            raise Disconnected("gateway_hello")
        interval /= 1000
        auth = "QQBot " + token
        resuming = bool(self.session and self.seq is not None)
        if resuming:
            await self._send(ws, 6, {"token": auth, "session_id": self.session, "seq": self.seq})
        else:
            await self._send(ws, 2, {"token": auth, "intents": GROUP_AND_C2C, "shard": [0, 1]})
        next_beat = time.monotonic() + interval * random.uniform(0.5, 1)
        deadline = time.monotonic() + 18
        waiting = online = False
        staged, staged_seq = [], None
        while True:
            now = time.monotonic()
            if not online and now >= deadline:
                raise Disconnected("gateway_ready_timeout")
            if now >= next_beat:
                if waiting:
                    raise Disconnected("heartbeat_timeout")
                await self._send(ws, 1, self.seq)
                waiting = True
                next_beat = time.monotonic() + interval
            until = next_beat if online else min(next_beat, deadline)
            try:
                packet = await self._recv(ws, max(0.001, until - time.monotonic()))
            except asyncio.TimeoutError:
                continue
            op = packet.get("op")
            if op == 11:
                if waiting and heartbeat:
                    heartbeat()
                waiting = False
            elif op == 7:
                raise Disconnected("gateway_reconnect")
            elif op == 9:
                self.reset()
                if not (resuming or online):
                    raise StopService("gateway_identify_rejected")
                raise Disconnected("session_expired", 5)
            elif op == 0:
                kind, data = packet.get("t"), packet.get("d")
                seq = packet.get("s") if type(packet.get("s")) is int else None
                if kind in ("READY", "RESUMED"):
                    if kind == "READY":
                        if (
                            not isinstance(data, dict)
                            or not isinstance(data.get("session_id"), str)
                            or not data["session_id"]
                        ):
                            raise Disconnected("gateway_bad_ready")
                        self.session = data["session_id"]
                        self.seq = seq
                        user = data.get("user")
                        if not self.self_id and isinstance(user, dict) and identifier(user.get("id")):
                            self.self_id = user["id"]
                    elif not resuming:
                        raise Disconnected("gateway_unexpected_resume")
                    else:
                        self.seq = max(s for s in (self.seq, staged_seq, seq) if s is not None)
                    online = True
                    self.resumed = kind == "RESUMED"
                    if ready:
                        ready()
                    if probe:
                        return
                    if kind == "RESUMED" and emit is not None:
                        for message in staged:
                            emit(message)
                    staged.clear()
                    continue
                if not (online or resuming):
                    continue
                msg = None
                if emit is not None and not probe:
                    msg = parse_event(kind, data, full=self.full, self_id=self.self_id, replayed=not online)
                if online:
                    if msg:
                        emit(msg)
                    if seq is not None and (self.seq is None or seq > self.seq):
                        self.seq = seq
                else:
                    # Some servers replay before RESUMED. Do not commit these sequence
                    # numbers or execute commands until restoration is confirmed.
                    if msg:
                        if len(staged) >= 64:
                            self.reset()
                            raise Disconnected("resume_batch_limit", 10)
                        staged.append(msg)
                    if seq is not None and (staged_seq is None or seq > staged_seq):
                        staged_seq = seq
