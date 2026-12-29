"""Transport-independent inbound messages and classified failures."""

import asyncio
import base64
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

# OpenIDs are scoped opaque identifiers, never ordinary QQ numbers.
_IDENTIFIER = re.compile(r"[0-9A-Za-z_-]{1,128}")


def identifier(value):
    return isinstance(value, str) and _IDENTIFIER.fullmatch(value) is not None


@dataclass(frozen=True)
class Message:
    group: str  # C2C uses the user OpenID as destination
    sender: str
    message_id: str
    text: str
    target: Optional[str] = None
    mentioned: bool = False
    nickname: str = ""
    direct: bool = False
    expires_at: float = field(default=0, compare=False, repr=False)
    reply_seq: int = field(default=1, compare=False, repr=False)

    def expired(self):
        return bool(self.expires_at and self.expires_at <= time.time())

    @property
    def key(self):
        return self.direct, self.group, self.sender, self.message_id


class StopService(Exception):
    """A deliberate stop. Human intervention is required. Never auto-restart."""


class Disconnected(Exception):
    """Recoverable transport interruption. Never reuse a stale socket."""

    def __init__(self, reason="network", delay=0):
        super().__init__(reason)
        self.delay = delay


class DeliveryError(Exception):
    """Delivery rejected or unknown. Never retry a side-effecting message."""


class UploadDenied(DeliveryError):
    """A media upload was refused before submitting a reply. Text may still be permitted."""


class UserError(Exception):
    """An intentionally public, pre-written response. Never copy remote exceptions here."""


class UnboundPlayer(UserError):
    """The requested member has no player binding in this conversation."""


MAX_IMAGE = 4 * 1024 * 1024


async def encoded_image(source):
    """Bound input before expansion. File reads and base64 must not block the heartbeat."""

    def load():
        if isinstance(source, bytes):
            data = source
        else:
            try:
                with Path(source).open("rb") as f:
                    data = f.read(MAX_IMAGE + 1)
            except OSError:
                raise DeliveryError("image_unreadable") from None
        if not 0 < len(data) <= MAX_IMAGE:
            raise DeliveryError("image_size_invalid")
        return base64.b64encode(data).decode("ascii")

    return await asyncio.get_running_loop().run_in_executor(None, load)
