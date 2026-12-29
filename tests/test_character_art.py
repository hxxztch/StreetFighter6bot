"""SF6 · check artwork against the public originals and the data behind each view."""

import asyncio
import csv
import hashlib
import os
import shutil
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageChops
from samples import board, player

from src.buckler.models import MatchupStat, PlayerData
from src.charts import renderer
from src.charts.card_renderer import card
from src.charts.dashboard_renderer import dashboard, render
from src.charts.weekly_renderer import render_weekly, weekly

NAMES = "隆 卢克 杰米 春丽 古烈 金佰莉 朱莉 肯 布兰卡 达尔西姆 本田 迪杰 曼侬 玛丽莎 JP 桑吉尔夫 莉莉 嘉米 拉希德 阿鬼 爱德 豪鬼 维嘉 特瑞 舞 艾琳娜 沙加特 深红毒蛇 阿历克斯 英格丽德 亚斯敏 阿俊 蒂法".split()
SLUGS = (
    "ryu luke jamie chunli guile kimberly juri ken blanka dhalsim ehonda deejay manon marisa jp "
    "zangief lily cammy rashid aki ed gouki_akuma vega_mbison terry mai elena sagat cviper alex "
    "ingrid yasmine arjun tifa"
).split()
ASSETS = Path(renderer.__file__).with_name("assets")
HEIGHT = renderer.px(renderer.HEADER)


def header(page):
    with page.paint() as img:
        return img.crop((0, 0, img.width, HEIGHT))


def fingerprint(image, left=680, right=1440):
    return hashlib.sha256(image.crop((left, 0, right, HEIGHT)).tobytes()).digest()


def evidence(case_id, name, image):
    if os.getenv("TEST_EVIDENCE"):
        folder = Path(os.environ["TEST_EVIDENCE"]) / case_id / os.environ["TEST_BATCH"]
        folder.mkdir(exist_ok=True, parents=True)
        image.save(folder / (name + ".png"))


class CharacterArt(unittest.TestCase):
    def test_C273_dashboard_uses_most_played_not_highest_rank(self):
        data = player()
        before = header(dashboard(data))
        data.characters.reverse()
        self.assertEqual(fingerprint(before), fingerprint(header(dashboard(data))))
        data.characters[0].usage_count = 999
        after = header(dashboard(data))
        self.assertNotEqual(fingerprint(before), fingerprint(after))
        self.assertEqual(fingerprint(before, 0, 520), fingerprint(after, 0, 520))

    def test_C274_card_honors_representative_and_actual_opponent(self):
        data = player()
        initial = header(card(data, data.characters))
        cammy = header(card(data, [data.characters[1]]))
        self.assertNotEqual(fingerprint(initial, 700, 925), fingerprint(cammy, 700, 925))
        self.assertEqual(fingerprint(initial, 1130), fingerprint(cammy, 1130))
        data.overall_matchups = [MatchupStat("隆", 5, 12)]
        ryu = header(card(data, data.characters))
        self.assertNotEqual(fingerprint(initial, 1130), fingerprint(ryu, 1130))
        self.assertEqual(fingerprint(initial, 700, 925), fingerprint(ryu, 700, 925))
        data.overall_matchups = [MatchupStat("隆", 0, 1)]
        single = header(card(data, data.characters))
        data.overall_matchups[0].opponent_char = "豪鬼"
        self.assertEqual(fingerprint(single), fingerprint(header(card(data, data.characters))))

    def test_C275_weekly_uses_the_podium_across_pages(self):
        entries = board(52)

        def banner(page=1):
            return fingerprint(header(weekly("2026-W29", entries, "", page)))

        initial = banner()
        self.assertEqual(banner(2), initial)
        entries[3]["character"] = "爱德"
        self.assertEqual(banner(), initial)
        for rank in range(3):
            before = entries[rank]["character"]
            entries[rank]["character"] = "古烈"
            self.assertNotEqual(banner(), initial, before)
            entries[rank]["character"] = before

    def test_C276_official_aliases_do_not_accept_paths_or_aggregate_rows(self):
        from src.charts.artwork import fighter

        self.assertEqual(len(NAMES), 33)
        self.assertEqual([fighter(name) for name in NAMES], SLUGS)
        self.assertEqual([fighter(name) for name in SLUGS], SLUGS)
        for name, slug in {
            " Chun-Li ": "chunli", "春麗": "chunli", "A.K.I.": "aki", "E. Honda": "ehonda",
            "Edmond Honda": "ehonda", "M.Bison": "vega_mbison", "M. Bison": "vega_mbison",
            "维加": "vega_mbison", "Akuma": "gouki_akuma", "Gouki": "gouki_akuma",
            "C. Viper": "cviper", "不知火舞": "mai", "Dee Jay": "deejay",
            "亚思敏": "yasmine", "阿里克斯": "alex", "ＪＰ": "jp",
        }.items():
            self.assertEqual(fighter(name), slug, name)
        for unsafe in (None, "", "Any", "总计", "罗斯", "../ryu", r"..\ken", "ken.png", "/ryu"):
            self.assertIsNone(fighter(unsafe))

    def test_C277_source_bytes_and_roster_are_complete_and_unique(self):
        with (ASSETS / "SOURCES.csv").open(encoding="utf-8-sig") as f:
            sources = list(csv.DictReader(f))
        expected = {"stage.jpg": "bg_character.jpg"}
        for i, slug in enumerate(SLUGS, 1):
            cover = {"gouki_akuma": "sns_akuma", "vega_mbison": "sns_mbison"}.get(slug, "sns")
            expected[f"characters/{slug}.jpg"] = f"{slug}/{cover}.jpg"
            expected[f"characters/{slug}.png"] = f"select_character{i}_over.png"
        self.assertEqual(len(sources), len(expected))
        self.assertEqual({row["path"] for row in sources}, set(expected))
        self.assertEqual(len({row["sha256"] for row in sources}), len(expected))
        for row in sources:
            name = row["path"]
            self.assertEqual(row["url"], "https://www.streetfighter.com/6/assets/images/character/" + expected[name])
            path = ASSETS / name
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), row["sha256"], name)
            with Image.open(path) as image:
                image.load()
                if name.endswith(".png"):
                    self.assertEqual((image.format, image.size), ("PNG", (575, 625)))
                else:
                    self.assertEqual(image.format, "JPEG")
                    self.assertGreaterEqual(image.width, 800)

    def test_C278_visible_faces_match_official_art_for_every_fighter(self):
        data = player()
        for name, slug in zip(NAMES, SLUGS):
            data.characters[0].name = name
            result = header(dashboard(data))
            with Image.open(ASSETS / "characters" / (slug + ".jpg")) as original:
                width = round(HEIGHT * original.width / original.height)
                expected = original.resize((width, HEIGHT), Image.Resampling.LANCZOS)
            # The middle of the official shot must appear unaltered, including the face.
            box = (width // 5, 24, width * 3 // 4, HEIGHT - 40)
            area = (result.width - width + box[0], box[1], result.width - width + box[2], box[3])
            self.assertIsNone(ImageChops.difference(result.crop(area), expected.crop(box)).getbbox(), slug)
            evidence("C278", slug, result)

    def test_C279_missing_and_corrupt_assets_keep_a_readable_page(self):
        from src.charts import artwork

        empty = PlayerData(username="空白玩家", player_id="1000000000")
        for page in (dashboard(empty), card(empty, []), weekly("2026-W29", [], "", 1)):
            self.assertIsNone(header(page).getcolors(3000))
        data = player()
        baseline = header(dashboard(data))
        with tempfile.TemporaryDirectory() as work, patch.object(artwork, "ASSETS", Path(work)):
            folder = Path(work) / "characters"
            folder.mkdir()
            (folder / "chunli.jpg").write_bytes(b"not a picture")
            (folder / "ken.png").write_bytes(b"broken")
            fallback = header(dashboard(data))
            self.assertNotEqual(fingerprint(baseline), fingerprint(fallback))
            self.assertIsNone(fallback.crop((0, 0, 510, HEIGHT)).getcolors(100))
            for page in (card(data, data.characters), weekly("2026-W29", board(), "", 1)):
                self.assertEqual(header(page).size, (1440, HEIGHT))
        self.assertEqual(fingerprint(header(dashboard(data))), fingerprint(baseline))

    def test_C280_large_page_and_interleaved_requests_stay_within_budget(self):
        async def render_all():
            first = player()
            second = player()
            second.characters[0].name = "卢克"
            return await asyncio.gather(
                render(first, memory=True), render_weekly("2026-W29", "fake", board(50), memory=True),
                render(second, memory=True), render(first, memory=True)
            )

        buffers = asyncio.run(render_all())
        self.assertEqual(buffers[0], buffers[3])
        self.assertNotEqual(buffers[0], buffers[2])
        for data in buffers:
            self.assertLessEqual(len(data), 4 * 1024 * 1024)
            with Image.open(BytesIO(data)) as image:
                self.assertEqual((image.format, image.width), ("PNG", 1440))
                self.assertLessEqual(image.height, 8192)
                image.verify()

    def test_C281_rows_show_matching_color_portraits(self):
        from test_chart_layout import Probe

        def face(page, name, x):
            probe = Probe(page)
            box = next(box for text, box in zip(probe.labels, probe.boxes) if text == name and box[1] > HEIGHT)
            with page.paint() as img:
                cx = renderer.px(x)
                cy = (box[1] + box[3]) // 2
                patch = img.crop((cx - 23, cy - 22, cx + 23, cy + 22))
                self.assertIsNone(patch.getcolors(400), name)
                return hashlib.sha256(patch.tobytes()).digest()

        data = player()
        initial = face(dashboard(data), "春丽", 78)
        data.characters[0].name = "隆"
        self.assertNotEqual(initial, face(dashboard(data), "隆", 78))
        rival = face(card(data, data.characters), "肯", 76)
        data.overall_matchups = [MatchupStat("朱莉", 19, 37)]
        self.assertNotEqual(rival, face(card(data, data.characters), "朱莉", 76))
        rows = board()
        first = face(weekly("2026-W29", rows, "", 1), "三段蓄力", 183)
        rows[0]["character"] = "爱德"
        self.assertNotEqual(first, face(weekly("2026-W29", rows, "", 1), "三段蓄力", 183))

    def test_C282_roster_full_page_and_unusual_names_fit_the_upload_limit(self):
        from src.messaging import MAX_IMAGE
        from test_chart_layout import Layout, Probe

        entries = board(50)
        for i, entry in enumerate(entries):
            entry["character"] = NAMES[i % len(NAMES)]
            entry["nickname"] = "练习生" + str(i + 1) if i < 33 else "非常长的混合昵称・StreetFighter" * 9
        page = weekly("2026-W29", entries, "本周资料尚未齐全", 1)
        Layout().validate(Probe(page))
        content = asyncio.run(render_weekly("2026-W29", "fake", entries, "本周资料尚未齐全", memory=True))
        self.assertLessEqual(len(content), MAX_IMAGE)
        with Image.open(BytesIO(content)) as img:
            self.assertEqual(img.width, 1440)
            self.assertLessEqual(img.height, 8192)
        if os.getenv("TEST_EVIDENCE"):
            folder = Path(os.environ["TEST_EVIDENCE"]) / "C282" / os.environ["TEST_BATCH"]
            folder.mkdir(exist_ok=True, parents=True)
            (folder / "roster.png").write_bytes(content)

    def test_C283_partial_data_and_mirror_matches_do_not_change_identity(self):
        from test_chart_layout import Probe

        data = player()
        no_main = header(card(data, []))
        data.overall_matchups = [MatchupStat("爱德", 3, 5)]
        self.assertEqual(fingerprint(no_main), fingerprint(header(card(data, []))))
        data.overall_matchups = [MatchupStat("春丽", 4, 8)]
        duel = Probe(card(data, data.characters))
        self.assertGreaterEqual(duel.labels.count("春丽"), 4)
        entries = board(3)
        entries[0]["character"] = "未知"
        entries[1]["character"] = ""
        probe = Probe(weekly("2026-W29", entries, "", 1))
        numbers = [text for text, box in zip(probe.labels, probe.boxes) if box[1] < HEIGHT and text.isdigit()]
        self.assertEqual(numbers, ["03"])
        for row in entries:
            row["character"] = "隆"
        probe = Probe(weekly("2026-W29", entries, "", 1))
        self.assertEqual([label for label in probe.labels if label.isdigit()][:3], ["01", "02", "03"])

    def test_C284_selection_art_and_single_file_recovery(self):
        from src.charts import artwork

        data = player()
        portraits = set()
        for name, slug in zip(NAMES, SLUGS):
            data.characters[0].name = name
            picture = header(card(data, data.characters))
            with Image.open(ASSETS / "characters" / (slug + ".png")) as src:
                scale = (396 - 6) / 340
                pane = src.convert("RGBA").resize(
                    (round(575 * scale), round(625 * scale)), Image.Resampling.LANCZOS
                )
            start = 729 - round(pane.width * 235 / 575)
            region = (275, 58, 480, 260)
            seen = picture.crop((start + region[0], region[1], start + region[2], region[3]))
            expected = pane.crop(region)
            # Translucent halftone dots intentionally blend with the stage behind them.
            opaque = expected.getchannel("A").point(lambda a: 255 if a == 255 else 0)
            self.assertGreater(opaque.histogram()[255], 0.97 * expected.width * expected.height)
            diff = ImageChops.difference(seen, expected.convert("RGB"))
            self.assertIsNone(ImageChops.multiply(diff, opaque.convert("RGB")).getbbox(), name)
            portraits.add(fingerprint(picture, 763, 925))
        self.assertEqual(len(portraits), len(SLUGS))

        data = player()
        with tempfile.TemporaryDirectory() as work, patch.object(artwork, "ASSETS", Path(work)):
            folder = Path(work) / "characters"
            folder.mkdir()
            (folder / "chunli.jpg").write_bytes(b"broken")
            (folder / "chunli.png").write_bytes((ASSETS / "characters/chunli.png").read_bytes())
            same = header(dashboard(data))
            self.assertIsNone(same.crop((900, 30, 1090, 245)).getcolors(1000))
            self.assertIsNotNone(same.crop((0, 0, 500, 20)).getcolors(2))

    def test_C285_manual_preflight_catches_missing_and_swapped_files(self):
        from src.charts import artwork
        from src.messaging import UserError

        renderer.check_assets()
        with tempfile.TemporaryDirectory() as work, patch.object(artwork, "ASSETS", Path(work)):
            folder = Path(work) / "characters"
            folder.mkdir()
            for file in ("stage.jpg", "SOURCES.csv"):
                shutil.copyfile(ASSETS / file, Path(work) / file)
            for slug in SLUGS:
                for suffix in (".jpg", ".png"):
                    shutil.copyfile(ASSETS / "characters" / (slug + suffix), folder / (slug + suffix))
            renderer.check_assets()
            shutil.copyfile(folder / "ken.png", folder / "ryu.png")
            with self.assertRaisesRegex(UserError, "ryu.png"):
                renderer.check_assets()
            (folder / "ryu.png").unlink()
            with self.assertRaisesRegex(UserError, "ryu.png"):
                renderer.check_assets()
            with patch.object(artwork, "check_assets", side_effect=AssertionError("preflight during render")):
                self.assertEqual(header(dashboard(player())).width, 1440)
