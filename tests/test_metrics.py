"""Stats contract for mixed data scopes and incomplete Buckler profiles."""

import unittest
from dataclasses import asdict

from test_buckler import SID, profile, rival

from src.ai.sf6_ai import build_player_context
from src.analyzer.card_analyzer import analyze_card
from src.analyzer.stats import analyze
from src.buckler.models import MatchupStat, PlayerData
from src.buckler.parser import parse_profile


class Metrics(unittest.TestCase):
    def test_C107_unscoped_matchups_never_labeled_as_ranked(self):
        raw = profile()
        stats = raw["props"]["pageProps"]["play"]["battle_stats"]
        stats.update(rank_match_play_count=3, custom_room_match_play_count=7)
        player = parse_profile(raw, SID)
        self.assertEqual(player.ranked_matchups, [])
        self.assertEqual(
            [(r.opponent_char, r.wins, r.total, r.mode) for r in player.overall_matchups],
            [("肯", 6, 10, "overall")],
        )
        decoded = PlayerData.from_dict(asdict(player), SID)
        self.assertEqual(decoded.overall_matchups, player.overall_matchups)
        self.assertEqual(analyze(decoded)["overall_matchups"][0]["record"], "6/10")
        self.assertEqual(analyze_card(decoded, decoded.characters)["vs_list"][0]["detail"], "6/10")

    def test_C108_missing_values_do_not_create_negative_tags_or_ai_metrics(self):
        raw = profile()
        stats = raw["props"]["pageProps"]["play"]["battle_stats"]
        stats.update(
            throw_count=None,
            throw_tech="bad",
            received_throw_count=None,
            drive_parry=0.0,
            drive_impact=None,
        )
        player = parse_profile(raw, SID)
        card = analyze_card(player, player.characters)
        metrics = {r["key"]: r["value"] for r in card["offense_items"] + card["defense_items"]}
        for key in ("throw", "tech", "thrown", "di", "parry_rate", "corner_ratio", "pressed_time"):
            self.assertIsNone(metrics[key])
        self.assertEqual(metrics["parry"], 0)
        self.assertEqual(analyze(player)["tech_stats"]["投技成功"], "—")
        self.assertNotIn("#投得太少", card["tags"])
        self.assertNotIn("压角落 0", build_player_context(player))

    def test_C109_rounding_cannot_flip_threshold_classification(self):
        raw = profile()
        raw["props"]["pageProps"]["play"]["battle_stats"].update(
            received_throw_drive_parry=0.07, punish_counter=0.24
        )
        player = parse_profile(raw, SID)
        card = analyze_card(player, player.characters)
        metrics = {
            r["key"]: (r["value"], r["status"]) for r in card["offense_items"] + card["defense_items"]
        }
        self.assertEqual(metrics["drive_thrown"], (0.07, "偏低"))
        self.assertEqual(metrics["punish"], (0.24, "偏高"))

    def test_C110_mixed_matchup_sources_are_never_double_counted(self):
        player = PlayerData(
            ranked_matchups=[MatchupStat("肯", 3, 6)],
            casual_matchups=[MatchupStat("肯", 2, 3)],
            battle_hub_matchups=[MatchupStat("肯", 1, 1)],
        )
        self.assertEqual([(x.wins, x.total) for x in player.opponents()], [(6, 10)])
        player.overall_matchups = [MatchupStat("肯", 6, 10)]
        self.assertEqual([(x.wins, x.total) for x in player.opponents()], [(6, 10)])

    def test_C111_opponent_detail_fallback_when_only_aggregate_is_any(self):
        raw = profile()
        rows = raw["props"]["pageProps"]["play"]["character_win_rates_by_rival_character"]
        rows[0]["rival_character_win_rates"] = [rival("Any", 10, 6)]
        player = parse_profile(raw, SID)
        self.assertEqual([(r.wins, r.total) for r in player.opponents()], [(6, 10)])

    def test_C112_streak_and_recent_do_not_claim_more_than_actual_sample(self):
        player = parse_profile(profile(), SID)
        card = analyze_card(player, player.characters)
        self.assertEqual(card["streaks"]["sample"], 0)
        self.assertEqual(card["streaks"]["ranked_sample"], 0)

    def test_C194_partial_drive_must_not_claim_one_hundred_percent(self):
        raw = profile()
        for candidate in (None, -0.2, "0.1", True):
            stats = raw["props"]["pageProps"]["play"]["battle_stats"]
            stats.update(gauge_rate_drive_arts=candidate)
            player = parse_profile(raw, SID)
            card = analyze_card(player, player.characters)
            self.assertEqual(card["drive_items"], [])
            self.assertEqual(analyze(player)["drive_usage"], [])
            self.assertNotIn("斗气使用分布", build_player_context(player))
            self.assertNotIn("#蓝防当饭吃", card["tags"])

    def test_C195_incomplete_super_rates_never_renormalized(self):
        raw = profile()
        stats = raw["props"]["pageProps"]["play"]["battle_stats"]
        stats.update(gauge_rate_sa_lv1=0.2, gauge_rate_sa_lv2=0.1, gauge_rate_ca=0.3)
        player = parse_profile(raw, SID)
        self.assertEqual(analyze_card(player, player.characters)["sa_items"], [])

    def test_C196_complete_gauge_distributions_preserve_observed_zero(self):
        raw = profile()
        stats = raw["props"]["pageProps"]["play"]["battle_stats"]
        stats.update(
            gauge_rate_sa_lv1=0.2,
            gauge_rate_sa_lv2=0,
            gauge_rate_sa_lv3=0.5,
            gauge_rate_ca=0.3,
            gauge_rate_drive_rush_from_cancel=0.2,
            gauge_rate_drive_arts=0.2,
            gauge_rate_drive_reversal=0.05,
            gauge_rate_drive_rush_from_parry=0.08,
            gauge_rate_drive_impact=0.017,
            gauge_rate_drive_other=0,
        )
        player = PlayerData.from_dict(asdict(parse_profile(raw, SID)), SID)
        card = analyze_card(player, player.characters)
        self.assertEqual([x["pct"] for x in card["sa_items"]], [20, 0, 50, 30])
        self.assertEqual(card["drive_items"][0], {"label": "蓝防", "pct": 45.3})
        self.assertIn("蓝防 45.3%", build_player_context(player))

    def test_C197_malformed_wins_do_not_count_as_losses(self):
        raw = profile()
        play = raw["props"]["pageProps"]["play"]
        play["character_win_rates"][1].pop("win_count")
        play["character_win_rates_by_rival_character"][0]["rival_character_win_rates"][0]["win_count"] = (
            False
        )
        player = parse_profile(raw, SID)
        self.assertEqual(analyze(player)["overall_wr"], "25.0%")
        self.assertFalse(player.opponents())
        play["character_win_rates"][1]["win_count"] = 0
        self.assertEqual(analyze(parse_profile(raw, SID))["overall_wr"], "10.0%")
