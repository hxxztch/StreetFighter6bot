"""SF6 offline regressions previously observable through the public modules."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from src import database
from src.analyzer.card_analyzer import analyze_card
from src.buckler.client import _parse
from src.buckler.models import CharacterStat, PlayerData, TechStats
from src.leaderboard import build_leaderboard, top_character


class Stats(unittest.TestCase):
    def test_C001_master_above_lp_even_without_season_list(self):
        payload = {
            "props": {
                "pageProps": {
                    "fighter_banner_info": {"personal_info": {"fighter_id": "A"}},
                    "play": {
                        "character_league_infos": [
                            {
                                "is_played": True,
                                "character_name": "Ryu",
                                "league_info": {"league_point": 21000},
                            },
                            {
                                "is_played": True,
                                "character_name": "Ken",
                                "league_info": {"master_rating": 1572},
                            },
                        ]
                    },
                }
            }
        }
        data = _parse(payload, "0000000001")
        self.assertEqual(top_character(data)["label"], "1572 MR")
        self.assertEqual(data.characters[0].name, "肯")

    def test_C002_login_or_search_is_not_a_profile(self):
        self.assertIsNone(_parse({"props": {"pageProps": {"locale": "zh"}}}, "0000000001"))

    def test_C003_dont_subtract_lp_from_mr(self):
        old = {"qq_id": "u", "rank": 1, "rank_label": "24700 LP", "score": 24700}
        new = dict(old, rank_label="1501 MR", score=150100)
        result = build_leaderboard([new], [old])[0]
        self.assertIsNone(result["score_delta_display"])
        self.assertEqual(result["rank_delta"], 0)

    def test_C004_empty_data_produces_no_negative_tags(self):
        card = analyze_card(PlayerData(), [])
        self.assertEqual(card["tags"], [])

    def test_C005_unknown_thrown_is_not_sum_of_throws_and_escapes(self):
        stats = TechStats(games_played=100, throws_landed=3, throw_escapes=1)
        items = analyze_card(PlayerData(tech_stats=stats), [])["defense_items"]
        self.assertIsNone(next((i["value"] for i in items if i["key"] == "thrown"), None))

    def test_C006_structured_character_in_card(self):
        char = CharacterStat("春丽", 22, 12, 22, "D1 19000LP", 19000)
        self.assertEqual(analyze_card(PlayerData(characters=[char]), [char])["main_char"], "春丽")

    def test_C007_wrong_player_is_rejected(self):
        profile = {
            "props": {
                "pageProps": {
                    "fighter_banner_info": {"personal_info": {"short_id": 1111111111, "fighter_id": "A"}},
                    "play": {"character_league_infos": []},
                }
            }
        }
        self.assertIsNone(_parse(profile, "2222222222"))

    def test_C008_true_parry_rate_below_one_attempt(self):
        card = analyze_card(
            PlayerData(tech_stats=TechStats(games_played=11, drive_parry=0.5, perfect_parries=0.1)), []
        )
        stat = next(i for i in card["defense_items"] if i["key"] == "parry_rate")
        self.assertAlmostEqual(stat["value"], 20)


class Storage(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.work = TemporaryDirectory()
        self.old = database.DATABASE_PATH, database.db
        database.DATABASE_PATH = str(Path(self.work.name) / "isolated.db")
        database.db = database.SimpleDB()

    async def asyncTearDown(self):
        conn = getattr(database.db, "_db", None)
        if conn is not None:
            conn.close()
        database.DATABASE_PATH, database.db = self.old
        self.work.cleanup()

    async def test_C009_unbound_player_is_removed_from_refresh(self):
        await database.bind_qq_to_sf6("5", "0000000001")
        await database.bind_qq_to_sf6("5", "")
        self.assertFalse(await database.get_binding("5"))
        self.assertEqual(await database.all_bindings(), [])

    async def test_C010_refresh_replaces_only_requested_group(self):
        team = [{"qq_id": "p", "rank": 1}, {"qq_id": "q", "rank": 2}]
        for group in ("x", "y"):
            await database.save_weekly("2026-W40", group, team)
        await database.save_weekly("2026-W40", "x", team[:1])
        self.assertEqual(len(await database.get_weekly("2026-W40", "x")), 1)
        self.assertEqual(len(await database.get_weekly("2026-W40", "y")), 2)
