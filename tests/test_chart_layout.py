"""Measure text using the renderer's actual fonts, pixel sizes and draw positions."""

import unittest

from samples import board, player
from test_buckler import SID, profile

from src.buckler.models import DriveUsage
from src.buckler.parser import parse_profile
from src.charts import renderer
from src.charts.card_renderer import card
from src.charts.dashboard_renderer import dashboard
from src.charts.weekly_renderer import weekly


class Probe:
    """The draw commands are evaluated without saving a duplicate raster."""

    def __init__(self, page):
        self.boxes = []
        self.labels = []
        self.page = page
        for op in page.ops:
            op(self)

    def text(self, point, text, font, fill):
        x, y = point
        a, b, c, d = font.getbbox(text)
        self.boxes.append((x + a, y + b, x + c, y + d))
        self.labels.append(text)

    def rectangle(self, *args, **kwargs):
        pass

    def polygon(self, *args, **kwargs):
        pass


class Layout(unittest.TestCase):
    def validate(self, probe):
        width, height = renderer.px(renderer.W), renderer.px(probe.page.height)
        self.assertLessEqual(height, 8192)
        for i, (left, top, right, bottom) in enumerate(probe.boxes):
            self.assertTrue(0 <= left < right <= width and 0 <= top < bottom <= height, probe.labels[i])
            for j, (a, x, c, y) in enumerate(probe.boxes[:i]):
                overlap = min(c, right) > max(a, left) and min(bottom, y) > max(top, x)
                self.assertFalse(overlap, (probe.labels[i], probe.labels[j]))

    def test_C220_three_mobile_templates_without_text_collisions(self):
        sample = player()
        for page in (
            dashboard(sample),
            card(sample, sample.characters),
            weekly("2026-W29", board(), "", 1),
        ):
            p = Probe(page)
            self.validate(p)
            self.assertFalse([label for label in p.labels if "…" in label])

    def test_C221_time_axes_explicit_and_consistent(self):
        sample = player()
        p = Probe(dashboard(sample))
        self.assertTrue(any("最新在右" in label for label in p.labels))
        self.assertIn("最新在上", p.labels)
        timeline = [s for s in p.labels if s in ("W", "L")]
        self.assertEqual(
            timeline, ["W" if row.result == "win" else "L" for row in reversed(sample.recent_matches)]
        )

    def test_C222_rank_names_and_score_units_are_consistent(self):
        sample = player()
        p = Probe(dashboard(sample))
        self.assertTrue(any("钻石" in s and "22900 LP" in s for s in p.labels))
        self.assertTrue(any("大师" in s and "1628 MR" in s for s in p.labels))
        labels = Probe(card(sample, [sample.characters[1]])).labels
        self.assertTrue(any("钻石" in s and "22900 LP" in s for s in labels))

    def test_C223_percent_sign_survives_hundred_percent_share(self):
        sample = player()
        sample.drive_usage = DriveUsage(drive_rush_cancel=1)
        for page in (dashboard(sample), card(sample, sample.characters)):
            p = Probe(page)
            self.validate(p)
            self.assertTrue({"100.0%", "100%"} & set(p.labels))
            self.assertFalse([s for s in p.labels if "…" in s])

    def test_C224_missing_mode_count_not_printed_as_zero(self):
        raw = profile()
        data = parse_profile(raw, SID)
        labels = Probe(dashboard(data)).labels
        self.assertNotIn("0 场", labels)
        self.assertIn("10 场", labels)
        raw["props"]["pageProps"]["play"]["battle_stats"]["battle_hub_match_play_count"] = 0
        self.assertIn("0 场", Probe(dashboard(parse_profile(raw, SID))).labels)

    def test_C225_maximum_weekly_page_long_names_and_negative_delta(self):
        rows = board(53)
        rows[8]["nickname"] = "A字测()*" * 32
        rows[8]["character"] = "超级长的角色名称" * 12
        for num in (1, 2):
            p = Probe(weekly("2026-W29", rows, "未完成刷新 · 显示本周上次快照", num))
            self.validate(p)
            self.assertIn("…", "".join(p.labels))
            self.assertTrue(any(f"第 {num} / 2 页" in text for text in p.labels))
