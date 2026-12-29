"""Read app_config.yaml -- the application's own settings.

Everything the app needs that is not an LLM model lives here:
the YouTube API key, how many comments to pull, how many phrases to
extract per comment, and where the SQLite database file is.

If app_config.yaml does not exist, the defaults below are used and the
YouTube key counts as missing (fetching then fails with a clear message).
"""

from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "app_config.yaml"

DUMMY_KEY = "dummy-api-key"

DEFAULTS = {
    "youtube": {
        "api_key": DUMMY_KEY,
        "order": "relevance",
        "max_comments_per_source": 30,
    },
    "processing": {
        "max_phrases_per_comment": 5,
        "delay_seconds_between_calls": 3,
        "rate_limit_retries": 3,
        "rate_limit_backoff_seconds": 20,
    },
    "backup": {
        "drive_folder_name": "Sentimentbank Backups",
        "credentials_file": "google_credentials.json",
        "token_file": "google_token.json",
    },
    "logging": {
        "level": "INFO",
        "file": "sentimentbank.log",
        "max_bytes": 1000000,
        "backup_count": 5,
    },
    "telegram": {
        "bot_token": "dummy-bot-token",
        "allowed_chat_id": "",
        "trigger": "codeac10",
    },
    "database": {
        "path": "sentimentbank.db",
    },
}


def load_app_config():
    """Return the app config dict, with defaults filling any gaps."""
    config = {section: dict(values) for section, values in DEFAULTS.items()}
    if CONFIG_FILE.exists():
        loaded = yaml.safe_load(CONFIG_FILE.read_text(encoding="utf-8")) or {}
        for section, values in loaded.items():
            if isinstance(values, dict):
                config.setdefault(section, {}).update(values)
    return config


def youtube_api_key(config=None):
    """Return the YouTube API key, or raise a clear error if it is dummy."""
    if config is None:
        config = load_app_config()
    key = (config["youtube"].get("api_key") or "").strip()
    if not key or key == DUMMY_KEY:
        raise ValueError(
            "No real YouTube API key. Open app_config.yaml and replace the "
            "youtube.api_key dummy value with your YouTube Data API v3 key."
        )
    return key


def backup_file_path(config, name):
    """Resolve a backup-related file name against the project folder."""
    path = Path(config["backup"][name])
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def telegram_bot_token(config=None):
    """Return the Telegram bot token, or raise a clear error if dummy."""
    if config is None:
        config = load_app_config()
    token = (config["telegram"].get("bot_token") or "").strip()
    if not token or token == "dummy-bot-token":
        raise ValueError(
            "No real Telegram bot token. Open app_config.yaml and replace "
            "the telegram.bot_token dummy value with the token from BotFather."
        )
    return token


def database_path(config=None):
    """Return the full path of the SQLite database file."""
    if config is None:
        config = load_app_config()
    path = Path(config["database"]["path"])
    if not path.is_absolute():
        path = BASE_DIR / path
    return str(path)
