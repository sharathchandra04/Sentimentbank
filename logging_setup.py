"""Logging for the whole project: console AND a rolling log file.

One setup function, called once by app.py and telegram_agent.py:

    import logging_setup
    logging_setup.setup_logging(config)

After that, every module just does the standard thing:

    import logging
    logger = logging.getLogger(__name__)
    logger.info("...")      # and .debug / .warning / .error

Levels: all of them are recorded -- DEBUG, INFO, WARNING, ERROR --
subject to the configured level (default INFO; set level: DEBUG in
app_config.yaml to also keep the DEBUG lines).

Destinations:
- the console (so the terminal still shows what is happening), and
- a log FILE (default sentimentbank.log in the project folder).

Rolling / archiving: the file handler is a RotatingFileHandler. When
the active log reaches logging.max_bytes (default 1 MB), it is rolled:
sentimentbank.log becomes sentimentbank.log.1, the old .1 becomes .2,
and so on, keeping logging.backup_count archives (default 5). The
oldest archive beyond that count is deleted. So the logs folder always
holds the current log plus a bounded set of archived old logs.

API keys and tokens are never logged -- only model names, counts,
statuses and error messages.
"""

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

import app_config

BASE_DIR = Path(__file__).resolve().parent

FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_configured = False


def setup_logging(config=None, force=False):
    """Configure the root logger with a console handler and a rolling
    file handler. Safe to call more than once (later calls are no-ops
    unless force=True). Returns the root logger."""
    global _configured
    if _configured and not force:
        return logging.getLogger()
    if config is None:
        config = app_config.load_app_config()
    settings = config.get("logging", {})

    level_name = str(settings.get("level", "INFO")).upper()
    level = getattr(logging, level_name, logging.INFO)

    log_path = Path(settings.get("file", "sentimentbank.log"))
    if not log_path.is_absolute():
        log_path = BASE_DIR / log_path
    log_path.parent.mkdir(parents=True, exist_ok=True)

    formatter = logging.Formatter(FORMAT, datefmt=DATE_FORMAT)

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=int(settings.get("max_bytes", 1_000_000)),
        backupCount=int(settings.get("backup_count", 5)),
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(file_handler)
    root.addHandler(console_handler)
    root.setLevel(level)

    _configured = True
    root.debug("Logging ready: level=%s file=%s", level_name, log_path)
    return root
