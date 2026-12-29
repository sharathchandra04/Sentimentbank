"""Offline tests for logging_setup: all levels reach the file, and the
rolling handler archives old logs. Run with:
    python -m unittest test_logging_setup -v
"""

import logging
import tempfile
import unittest
from pathlib import Path

import logging_setup


def make_config(folder, **overrides):
    settings = {"level": "DEBUG", "file": str(Path(folder) / "test.log"),
                "max_bytes": 1000000, "backup_count": 3}
    settings.update(overrides)
    return {"logging": settings}


class LoggingSetupTests(unittest.TestCase):
    def tearDown(self):
        # Leave the root logger clean for other test modules.
        root = logging.getLogger()
        for handler in root.handlers[:]:
            handler.close()
            root.removeHandler(handler)
        logging_setup._configured = False

    def test_all_levels_are_written_to_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            logging_setup.setup_logging(make_config(folder), force=True)
            log = logging.getLogger("test.levels")
            log.debug("a debug line")
            log.info("an info line")
            log.warning("a warning line")
            log.error("an error line")
            for handler in logging.getLogger().handlers:
                handler.flush()
            content = (Path(folder) / "test.log").read_text(encoding="utf-8")
            for expected in ("DEBUG", "a debug line", "INFO", "an info line",
                             "WARNING", "a warning line", "ERROR", "an error line"):
                self.assertIn(expected, content)

    def test_level_setting_filters_lower_levels(self):
        with tempfile.TemporaryDirectory() as folder:
            logging_setup.setup_logging(make_config(folder, level="WARNING"), force=True)
            log = logging.getLogger("test.filter")
            log.info("should not be kept")
            log.error("should be kept")
            for handler in logging.getLogger().handlers:
                handler.flush()
            content = (Path(folder) / "test.log").read_text(encoding="utf-8")
            self.assertNotIn("should not be kept", content)
            self.assertIn("should be kept", content)

    def test_rolling_archives_old_logs(self):
        with tempfile.TemporaryDirectory() as folder:
            logging_setup.setup_logging(
                make_config(folder, max_bytes=300, backup_count=2), force=True)
            log = logging.getLogger("test.rolling")
            for number in range(60):
                log.info("rolling line %02d with some extra text to fill the file", number)
            for handler in logging.getLogger().handlers:
                handler.flush()
            names = sorted(p.name for p in Path(folder).glob("test.log*"))
            self.assertIn("test.log.1", names)          # an archive exists
            self.assertLessEqual(len(names), 3)          # current + 2 archives max


if __name__ == "__main__":
    unittest.main()
