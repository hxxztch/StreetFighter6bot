"""Check the visible content of weekly standings with mixed scoring units."""

import unittest
from unittest.mock import patch

from src.charts import weekly_renderer
from src.leaderboard import build_leaderboard


def entries(now, then):
    return build_leaderboard(
        [{"rank_label": n, "qq_id": str(i)} for i, n in enumerate(now)],
        [{"rank_label": n, "qq_id": str(i), "rank": i + 1} for i, n in enumerate(then)],
    )


class LeagueDisplay(unittest.TestCase):
    def render_calls(self, rows):
        with patch.object(weekly_renderer, "Page") as page:
            weekly_renderer.weekly("2026-W29", rows, "", 1)
            content = [c.args[2] for c in page.return_value.block.return_value.text.call_args_list]
            return page.call_args.args[-1], content

    def test_C198_master_without_placement_mr_included(self):
        rows = entries(["1500 MR", "25000 LP", "24899 LP", "未定级"], [])
        header, _ = self.render_calls(rows)
        self.assertIn("2 位大师", header)

    def test_C199_distinguish_placement_from_change_of_units(self):
        header, body = self.render_calls(entries(["18800 LP"], ["未定级"]))
        self.assertNotIn("跨段", body)
        self.assertIn("—", body)
        _, body = self.render_calls(entries(["1500 MR"], ["24800 LP"]))
        self.assertIn("跨段", body)
        _, body = self.render_calls(entries(["1498 MR"], ["1510 MR"]))
        self.assertIn("-12", body)

    def test_C250_partial_rows_do_not_claim_rank_gains_or_new_placements(self):
        rows = entries(["1500 MR", "23800 LP"], ["1545 MR"])
        for row in rows:
            row["partial"] = True
        rows[0]["rank_delta"] = 4
        head, body = self.render_calls(rows)
        self.assertIn("已获取", head)
        self.assertNotIn("升 4", body)
        self.assertNotIn("新上榜", body)
        self.assertIn("-45", body)
