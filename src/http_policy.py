"""Small shared safety limits for independent HTTP clients."""

import math
import re
import time
from email.utils import parsedate_to_datetime


class ResponseTooLarge(ValueError):
    """The service returned more data than required for this kind of request."""


async def read_bytes(response, limit):
    """Check the decoded size before appending each chunk. Do not trust Content-Length."""
    body = bytearray()
    async for chunk in response.aiter_bytes():
        if len(body) + len(chunk) > limit:
            raise ResponseTooLarge()
        body.extend(chunk)
    return body


def retry_delay(response, default=60, minimum=30):
    """Accept both forms of Retry-After. Cap malformed or excessive waits at a day."""
    try:
        value = response.headers.get("Retry-After", "").strip()
        if re.fullmatch("[0-9]{1,12}", value):
            delay = int(value)
        else:
            stamp = parsedate_to_datetime(value)
            if stamp.tzinfo is None:
                raise ValueError()
            delay = math.ceil(stamp.timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError, LookupError):
        delay = default
    return min(86400, max(minimum, delay))
