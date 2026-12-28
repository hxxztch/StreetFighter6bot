"""Atomic storage and first-party updates for the dedicated Buckler session."""

import logging
import os
import re
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

_LOG = logging.getLogger(__name__)


def identity(path):
    try:
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size
    except OSError:
        return None


def cookie_header(cookies):
    values = []
    for item in cookies:
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain", "")).lower().lstrip(".")
        name, value = item.get("name", ""), item.get("value", "")
        if (
            domain not in ("streetfighter.com", "www.streetfighter.com")
            or not isinstance(name, str)
            or not isinstance(value, str)
            or not re.fullmatch(r"[!#$%&'*+\-.^_\x60|~a-zA-Z0-9]+", name)
            or not re.fullmatch(r"[\x20-\x7e]+", value)
            or ";" in value
        ):
            continue
        values.append(f"{name}={value}")
    header = "; ".join(values)
    return header if len(header) <= 65536 else ""


def write_header(target, header, expected):
    """Replace atomically only if another login did not win while we were checking."""
    if not header or len(header) > 65536:
        return False
    target = Path(target)
    target.parent.mkdir(exist_ok=True, parents=True)
    temporary = None
    try:
        with NamedTemporaryFile(
            "w", encoding="utf8", dir=target.parent, prefix=".sf6-cookie-", suffix=".tmp", delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(header)
        if identity(target) != expected:
            return False
        os.replace(temporary, target)
        return True
    finally:
        if temporary:
            temporary.unlink(missing_ok=True)


def _updated_header(current, issued):
    # Never widen the scope of a path-limited cookie or add unrelated tracking keys.
    updates = {}
    for item in issued:
        if item.is_expired() or item.path not in ("/", "/6", "/6/", "/6/buckler", "/6/buckler/"):
            continue
        clean = cookie_header([{"domain": item.domain, "name": item.name, "value": item.value}])
        if clean:
            updates[item.name] = clean
    if not updates:
        return None
    parts = [part.strip() for part in current.split(";")]
    keys = [part.partition("=")[0] for part in parts]
    if len(set(keys)) != len(keys) or not set(keys).intersection(updates):
        return None
    candidate = "; ".join(updates.get(key, part) for key, part in zip(keys, parts))
    if candidate != current and len(candidate) <= 65536:
        return candidate
    return None


class CookieRotation:
    """Hold the website's update in memory until a later normal query confirms it."""

    def __init__(self, path):
        self.path = path
        self.version = None
        self.pending = self.confirmed = None
        self.readers = 0

    def discard(self):
        self.pending = self.confirmed = None

    def current(self, version, header):
        if self.version != version:
            self.version = version
            self.discard()
        return self.pending or self.confirmed or header

    def accept(self, version, used, issued):
        if version != self.version:
            return
        if self.pending is not None:
            if self.pending != used:
                return  # An older concurrent request cannot supersede a fresher update.
            self.confirmed = used
        self.pending = _updated_header(used, issued)

    @contextmanager
    def reading(self):
        self.readers += 1
        try:
            yield
        finally:
            self.readers -= 1
            # Wait for all in-flight reads of this file version, including match history.
            if not self.readers and self.confirmed:
                try:
                    if write_header(self.path, self.confirmed, self.version):
                        self.version = identity(self.path)
                except OSError:
                    _LOG.warning("buckler_session_write_failed")
                self.confirmed = None
