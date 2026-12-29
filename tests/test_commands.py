"""Public commands exercised with temporary SQLite and deterministic external services."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from src import config, database
from src.buckler.models import CharacterStat, PlayerData
from src.leaderboard import current_week_id
from src.messaging import Message, UserError

SID = "1000000001"
SID2 = "1000000002"


def ev(text, who="u", group="g", *, direct=False, target=None, mentioned=True, key="m", nick="群友甲"):
    return Message(
        who if direct else group,
        who,
        key,
        text,
        target=target,
        mentioned=mentioned,
        nickname=nick,
        direct=direct,
    )


class Players:
    def __init__(self):
        self.calls = []
        self.fail = set()

    async def get(self, sid, *, refresh=False, include_matches=True):
        self.calls.append((sid, refresh, include_matches))
        await asyncio.sleep(0)
        if sid in self.fail:
            raise UserError("战绩暂不可用")
        char = (
            CharacterStat("肯", 4, 3, 4, "Master 1522MR", 152200)
            if sid == SID
            else CharacterStat("隆", 2, 2, 2, "D2 20600LP", 20600)
        )
        return PlayerData(username="样本", player_id=sid, characters=[char])


class Transport:
    def __init__(self):
        self.roster = {"5": "群友", "9": "其他"}
        self.history_calls = 0

    async def members(self, group):
        return self.roster

    async def history(self, event):
        self.history_calls += 1
        return "先前群聊"


class Charts:
    def __init__(self):
        self.images = []

    async def card(self, data):
        self.images.append(("card", data.player_id))
        return Path("card.png")

    async def dashboard(self, data):
        self.images.append(("dashboard", data.player_id))
        return Path("dashboard.png")

    async def weekly(self, week, group, entries, note="", *, number=1):
        self.images.append(("weekly", week, group, entries, note))
        return Path("weekly.png")


class Commands(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertTrue((config.ROOT_DIR / "src/commands.py").is_file(), "Missing unified command router")
        from src.commands import Commands

        self.root = TemporaryDirectory()
        self.db = database.SimpleDB(Path(self.root.name) / "d.db")
        self.players = Players()
        self.transport = Transport()
        self.charts = Charts()
        self.official = config.Settings("official", app_id="12")
        self.make = lambda cfg: Commands(cfg, self.db, self.players, self.charts)
        self.bot = self.make(self.official)

    async def asyncTearDown(self):
        if hasattr(self, "root"):
            self.root.cleanup()

    async def call(self, event):
        try:
            return await self.bot.execute(event, self.transport)
        except UserError as err:
            return str(err)

    async def test_C061_help_lists_public_commands_and_ignores_other_bots(self):
        help_text = await self.call(ev("/help"))
        for cmd in "bind unbind myid card dashboard weekly ai help".split():
            self.assertIn("/" + cmd, help_text)
        self.assertNotIn("/weekrefresh", help_text)
        self.assertIsNone(await self.call(ev("/roll")))
        self.assertIsNone(await self.call(ev("普通聊天", mentioned=False)))

    async def test_C062_binding_id_exactly_ten_ascii_digits(self):
        for invalid in ("1", "12345678901", "１２３４５６７８９０", "1000000001!", "-100000000"):
            result = await self.call(ev("/bind " + invalid))
            self.assertNotIn("成功", result)
        self.assertIn("成功", await self.call(ev("/BIND " + SID)))
        self.assertIn(SID, await self.call(ev("/myid")))
        self.assertIn("已", await self.call(ev("/bind " + SID)))
        self.assertIn("/unbind", await self.call(ev("/bind " + SID2)))
        self.assertIn(SID, await self.call(ev("/myid")))
        self.assertIn("解除", await self.call(ev("/unbind")))
        self.assertIn("/bind", await self.call(ev("/myid")))

    async def test_C063_private_group_and_legacy_binding_isolation(self):
        await self.db.bind("5", SID)
        await self.call(ev("/bind " + SID2, who="5"))
        self.assertIn(SID2, await self.call(ev("/myid", who="5")))
        self.assertNotIn(SID2, await self.call(ev("/myid", who="5", group="two")))
        self.assertNotIn(SID2, await self.call(ev("/myid", who="5", direct=True)))
        self.assertEqual(await self.db.binding("5"), SID)
        self.bot = self.make(config.Settings("napcat"))
        self.assertIn(SID, await self.call(ev("/myid", who="5", group="18")))

    async def test_C064_targets_self_mention_and_explicit_id(self):
        self.assertIn("/bind", await self.call(ev("/card")))
        await self.call(ev("/bind " + SID))
        await self.call(ev("/bind " + SID2, who="p"))
        self.assertEqual(await self.call(ev("/card")), Path("card.png"))
        self.assertEqual(await self.call(ev("/dashboard", target="p")), Path("dashboard.png"))
        await self.call(ev("/card " + SID2))
        self.assertEqual(self.charts.images, [("card", SID), ("dashboard", SID2), ("card", SID2)])
        self.assertIn("绑定", await self.call(ev("/card", target="unknown")))
        self.assertNotIsInstance(await self.call(ev("/dashboard " + SID, target="p")), Path)
        self.assertEqual(len(self.players.calls), 3)

    async def test_C065_weekly_reuses_snapshot_refresh_replaces_missing(self):
        await self.call(ev("/bind " + SID))
        await self.call(ev("/bind " + SID2, who="p", nick="群友乙"))
        await self.call(ev("/bind " + SID2, who="z", group="elsewhere"))
        self.assertEqual(await self.call(ev("/weekly")), Path("weekly.png"))
        self.assertEqual([x["nickname"] for x in self.charts.images[-1][3]], ["群友甲", "群友乙"])
        self.assertEqual(len(self.players.calls), 2)
        self.assertFalse(any(r[2] for r in self.players.calls))
        await self.call(ev("/weekly"))
        self.assertEqual(len(self.players.calls), 2)
        await self.call(ev("/unbind", who="p"))
        await self.call(ev("/weekrefresh"))
        self.assertEqual(len(self.charts.images[-1][3]), 1)
        self.assertEqual(self.players.calls[-1], (SID, True, False))
        group = self.charts.images[-1][2]
        self.assertEqual(len(await self.db.weekly(current_week_id(), group)), 1)

    async def test_C066_weekly_failure_preserves_last_complete_snapshot(self):
        await self.call(ev("/bind " + SID))
        await self.call(ev("/bind " + SID2, who="p"))
        await self.call(ev("/weekly"))
        group = self.charts.images[-1][2]
        old = await self.db.weekly(current_week_id(), group)
        self.players.fail.add(SID)
        await self.call(ev("/weekrefresh"))
        self.assertEqual(await self.db.weekly(current_week_id(), group), old)
        self.assertTrue(self.charts.images[-1][-1])
        self.assertEqual(len(self.charts.images[-1][3]), 2)

    async def test_C067_napcat_roster_filters_old_bindings(self):
        self.bot = self.make(config.Settings("napcat"))
        await self.db.bind("5", SID)
        await self.db.bind("8", SID2)
        await self.call(ev("/weekly", group="18", who="5"))
        self.assertEqual([x["nickname"] for x in self.charts.images[-1][3]], ["群友"])
        self.assertEqual(self.players.calls, [(SID, False, False)])

    async def test_C068_personal_test_user_no_group_leak(self):
        for name in ("weekly", "weekrefresh"):
            self.assertIn("群", await self.call(ev("/" + name, direct=True)))
        self.assertFalse(self.charts.images)
        await self.call(ev("/bind " + SID, direct=True))
        self.assertEqual(await self.call(ev("/dashboard", direct=True)), Path("dashboard.png"))

    async def test_C069_empty_weekly_does_not_invent_data(self):
        self.assertIn("/bind", await self.call(ev("/weekly")))
        self.assertFalse(self.players.calls)
        self.assertFalse(self.charts.images)

    async def test_C070_ai_gets_bound_metrics_falls_back_to_general(self):
        await self.call(ev("/bind " + SID))
        with patch("src.commands.ai.AI_ENABLED", True), patch(
            "src.commands.ai.ask_sf6", return_value="保持距离"
        ) as ask:
            self.assertEqual(await self.call(ev("/ai 怎么立回")), "保持距离")
            self.assertIn("1522MR", ask.call_args.args[1])
            self.players.fail.add(SID)
            self.assertIn("保持距离", await self.call(ev("/ai 再分析一下")))
            self.assertNotIn("1522MR", ask.call_args.args[1])
            self.assertEqual(ask.await_count, 2)
            self.assertIn("/ai", await self.call(ev("/ai")))

    async def test_C071_chat_context_isolated_and_opt_in(self):
        with patch("src.commands.ai.AI_ENABLED", True), patch(
            "src.commands.ai.ask_chat", return_value="回答"
        ) as ask:
            self.assertEqual(await self.call(ev("刚才的问题")), "回答")
            self.assertEqual(ask.call_args.args[1], "")
            await self.call(ev("继续"))
            self.assertIn("刚才的问题", ask.call_args.args[1])
            await self.call(ev("新群", group="second"))
            self.assertEqual(ask.call_args.args[1], "")
            self.assertEqual(self.transport.history_calls, 0)
            self.bot = self.make(config.Settings("napcat", chat_history="group"))
            await self.call(ev("提问", who="5", group="18"))
            self.assertEqual(self.transport.history_calls, 1)
            self.assertIn("先前群聊", ask.call_args.args[1])

    async def test_C072_collapse_same_weekly_and_bound_concurrency(self):
        await self.call(ev("/bind " + SID))
        results = await asyncio.gather(*(self.call(ev("/weekly", key=str(i))) for i in range(6)))
        self.assertEqual(set(results), {Path("weekly.png")})
        self.assertEqual(len(self.players.calls), 1)

    async def test_C206_unbind_with_arguments_or_another_mention_keeps_my_registration(self):
        await self.call(ev("/bind " + SID))
        for msg in [ev("/unbind " + SID2), ev("/unbind", target="v"), ev("/unbind @多人")]:
            self.assertIn("/unbind", await self.call(msg))
            self.assertIn(SID, await self.call(ev("/myid")))
        self.assertIn("解除", await self.call(ev("/unbind")))
        self.assertNotIn(SID, await self.call(ev("/myid")))
