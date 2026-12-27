"""SQLite access. Serialize transactions off the event loop; never share a connection across threads."""

import asyncio
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from src.config import CACHE_TTL, DATABASE_PATH

REPLAY_LIMIT = 4096
REPLAY_SECONDS = 7200


def message_digest(key):
    return sha256(key.encode("utf8")).digest()


_WORKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sf6-db")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS bindings (
    qq_id TEXT PRIMARY KEY, sf6_id TEXT NOT NULL, created_at REAL);
CREATE TABLE IF NOT EXISTS stats_cache (
    sf6_id TEXT PRIMARY KEY, data_json TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS weekly_snapshots (
    week_id TEXT NOT NULL, group_id TEXT NOT NULL, qq_id TEXT NOT NULL,
    sf6_id TEXT, nickname TEXT, character TEXT, rank_label TEXT,
    score INTEGER, rank INTEGER, recorded_at REAL,
    PRIMARY KEY (week_id, group_id, qq_id));
CREATE INDEX IF NOT EXISTS weekly_by_group ON weekly_snapshots(group_id,week_id,rank);
CREATE TABLE IF NOT EXISTS roster (
    group_id TEXT NOT NULL, qq_id TEXT NOT NULL PRIMARY KEY, nickname TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS roster_by_group ON roster(group_id);
CREATE TABLE IF NOT EXISTS processed_messages (
    digest BLOB PRIMARY KEY, expires_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS processed_expiry ON processed_messages(expires_at);
"""


class SimpleDB:
    def __init__(self, path=None):
        self.path = Path(path or DATABASE_PATH)
        self._initialized = False

    def _transaction(self, fn):
        if not self._initialized:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(self.path), timeout=4)) as con:
            con.row_factory = sqlite3.Row
            if not self._initialized:
                con.executescript(_SCHEMA)
                self._initialized = True
            with con:
                return fn(con)

    async def _run(self, fn):
        work = _WORKER.submit(self._transaction, fn)
        result = asyncio.wrap_future(work)
        try:
            return await asyncio.shield(result)
        except asyncio.CancelledError:
            # Cancellation can't interrupt a native SQLite transaction. Drop queued
            # work and let a running transaction close before releasing service locks.
            work.cancel()
            await asyncio.gather(result, return_exceptions=True)
            raise

    async def initialize(self):
        await self._run(lambda con: con.execute("SELECT 1").fetchone())

    async def bind(self, user, sid, group=None, nickname=""):
        """Return True only for the writer that acquired this previously empty binding."""

        def write(con):
            cur = con.execute(
                """
                INSERT INTO bindings(qq_id,sf6_id,created_at) VALUES(?,?,?)
                ON CONFLICT(qq_id) DO UPDATE SET sf6_id=excluded.sf6_id, created_at=excluded.created_at
                WHERE bindings.sf6_id=''""",
                (str(user), sid, time.time()),
            )
            if cur.rowcount == 0:
                return False
            if group:
                con.execute(
                    "INSERT OR REPLACE INTO roster VALUES(?,?,?)",
                    (str(group), str(user), str(nickname)[:80]),
                )
            return True

        return await self._run(write)

    async def unbind(self, user):
        def write(con):
            con.execute("DELETE FROM roster WHERE qq_id=?", (str(user),))
            return (
                con.execute("DELETE FROM bindings WHERE qq_id=? AND sf6_id<>''", (str(user),)).rowcount > 0
            )

        return await self._run(write)

    async def binding(self, user):
        def read(con):
            row = con.execute("SELECT sf6_id FROM bindings WHERE qq_id=?", (str(user),)).fetchone()
            return row[0] or None if row else None

        return await self._run(read)

    @staticmethod
    def _members(con, group):
        rows = con.execute(
            """SELECT r.qq_id,b.sf6_id,r.nickname FROM roster AS r
               JOIN bindings AS b USING (qq_id)
               WHERE r.group_id=? AND b.sf6_id<>'' ORDER BY r.qq_id""",
            (str(group),),
        )
        return {r[0]: (r[1], r[2]) for r in rows}

    async def members(self, group):
        return await self._run(lambda con: self._members(con, group))

    async def legacy_bindings(self):
        return await self._run(
            lambda con: [
                (r[0], r[1])
                for r in con.execute(
                    "SELECT qq_id,sf6_id FROM bindings WHERE sf6_id<>'' AND qq_id NOT GLOB '*[^0-9]*' ORDER BY qq_id"
                )
            ]
        )

    async def recent_messages(self):
        """Warm bounded in-memory deduplication without restoring a single raw message."""

        def read(con):
            now, mono = time.time(), time.monotonic()
            rows = con.execute(
                "SELECT digest,expires_at FROM processed_messages WHERE expires_at>? "
                "ORDER BY expires_at DESC LIMIT ?",
                (now, REPLAY_LIMIT),
            ).fetchall()
            return [
                (digest, mono + min(REPLAY_SECONDS, until - now))
                for digest, until in reversed(rows)
                if type(digest) is bytes and len(digest) == 32 and type(until) in (int, float)
            ]

        return await self._run(read)

    async def claim(self, key):
        """Persist only an opaque digest, never raw events, group chat or user content."""
        digest = message_digest(key)

        def write(con):
            now = time.time()
            con.execute("DELETE FROM processed_messages WHERE expires_at<=?", (now,))
            return (
                con.execute(
                    "INSERT OR IGNORE INTO processed_messages VALUES(?,?)", (digest, now + REPLAY_SECONDS)
                ).rowcount
                == 1
            )

        return await self._run(write)

    async def cached(self, sid, max_age=CACHE_TTL):
        def read(con):
            row = con.execute(
                "SELECT data_json,updated_at FROM stats_cache WHERE sf6_id=?", (sid,)
            ).fetchone()
            try:
                if row and 0 <= time.time() - row["updated_at"] < max_age:
                    result = json.loads(row["data_json"])
                    if isinstance(result, dict):
                        return result
            except (ValueError, TypeError, RecursionError):
                pass
            return None

        return await self._run(read)

    async def evict(self, sid):
        def remove(con):
            con.execute("DELETE FROM stats_cache WHERE sf6_id=?", (sid,))

        await self._run(remove)

    async def cache(self, sid, data):
        def write(con):
            now = time.time()
            con.execute("DELETE FROM stats_cache WHERE updated_at<?", (now - 7 * 86400,))
            con.execute(
                "INSERT OR REPLACE INTO stats_cache(sf6_id,data_json,updated_at) VALUES(?,?,?)",
                (sid, json.dumps(data, ensure_ascii=False, allow_nan=False), now),
            )

        await self._run(write)

    async def save_weekly(self, week, group, entries, *, expected=None, check_roster=False):
        """A refresh replaces one snapshot in a single transaction or leaves the old one intact."""

        def write(con):
            if expected is not None:
                # Prevent an unbind/rebind between the last roster read and insertion.
                con.execute("BEGIN IMMEDIATE")
                if check_roster:
                    # Official membership lives in this database. Check additions too.
                    actual = {uid: pair[0] for uid, pair in self._members(con, group).items()}
                    if actual != expected:
                        return False
                else:
                    # The legacy group roster is external, so revalidate only its known users.
                    for user, sid in expected.items():
                        row = con.execute(
                            "SELECT sf6_id FROM bindings WHERE qq_id=?", (str(user),)
                        ).fetchone()
                        if row is None or row[0] != sid:
                            return False
            now = time.time()
            con.execute("DELETE FROM weekly_snapshots WHERE week_id=? AND group_id=?", (week, str(group)))
            con.executemany(
                """INSERT INTO weekly_snapshots
                (week_id,group_id,qq_id,sf6_id,nickname,character,rank_label,score,rank,recorded_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    (
                        week,
                        str(group),
                        str(e["qq_id"]),
                        e.get("sf6_id", ""),
                        e.get("nickname", ""),
                        e.get("character", ""),
                        e.get("rank_label", ""),
                        e.get("score", 0),
                        e.get("rank", 0),
                        now,
                    )
                    for e in entries
                ),
            )

            return True

        return await self._run(write)

    async def weekly(self, week, group):
        return await self._run(
            lambda con: [
                dict(r)
                for r in con.execute(
                    "SELECT * FROM weekly_snapshots WHERE week_id=? AND group_id=? ORDER BY rank",
                    (week, str(group)),
                )
            ]
        )

    async def previous(self, week, group):
        return await self._run(
            lambda con: [
                dict(r)
                for r in con.execute(
                    """SELECT * FROM weekly_snapshots WHERE group_id=? AND week_id=
               (SELECT MAX(week_id) FROM weekly_snapshots WHERE group_id=? AND week_id<?)
               ORDER BY rank""",
                    (str(group), str(group), week),
                )
            ]
        )


# Preserve the original async functions for callers outside the new service.
db = SimpleDB()


async def get_binding(qq_id):
    return await db.binding(qq_id)


async def bind_qq_to_sf6(qq_id, sf6_id):
    if not sf6_id:
        return await db.unbind(qq_id)
    return await db.bind(qq_id, sf6_id)


async def get_cached_stats(sf6_id):
    return await db.cached(sf6_id)


async def set_cached_stats(sf6_id, data):
    await db.cache(sf6_id, data)


async def all_bindings():
    return await db.legacy_bindings()


async def save_weekly(week_id, group_id, entries):
    await db.save_weekly(week_id, group_id, entries)


async def get_weekly(week_id, group_id):
    return await db.weekly(week_id, group_id)


async def get_prev_weekly(week_id, group_id):
    return await db.previous(week_id, group_id)
