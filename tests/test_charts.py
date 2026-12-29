"""SF6 · synthetic rendering, storage life cycle and image-size limits."""

import asyncio
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
from samples import board, player

from src.buckler.models import PlayerData
from src.charts import output_path
from src.charts.card_renderer import render_card
from src.charts.dashboard_renderer import render
from src.charts.weekly_renderer import render_weekly


class Charts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.folder = Path(self.work.name) / "charts"
        change = patch.object(output_path, "CHART_OUTPUT_DIR", self.folder)
        change.start()
        self.addCleanup(change.stop)

    async def verify(self, path, example=None):
        await asyncio.get_running_loop().run_in_executor(None, self._verify_png, path, example)

    def _verify_png(self, path, example):
        self.assertEqual(path.parent, self.folder)
        self.assertLessEqual(path.stat().st_size, 4 * 1024 * 1024)
        with Image.open(path) as img:
            self.assertEqual(img.format, "PNG")
            self.assertEqual(img.width, 1440)
            self.assertGreater(img.height, 400)
            self.assertLess(img.height, 8192)
            self.assertEqual(img.mode, "RGB")
            img.load()
            self.assertIsNone(img.crop((0, 0, 1440, 300)).getcolors(maxcolors=3000))
            if example and os.getenv("TEST_EVIDENCE"):
                out = (
                    Path(os.environ["TEST_EVIDENCE"])
                    / self._testMethodName.split("_")[1]
                    / os.environ["TEST_BATCH"]
                )
                out.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(path, out / (example + ".png"))
                img.resize((390, round(390 * img.height / img.width)), Image.Resampling.LANCZOS).save(
                    out / (example + "-390.png")
                )

    async def test_C091_dashboard_with_chinese_platform_recent_duel_and_time(self):
        path = await render(player())
        self.assertRegex(path.name, r"^dashboard-\d{8}-\d\d-\d\d\.png$")
        await self.verify(path, "dashboard")

    async def test_C092_card_with_streaks_comparisons_and_low_samples(self):
        data = player()
        await self.verify(await render_card(data, data.characters), "card")

    async def test_C093_weekly_change_rank_unit_and_first_entry(self):
        await self.verify(await render_weekly("2026-W29", "private-group", board(), note=""), "weekly")

    async def test_C094_empty_and_long_mixed_names(self):
        data = PlayerData(
            username="测试\x00\n名字 A/R \u202e英文" * 300, player_id="1000000002", note="部分资料暂缺"
        )
        await self.verify(await render(data), "sparse")
        await self.verify(await render_card(data, []), "empty")
        await self.verify(await render_weekly("2026-W29", "x", [], note="刷新尚未完成"), "empty-weekly")

    async def test_C095_images_are_unique_and_loop_stays_responsive(self):
        calls = asyncio.gather(*(render_weekly("2026-W29", "g", board(i + 1)) for i in range(4)))
        ticks = 0
        while not calls.done():
            ticks += 1
            await asyncio.sleep(0.01)
        paths = await calls
        self.assertEqual(len(set(paths)), 4)
        self.assertEqual(len(set(p.read_bytes() for p in paths)), 4)
        self.assertGreater(ticks, 3)
        self.assertEqual(set(self.folder.iterdir()), set(paths))

    async def test_C096_custom_names_restricted_to_png_in_chart_folder(self):
        for name in ("../bad.png", "n.txt", "dir/b.png", r"C:\bad.png", "a.png:alternate.png", "/bad.png"):
            with self.assertRaises(ValueError):
                await render(player(), output_filename=name)
        path = await render(player(), "自定义.png")
        self.assertEqual(path.name, "自定义.png")
        await self.verify(path)

    async def test_C097_save_failure_keeps_existing_png_and_cleans_staging(self):
        self.folder.mkdir()
        current = self.folder / "keep.png"
        current.write_bytes(b"keep")
        with patch.object(Image.Image, "save", side_effect=OSError("disk full")):
            for name in ("keep.png", None):
                with self.assertRaises(OSError):
                    await render(player(), name)
        self.assertEqual(list(self.folder.iterdir()), [current])
        self.assertEqual(current.read_bytes(), b"keep")

    async def test_C098_many_players_and_refresh_note(self):
        await self.verify(
            await render_weekly("2026-W29", "x", board(48), note="未完成刷新 · 显示本周上次快照"), "large"
        )

    async def test_C099_render_cancelled_in_progress_removes_reserved_file(self):
        import threading

        saving = threading.Event()
        release = threading.Event()
        original = Image.Image.save

        def slow_save(im, *args, **kwargs):
            saving.set()
            release.wait(timeout=3)
            return original(im, *args, **kwargs)

        with patch.object(Image.Image, "save", slow_save):
            future = asyncio.create_task(render(player()))
            self.assertTrue(await asyncio.get_running_loop().run_in_executor(None, saving.wait, 4))
            future.cancel()
            release.set()
            with self.assertRaises(asyncio.CancelledError):
                await future
            self.assertEqual(list(self.folder.iterdir()), [])
