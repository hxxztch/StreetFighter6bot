import asyncio
import sqlite3
import time
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from src import database


class Database(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertTrue(hasattr(database.SimpleDB, "bind"), "Need atomic binding transaction")
        self.root = TemporaryDirectory()
        self.path = Path(self.root.name) / "legacy.db"
        self.db = database.SimpleDB(self.path)

    async def asyncTearDown(self):
        if hasattr(self, "root"):
            self.root.cleanup()

    async def test_C033_concurrent_binding_keeps_first_winner(self):
        ids = [str(1000000000 + i) for i in range(30)]
        values = await asyncio.gather(*(self.db.bind("user", sid) for sid in ids))
        self.assertEqual(sum(values), 1)
        self.assertEqual(await self.db.binding("user"), ids[values.index(True)])

    async def test_C034_preserve_existing_schema_and_empty_tombstone(self):
        db = sqlite3.connect(str(self.path))
        db.execute("CREATE TABLE bindings(qq_id TEXT PRIMARY KEY, sf6_id TEXT NOT NULL, created_at REAL)")
        db.executemany("INSERT INTO bindings VALUES (?,?,?)", [("1", "1000000000", 1), ("2", "", 2)])
        db.commit()
        db.close()
        self.assertFalse(await self.db.bind("1", "1000000001"))
        self.assertTrue(await self.db.bind("2", "1000000002"))
        self.assertEqual(await self.db.binding("1"), "1000000000")
        self.assertEqual(await self.db.binding("2"), "1000000002")
        self.assertEqual(await self.db.members("g"), {})

    async def test_C035_official_member_scoped_by_group_and_application(self):
        await self.db.bind("official:app:g1:a", "1000000000", "official:app:g1", "测试者")
        await self.db.bind("official:app:g2:a", "1000000001", "official:app:g2", "另一位")
        self.assertEqual(
            await self.db.members("official:app:g1"), {"official:app:g1:a": ("1000000000", "测试者")}
        )
        await self.db.unbind("official:app:g1:a")
        self.assertEqual(await self.db.members("official:app:g1"), {})
        self.assertEqual(await self.db.binding("official:app:g2:a"), "1000000001")

    async def test_C036_invalid_snapshot_rolls_back_without_losing_old_rows(self):
        await self.db.save_weekly("2026-W02", "g", [{"qq_id": "old", "rank": 1}])
        with self.assertRaises(sqlite3.IntegrityError):
            await self.db.save_weekly(
                "2026-W02", "g", [{"qq_id": "x", "rank": 1}, {"qq_id": "x", "rank": 2}]
            )
        self.assertEqual([r["qq_id"] for r in await self.db.weekly("2026-W02", "g")], ["old"])
        self.assertEqual([r["qq_id"] for r in await self.db.previous("2026-W03", "g")], ["old"])

    async def test_C037_cache_expiry_and_corrupt_cache_is_a_miss(self):
        await self.db.cache("1000000000", {"name": "test"})
        self.assertEqual(await self.db.cached("1000000000"), {"name": "test"})
        self.assertIsNone(await self.db.cached("1000000000", max_age=0))
        db = sqlite3.connect(str(self.path))
        db.execute("UPDATE stats_cache SET data_json='not json'")
        db.commit()
        db.close()
        self.assertIsNone(await self.db.cached("1000000000"))

    async def test_C038_replay_after_restart_dropped_once(self):
        key = "message1"
        self.assertTrue(await self.db.claim(key))
        another = database.SimpleDB(self.path)
        self.assertFalse(await another.claim(key))
        self.assertTrue(await another.claim("message2"))

    async def test_C039_parallel_writes_and_reads_never_cross_players(self):
        async def save(n):
            sid = str(1000000000 + n)
            await self.db.cache(sid, {"sid": sid})
            got = await self.db.cached(sid)
            self.assertEqual(got["sid"], sid)

        await asyncio.gather(*(save(i) for i in range(40)))

    async def test_C219_restore_only_latest_unexpired_message_digests(self):
        await self.db.initialize()
        now = time.time()
        rows = [(sha256(str(i).encode()).digest(), now + i) for i in range(-2, 4101)]
        db = sqlite3.connect(str(self.path))
        try:
            db.executemany("INSERT INTO processed_messages VALUES(?,?)", rows)
            db.commit()
        finally:
            db.close()
        fresh = database.SimpleDB(self.path)
        loaded = await fresh.recent_messages()
        self.assertEqual(len(loaded), 4096)
        self.assertEqual([x[0] for x in loaded], [item[0] for item in rows[-4096:]])
        self.assertTrue(all(time.monotonic() < until <= time.monotonic() + 4100 for _, until in loaded))
