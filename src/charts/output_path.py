"""Allocate chart filenames using local generation time."""

from datetime import datetime

from src.config import CHART_OUTPUT_DIR


def new_chart_path(feature):
    CHART_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    stem = f"{feature}-{datetime.now():%Y%m%d-%H-%M}"
    index = 1
    while True:
        suffix = "" if index == 1 else f"-{index}"
        path = CHART_OUTPUT_DIR / f"{stem}{suffix}.png"
        try:
            # Reserve the name atomically so concurrent requests cannot overwrite it.
            path.touch(exist_ok=False)
            return path
        except FileExistsError:
            index += 1
