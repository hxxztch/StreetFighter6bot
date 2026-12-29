"""Weekly race regressions: one group, two readers, changes to authorization."""

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_commands import SID, SID2, Charts, Players, Transport, ev

from src.buckler.models import CharacterStat, PlayerData
from src.commands import Commands
from src.config import Settings
from src.database import SimpleDB
from src.leaderboard import current_week_id
from src.messaging import UserError


class Standings(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = SimpleDB(Path(temp.name) / "run.db")
        self.players = Players()
        self.charts = Charts()
        self.link = Transport()
        self.app = Commands(Settings("official", app_id="1"), self.db, self.players, self.charts)
        self.week = current_week_id()
        self.group = self.app.room(ev("/weekly"))
        await self.call("/bind " + SID)

    async def asyncTearDown(self):
        await self.app.close()

    async def call(self, command, who="u"):
        try:
            return await self.app.execute(ev(command, who=who), self.link)
        except UserError as exc:
            return str(exc)

    async def rows(self):
        return await self.db.weekly(self.week, self.group)

    async def test_C143_mid_refresh_unbind_cannot_commit_or_render_removed_user(self):
        entered, release = asyncio.Event(), asyncio.Event()
        normal = self.players.get

        async def slow(*args, **kwargs):
            entered.set()
            await release.wait()
            return await normal(*args, **kwargs)

        self.players.get = slow
        task = asyncio.create_task(self.call("/weekrefresh"))
        await asyncio.wait_for(entered.wait(), 2)
        await self.call("/unbind")
        release.set()
        result = await task
        self.assertIn("绑定", str(result))
        self.assertFalse(self.charts.images)
        self.assertEqual(await self.rows(), [])

    async def test_C144_forced_and_regular_queries_never_overwrite_fresher_board(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def changing(sid, refresh=False, **kwargs):
            if not refresh:
                entered.set()
                await release.wait()
            char = CharacterStat("隆", 30, 18, 30, "Master 1600MR" if refresh else "Master 1400MR")
            return PlayerData("样例", sid, characters=[char])

        self.players.get = changing
        first = asyncio.create_task(self.call("/weekly"))
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(self.call("/weekrefresh"))
        await asyncio.sleep(0.08)
        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), 3)
        self.assertEqual((await self.rows())[0]["rank_label"], "1600 MR")

    async def test_C145_no_character_rows_cannot_truncate_an_existing_complete_snapshot(self):
        await self.call("/bind " + SID2, who="z")
        await self.call("/weekly")
        before = await self.rows()
        normal = self.players.get

        async def no_character(sid, **kwargs):
            if sid == SID2:
                return PlayerData("甲", sid)
            return await normal(sid, **kwargs)

        self.players.get = no_character
        await self.call("/weekrefresh")
        self.assertEqual(await self.rows(), before)
        self.assertIn("上次", self.charts.images[-1][-1])

    async def test_C146_viewer_joins_in_progress_refresh_instead_of_duplicate_requests(self):
        started, finish = asyncio.Event(), asyncio.Event()
        calls = []
        normal = self.players.get

        async def pending(sid, **kw):
            calls.append(sid)
            started.set()
            await finish.wait()
            return await normal(sid, **kw)

        self.players.get = pending
        refresh = asyncio.create_task(self.call("/weekrefresh"))
        await asyncio.wait_for(started.wait(), 2)
        requests = [asyncio.create_task(self.call("/weekly")) for _ in range(3)]
        await asyncio.sleep(0.08)
        finish.set()
        await asyncio.gather(refresh, *requests)
        self.assertEqual(calls, [SID])

    async def test_C147_optimistic_check_rejects_new_owner_at_write_boundary(self):
        owner = self.app.member(ev("/weekly"))
        await self.db.unbind(owner)
        await self.db.bind(owner, SID2, self.group)
        saved = await self.db.save_weekly(
            self.week, self.group, [{"qq_id": owner, "sf6_id": SID, "rank": 1}], expected={owner: SID}
        )
        self.assertFalse(saved)
        self.assertEqual(await self.rows(), [])

    async def test_C148_roster_loss_during_napcat_refresh_is_rechecked(self):
        self.app = Commands(Settings("napcat"), self.db, self.players, self.charts)
        await self.db.bind("5", SID)
        source = self.players.get

        async def departing(sid, **kw):
            self.link.roster.pop("5")
            return await source(sid, **kw)

        self.players.get = departing
        result = await self.call("/weekly", who="5")
        self.assertIn("群", str(result))
        self.assertFalse(self.charts.images)

    async def test_C149_bound_player_leaves_during_failed_refresh_does_not_show_old_data(self):
        await self.call("/weekly")
        self.charts.images.clear()

        async def failed(sid, **kw):
            await self.call("/unbind")
            raise UserError("unavailable")

        self.players.get = failed
        self.assertIn("绑定", str(await self.call("/weekrefresh")))
        self.assertFalse(self.charts.images)

    async def test_C150_all_waiters_cancel_then_shutdown_leaves_no_weekly_job(self):
        entered = asyncio.Event()

        async def blocked(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        self.players.get = blocked
        first = asyncio.create_task(self.call("/weekly"))
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(self.call("/weekrefresh"))
        await asyncio.sleep(0.02)
        first.cancel()
        second.cancel()
        await asyncio.gather(first, second, return_exceptions=True)
        await asyncio.wait_for(self.app.close(), 1)
        self.assertFalse(self.app._boards)

    async def test_C246_one_slow_profile_cannot_discard_completed_weekly_results(self):
        await self.call("/bind " + SID2, who="v")
        await self.call("/bind 1000000003", who="w")
        normal = self.players.get
        finished = asyncio.Event()

        async def slow(sid, **kw):
            if sid == SID:
                try:
                    await asyncio.Event().wait()
                finally:
                    finished.set()
            return await normal(sid, **kw)

        self.players.get = slow
        with patch("src.commands.BOARD_SECONDS", 0.14, create=True):
            await asyncio.wait_for(self.call("/weekly"), 0.9)
        self.assertTrue(finished.is_set())
        self.assertEqual(await self.rows(), [])
        actual = self.charts.images[-1]
        self.assertIn("暂缺 1 人", actual[-1])
        self.assertEqual({row["sf6_id"] for row in actual[3]}, {SID2, "1000000003"})
        self.assertTrue(all(row["partial"] and row["rank_delta"] is None for row in actual[3]))
        self.players.get = normal
        await self.call("/weekly")
        self.assertEqual(len(await self.rows()), 3)

    async def test_C247_timed_out_refresh_retains_complete_board(self):
        await self.call("/bind " + SID2, who="v")
        await self.call("/weekly")
        before = await self.rows()
        normal = self.players.get

        async def slow(sid, **kw):
            if sid == SID2:
                await asyncio.Event().wait()
            return await normal(sid, **kw)

        self.players.get = slow
        with patch("src.commands.BOARD_SECONDS", 0.08, create=True):
            await asyncio.wait_for(self.call("/weekrefresh"), 0.8)
        self.assertEqual(await self.rows(), before)
        self.assertEqual(len(self.charts.images[-1][3]), 2)
        self.assertIn("上次", self.charts.images[-1][-1])

    async def test_C248_added_member_missing_from_older_snapshot_signaled(self):
        await self.call("/weekly")
        await self.call("/bind " + SID2, who="late")
        self.players.fail.add(SID2)
        await self.call("/weekrefresh")
        image = self.charts.images[-1]
        self.assertIn("暂缺 1 人", image[-1])
        self.assertTrue(image[3][0]["partial"])
        self.assertEqual(len(await self.rows()), 1)

    async def test_C249_week_boundary_never_commits_to_previous_week(self):
        with patch("src.commands.current_week_id", side_effect=["2026-W52", "2026-W53"]):
            self.assertIn("周次", str(await self.call("/weekly")))
        self.assertFalse(self.charts.images)
        self.assertEqual(await self.db.weekly("2026-W52", self.group), [])

    async def test_C258_late_joiner_detected_within_commit_transaction(self):
        await self.call("/weekly")
        before = await self.rows()
        self.charts.images.clear()
        write = self.db.save_weekly

        async def add_then_write(*args, **kwargs):
            await self.call("/bind " + SID2, who="new")
            return await write(*args, **kwargs)

        with patch.object(self.db, "save_weekly", side_effect=add_then_write):
            result = await self.call("/weekrefresh")
        self.assertIn("绑定", str(result))
        self.assertEqual(before, await self.rows())
        self.assertFalse(self.charts.images)
