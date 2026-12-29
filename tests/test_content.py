import asyncio
import runpy
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

from src import config
from src.ai import sf6_ai
from src.ai.frame_data import lookup_frame_data
from src.analyzer.stats import analyze
from src.buckler import session
from src.buckler.models import CharacterStat, DriveUsage, GameModeTime, PlayerData, TechStats


class Content(IsolatedAsyncioTestCase):
    async def test_C054_no_automatic_capcom_login_on_import(self):
        attempts = []

        def prevent(coro):
            attempts.append(True)
            coro.close()

        with patch.object(asyncio, "run", side_effect=prevent):
            runpy.run_path(str(config.ROOT_DIR / "setup_session.py"), run_name="setup_session")
        self.assertFalse(attempts)

    async def test_C055_cookie_scope_and_write_safety(self):
        self.assertTrue(hasattr(session, "save_cookies"), "Cookie storage must be origin scoped")
        with TemporaryDirectory() as root:
            path = Path(root) / "session.txt"
            secret = secrets.token_hex(12)
            path.write_text(secret, encoding="utf-8")
            fake = [{"name": "x", "value": secrets.token_hex(10), "domain": "notstreetfighter.com"}]
            self.assertFalse(session.save_cookies(fake, path))
            self.assertTrue(path.read_text(encoding="utf-8") == secret)
            new = secrets.token_hex(10)
            self.assertTrue(
                session.save_cookies(
                    fake + [{"name": "test", "value": new, "domain": ".streetfighter.com"}], path
                )
            )
            self.assertTrue(path.read_text(encoding="utf-8") == "test=" + new)
            self.assertEqual(len(list(Path(root).iterdir())), 1)

    async def test_C056_player_prompt_has_metrics_without_personal_ids(self):
        p = PlayerData(
            username="SENSITIVE",
            player_id="1000000000",
            characters=[CharacterStat("隆", 5, 3, 5, "Master 1600MR", 160000)],
            tech_stats=TechStats(games_played=5, throws_landed=3.5),
            note="旧缓存",
        )
        context = sf6_ai.build_player_context(p)
        self.assertNotIn("SENSITIVE", context)
        self.assertNotIn("1000000000", context)
        for value in ("隆", "3/5", "1600MR", "3.5", "旧缓存"):
            self.assertIn(value, context)
        self.assertNotIn("0%", sf6_ai.build_player_context(PlayerData()))

    async def test_C057_chat_history_is_not_a_system_instruction(self):
        observed = []

        async def receive(messages, **kwargs):
            observed.extend(messages)
            return "先稳定防住，再找确反。"

        with patch.object(sf6_ai, "_call", side_effect=receive):
            reply = await sf6_ai.ask_chat("肯 2MK", "群友: OTHER_TEXT")
        self.assertEqual(reply, "先稳定防住，再找确反。")
        self.assertNotIn("OTHER_TEXT", observed[0]["content"])
        self.assertTrue(any("OTHER_TEXT" in x["content"] for x in observed if x["role"] == "user"))
        self.assertEqual(observed[-1]["content"], "肯 2MK")
        self.assertIn("FAT", observed[0]["content"])

    async def test_C058_local_alias_and_known_frame_data(self):
        for question, name in [
            ("老桑轻螺旋打桩", "Zangief"),
            ("维嘉剪刀脚", "M.Bison"),
            ("维嘉OD电钻", "M.Bison"),
            ("肯 2MK", "Ken"),
        ]:
            value = await asyncio.get_running_loop().run_in_executor(
                None, lookup_frame_data, question, 1200
            )
            self.assertIn(name, value.splitlines()[0])
            self.assertIn("启动", value)
            self.assertLessEqual(len(value), 1200)

    async def test_C059_zero_samples_and_drive_values_are_not_fabricated(self):
        result = analyze(
            PlayerData(
                drive_usage=DriveUsage(burnout_drain=4, drive_parry=1),
                game_time=GameModeTime(ranked_time=36000, casual_time=600, total_play_time=36600),
            )
        )
        self.assertEqual(result["overall_wr"], "—")
        self.assertEqual(result["drive_usage"][0]["raw"], 4)
        self.assertEqual(result["ranked_matchups"], [])
        self.assertEqual(result["mode_times"]["排位赛"], "10h00m")
        self.assertEqual(result["mode_times"]["休闲赛"], "10m")

    async def test_C060_ai_rejects_remote_plain_http(self):
        self.assertTrue(hasattr(sf6_ai, "valid_ai_url"), "AI destination not validated")
        self.assertFalse(sf6_ai.valid_ai_url("http://example.org/v1"))
        self.assertFalse(sf6_ai.valid_ai_url("https://key@api.example.org/v1"))
        self.assertTrue(sf6_ai.valid_ai_url("https://api.example.org/v1"))
        self.assertTrue(sf6_ai.valid_ai_url("http://localhost:11434/v1"))

    async def test_C261_no_character_guessed_from_common_notation_or_words(self):
        for query in (
            "2MK 被防几帧",
            "怎么拆投",
            "升龙怎么罚",
            "how to get started",
            "肯定要练什么",
            "周末舞台",
            "token",
            "shoryuken",
        ):
            with self.subTest(query=query):
                self.assertEqual(lookup_frame_data(query), "")
        self.assertEqual(lookup_frame_data("古烈不存在的招式"), "")

    async def test_C262_match_intended_move_and_strength_first(self):
        for query, expected in [
            ("老桑轻螺旋打桩", "LP Screw Piledriver"),
            ("维嘉轻剪刀脚", "LK Double Knee Press"),
            ("维嘉OD电钻", "OD Psycho Crusher"),
            ("肯重龙尾脚", "HK Dragonlash Kick"),
            ("肯中迅雷脚", "MK Jinrai Kick"),
            ("隆中升龙", "MP Shoryuken"),
            ("春丽蹲中脚", "Crouch MK"),
            ("老桑2MK", "Crouch MK"),
            ("Ken5HP", "Stand HP"),
            ("Ｋｅｎ ２ＭＫ", "Crouch MK"),
            ("Chun Li 2MK", "Crouch MK"),
            ("肯 623PP", "OD Shoryuken"),
            ("A.K.I. 5LP", "Stand LP"),
        ]:
            with self.subTest(query=query):
                result = lookup_frame_data(query)
                moves = [line for line in result.splitlines() if line.startswith("[")]
                self.assertTrue(moves)
                self.assertIn(expected, moves[0])
                self.assertIn("启动", moves[0])

    async def test_C263_comparison_both_characters_each_get_matching_frames(self):
        result = lookup_frame_data("肯和隆的2MK被防分别是几帧", max_chars=1600)
        self.assertEqual(result.count("Crouch MK"), 2)
        self.assertLess(result.index("角色：Ken"), result.index("角色：Ryu"))
        self.assertLessEqual(len(result), 1600)

    async def test_C264_frame_material_budget_counts_line_breaks_and_never_cuts_a_row(self):
        for budget in (0, 1, 100, 499, 899, 1004, 1200, 1800):
            with self.subTest(budget=budget):
                result = lookup_frame_data("维嘉电钻", max_chars=budget)
                self.assertLessEqual(len(result), budget)
                if result:
                    self.assertIn("Psycho Crusher", result)
                    self.assertIn("启动", result.splitlines()[-1])

    async def test_C265_local_ken_notes_are_scoped_to_relevant_questions(self):
        with patch.object(sf6_ai, "load_sf6_knowledge", return_value="样本攻略") as load:
            for q in ("你好", "肯定会被投吗", "隆 2mk", "维嘉OD电钻", "shoryuken"):
                with self.subTest(q=q):
                    prompt = await sf6_ai._prompt("教练", q)
                    self.assertNotIn("样本攻略", prompt)
            load.assert_not_called()
            self.assertIn("样本攻略", await sf6_ai._prompt("教练", "肯的压起身怎么练"))
            self.assertIn("样本攻略", await sf6_ai._prompt("教练", "Ken 2mk"))

    async def test_C266_unique_signature_and_ambiguous_shared_moves(self):
        self.assertIn("M.Bison", lookup_frame_data("轻剪刀脚被防"))
        self.assertIn("Zangief", lookup_frame_data("螺旋打桩机重版"))
        self.assertEqual(lookup_frame_data("轻波动拳"), "")
        self.assertEqual(lookup_frame_data("春丽轻螺旋打桩"), "")

    async def test_C267_recognize_only_unambiguous_localized_move_names(self):
        for query, name in [
            ("轻百裂张手可以确反吗", "E.Honda"),
            ("重螺旋飞箭", "Cammy"),
            ("精神力旋冲击被防", "M.Bison"),
        ]:
            with self.subTest(query=query):
                self.assertIn("角色：" + name, lookup_frame_data(query))
        self.assertEqual(lookup_frame_data("龙卷旋风腿"), "")
        self.assertEqual(lookup_frame_data("蹲下中脚"), "")

    async def test_C268_overhead_metadata_not_a_note_about_unrelated_moves(self):
        result = lookup_frame_data("隆的地面中段")
        self.assertIn("Collarbone Breaker", result)
        self.assertNotIn("Not an Overhead", result)
        self.assertNotIn("Jump LP", result)
        self.assertNotIn("Stand MP", lookup_frame_data("维嘉的中段"))

    async def test_C269_ordinary_prompt_does_not_ship_local_guide_or_filler_rows(self):
        prompt = await sf6_ai._prompt("简短回答", "你好")
        self.assertLess(len(prompt), 500)
        self.assertNotIn("FAT帧数数据库", prompt)
        self.assertNotIn("FAT帧数数据库", await sf6_ai._prompt("教练", "嘉米厉害吗"))
        self.assertIn("fWalk=", lookup_frame_data("隆步速"))

    async def test_C270_partial_or_unsupported_frame_assets_degrade_safely(self):
        from src.ai import frame_data

        for broken in (
            [{"unexpected": True}],
            {"Ken": {"moves": None}},
            {"Ken": {"moves": {"normal": {"Stand LP": False}}}},
        ):
            with patch.object(frame_data, "load_frame_data", return_value=broken):
                self.assertEqual(lookup_frame_data("肯5LP"), "")
        with patch.object(frame_data, "load_move_names_zh", return_value=None):
            result = lookup_frame_data("隆2MK")
            self.assertIn("Crouch MK", result)
