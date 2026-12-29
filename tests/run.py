"""Run SF6 regression cases with synthetic inputs in an isolated temporary directory."""

import argparse
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

CASES = Path(__file__).resolve().parent
REPO = CASES.parent


def local_only(event, args):
    if event == "socket.connect" and args[1][0] not in ("127.0.0.1", "::1"):
        raise AssertionError("Offline test attempted a non-loopback connection")


class LoopErrors(logging.Handler):
    """Count abandoned asyncio exceptions without printing their contents."""

    def __init__(self):
        super().__init__(logging.ERROR)
        self.total = 0

    def emit(self, record):
        self.total += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-k", default="", help="Comma-separated case numbers or name fragments")
    args = parser.parse_args()
    for key in list(os.environ):
        if key.startswith(("QQBOT_", "ONEBOT_", "SF6_", "BUCKLER_", "AI_")) or key in (
            "TEST_EVIDENCE", "TEST_BATCH"
        ):
            del os.environ[key]
    sys.path.insert(0, str(REPO))
    sys.addaudithook(local_only)

    with tempfile.TemporaryDirectory(prefix="sf6-test-") as folder:
        work = Path(folder).resolve()
        tempfile.tempdir = str(work)
        os.environ.update(
            SF6_ENV_FILE="", SF6_DATA_DIR=str(work), TEMP=str(work), TMP=str(work), TMPDIR=str(work)
        )
        import dotenv

        with patch.object(dotenv, "dotenv_values", side_effect=AssertionError("Unexpected env file")):
            from src import config
        config.DATA_DIR = work
        config.DATABASE_PATH = str(work / "sf6bot2.db")
        config.CHART_OUTPUT_DIR = work / "charts"
        config.CHART_OUTPUT_DIR.mkdir(exist_ok=True)

        loader = unittest.TestLoader()
        if args.k:
            loader.testNamePatterns = ["*" + k.strip() + "*" for k in args.k.split(",") if k.strip()]
        suite = loader.discover(str(CASES), pattern="test_*.py")
        if not suite.countTestCases():
            parser.error("No cases selected")

        errors = LoopErrors()
        logger = logging.getLogger("asyncio")
        logger.addHandler(errors)
        try:
            result = unittest.TextTestRunner(verbosity=2, warnings="default").run(suite)
        finally:
            logger.removeHandler(errors)
        if errors.total:
            print("Unhandled asyncio errors:", errors.total, file=sys.stderr)
        return int(not result.wasSuccessful() or errors.total > 0)


if __name__ == "__main__":
    sys.exit(main())
