"""Telegram agent: poll a bot, take YouTube links, run the pipeline.

Run it in the foreground and leave it running:

    python telegram_agent.py
    (stop with Ctrl+C)

It long-polls your Telegram bot. Commands (the trigger word is
configurable, "codeac10" by default):

    codeac10 <youtube-link>          process this video / Short
    codeac10 --link <youtube-link>   same, with the --link flag
    codeac10 --retry-failed [id]     retry failed comments (all, or one source's)
    codeac10 --backup database       upload the database to Google Drive

A link command starts the work: the link is extracted, added as a
source, its comments are fetched from YouTube, processed by the LLM,
and the agent replies in the same chat with a summary (comments pulled,
comments processed, phrases in the bank, top phrases). The backup
command uploads a timestamped copy of the SQLite database to the Drive
folder named in app_config.yaml (see drive_backup.py) and replies with
the Drive link. Any other message gets a short reply showing the
expected formats.

Settings are in app_config.yaml under "telegram":
  bot_token        from BotFather (dummy value = agent will not start)
  allowed_chat_id  required before any command runs: only this chat is
                   obeyed. Until it is set, the agent runs nothing and
                   replies with the sender's own chat id so the owner
                   can fill it in (first-message setup).
  trigger          the trigger word, "codeac10" by default.

The last seen update id is kept in telegram_state.json (git-ignored), so
restarting the agent does not reprocess old messages.
Only the Python standard library plus PyYAML are used.
"""

import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import app_config
import db
import drive_backup
import logging_setup
import processor

logger = logging.getLogger(__name__)
import youtube

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "telegram_state.json"
API_BASE = "https://api.telegram.org/bot{token}/{method}"

DEFAULT_TRIGGER = "codeac10"


# --------------------------------------------------------------------------
# Message parsing:
#   "codeac10 <link>"              -> ("link", link)
#   "codeac10 --link <link>"       -> ("link", link)
#   "codeac10 --backup database"   -> ("backup", None)
#   "codeac10 --retry-failed"      -> ("retry", None)   all failed comments
#   "codeac10 --retry-failed 2"    -> ("retry", 2)      source 2's only
#   anything else                  -> None
# --------------------------------------------------------------------------

def parse_command(text, trigger=DEFAULT_TRIGGER):
    """Parse a trigger message into (action, value), or return None.

    The trigger must be the first word (case-insensitive) and the rest
    must match one command shape exactly -- strict on purpose, so random
    chat messages never start work by accident.
    """
    if not text:
        return None
    parts = text.strip().split()
    if len(parts) < 2 or parts[0].lower() != trigger.lower():
        return None
    rest = parts[1:]
    if len(rest) == 1 and not rest[0].startswith("--"):
        return ("link", rest[0])
    if len(rest) == 2 and rest[0].lower() == "--link":
        return ("link", rest[1])
    if rest[0].lower() == "--backup" and (
            len(rest) == 1 or (len(rest) == 2 and rest[1].lower() == "database")):
        return ("backup", None)
    if rest[0].lower() == "--retry-failed":
        if len(rest) == 1:
            return ("retry", None)
        if len(rest) == 2 and rest[1].isdigit():
            return ("retry", int(rest[1]))
    return None


def help_text(trigger=DEFAULT_TRIGGER):
    return (
        "Commands:\n"
        f"{trigger} <youtube-link>\n"
        f"{trigger} --link <youtube-link>\n"
        f"{trigger} --retry-failed [source-id]   (retry failed comments; no refetching)\n"
        f"{trigger} --backup database   (uploads the database to Google Drive)"
    )


# --------------------------------------------------------------------------
# Small Telegram API helpers (long polling)
# --------------------------------------------------------------------------

def telegram_call(token, method, params=None, timeout=60):
    url = API_BASE.format(token=token, method=method)
    data = urllib.parse.urlencode(params or {}).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Telegram API error (HTTP {error.code}): {detail}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"Could not reach Telegram ({error.reason})") from error
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API said not ok: {result.get('description')}")
    return result["result"]


def send_message(token, chat_id, text):
    # Telegram caps a message at 4096 characters; keep summaries well under.
    return telegram_call(token, "sendMessage", {"chat_id": chat_id, "text": text[:4000]})


def get_updates(token, offset, timeout_seconds=30):
    return telegram_call(
        token, "getUpdates",
        {"offset": offset, "timeout": timeout_seconds, "allowed_updates": '["message"]'},
        timeout=timeout_seconds + 15,
    )


# --------------------------------------------------------------------------
# The work: link -> source -> fetch -> process -> summary text
# --------------------------------------------------------------------------

def run_pipeline_for_link(connection, config, url):
    """Add the source, fetch its comments, process them. Returns a dict
    with everything the summary needs. Raises on a bad link."""
    if youtube.detect_platform(url) is None:
        raise ValueError("That is not a YouTube link I can read. Send a YouTube "
                         "Shorts or YouTube video link (Instagram comes later).")
    source = db.add_source(connection, url, "youtube", youtube.parse_video_id(url))

    api_key = app_config.youtube_api_key(config)
    title = youtube.fetch_video_title(source["video_id"], api_key)
    comments = youtube.fetch_comments(
        source["video_id"], api_key,
        order=config["youtube"]["order"],
        max_comments=config["youtube"]["max_comments_per_source"],
    )
    added = 0
    for comment in comments:
        if db.add_comment(connection, source["id"], comment["platform_comment_id"],
                          comment["author"], comment["text"],
                          comment["like_count"], comment["published_at"]):
            added += 1
    db.set_source_status(connection, source["id"], "fetched", title=title)

    processing = config["processing"]
    report = processor.process_comments(
        connection, max_phrases=processing["max_phrases_per_comment"],
        delay_seconds=processing.get("delay_seconds_between_calls", 3),
        rate_limit_retries=processing.get("rate_limit_retries", 3),
        rate_limit_backoff_seconds=processing.get("rate_limit_backoff_seconds", 20))
    top = db.list_phrases(connection, sort="rank")[:5]
    values = db.stats(connection)
    return {
        "source_id": source["id"], "title": title, "url": url,
        "comments_pulled": len(comments), "comments_new": added,
        "processed": report["comments"], "failed": report["failed"],
        "phrases_total": values["phrases"], "top_phrases": top,
    }


def format_summary(result):
    lines = [
        f"Done: {result['title'] or result['url']}",
        f"Source #{result['source_id']} -- {result['comments_pulled']} comments pulled "
        f"({result['comments_new']} new), {result['processed']} processed, "
        f"{result['failed']} failed.",
        f"Phrase bank now holds {result['phrases_total']} phrases.",
    ]
    if result["top_phrases"]:
        lines.append("Top phrases:")
        for phrase in result["top_phrases"]:
            tags = ", ".join(phrase["tags"])
            lines.append(f"  [rank {phrase['rank']}] {phrase['phrase']} ({tags})")
    return "\n".join(lines)


def format_backup_summary(result):
    lines = [
        f"Database backed up to Google Drive folder '{result['folder_name']}' "
        f"as {result['name']} ({result['size_bytes']} bytes)."
    ]
    if result.get("web_view_link"):
        lines.append(result["web_view_link"])
    return "\n".join(lines)


def run_backup(config, db_path):
    return drive_backup.backup_database(config, db_path=db_path)


def run_retry_failed(connection, config, source_id=None):
    processing = config["processing"]
    return processor.retry_failed_comments(
        connection, source_id=source_id,
        max_phrases=processing["max_phrases_per_comment"],
        delay_seconds=processing.get("delay_seconds_between_calls", 3),
        rate_limit_retries=processing.get("rate_limit_retries", 3),
        rate_limit_backoff_seconds=processing.get("rate_limit_backoff_seconds", 20))


def format_retry_summary(result, source_id=None):
    scope = f" (source #{source_id})" if source_id is not None else ""
    if result["reset"] == 0:
        return f"No failed comments to retry{scope}."
    return (f"Retried{scope}: {result['reset']} failed comments back in the queue, "
            f"{result['comments']} processed, {result['phrases_stored']} phrase links "
            f"stored, {result['failed']} failed again.")


def handle_message(text, chat_id, config, connection, runner=run_pipeline_for_link,
                   backup_runner=run_backup, db_path=None, retry_runner=run_retry_failed):
    """Decide the reply for one incoming message. Returns the reply text,
    or None when the message must be ignored (wrong chat)."""
    allowed = str(config["telegram"].get("allowed_chat_id") or "").strip()
    if not allowed:
        # Secure default: with no allowed chat configured, ANYONE who
        # finds the bot could otherwise run commands -- including
        # --backup, whose reply carries the Drive link to the database.
        # Run nothing; tell the sender only their own chat id, which is
        # how the owner learns the value to put in app_config.yaml.
        return (
            "Not set up yet: no allowed_chat_id is configured, so I run "
            "no commands.\n"
            f"Your chat id is {chat_id}. If you are the owner, put it in "
            "app_config.yaml under telegram.allowed_chat_id, restart "
            "telegram_agent.py, and send the command again."
        )
    if str(chat_id) != allowed:
        return None
    trigger = config["telegram"].get("trigger") or DEFAULT_TRIGGER
    parsed = parse_command(text, trigger)
    if parsed is None:
        return help_text(trigger)
    action, value = parsed
    if action == "retry":
        try:
            return format_retry_summary(retry_runner(connection, config, value),
                                        source_id=value)
        except Exception as error:  # report the failure in chat, keep polling
            return f"Retry failed: {error}"
    if action == "backup":
        try:
            if db_path is None:
                db_path = app_config.database_path(config)
            return format_backup_summary(backup_runner(config, db_path))
        except Exception as error:  # report the failure in chat, keep polling
            return f"Backup failed: {error}"
    try:
        result = runner(connection, config, value)
        return format_summary(result)
    except Exception as error:  # report the failure in chat, keep polling
        return f"Could not process that link: {error}"


# --------------------------------------------------------------------------
# Poll loop
# --------------------------------------------------------------------------

def load_offset():
    if STATE_FILE.exists():
        try:
            return int(json.loads(STATE_FILE.read_text(encoding="utf-8"))["offset"])
        except (ValueError, KeyError, TypeError):
            return 0
    return 0


def save_offset(offset):
    STATE_FILE.write_text(json.dumps({"offset": offset}), encoding="utf-8")


def poll_forever():
    config = app_config.load_app_config()
    logging_setup.setup_logging(config)
    token = app_config.telegram_bot_token(config)  # raises clearly if dummy
    connection = db.connect(app_config.database_path(config))
    trigger = config["telegram"].get("trigger") or DEFAULT_TRIGGER
    me = telegram_call(token, "getMe")
    print(f"Telegram agent running as @{me.get('username')} -- trigger: '{trigger} <youtube-link>'")
    print("Leave this running. Stop with Ctrl+C.")
    offset = load_offset()
    while True:
        try:
            updates = get_updates(token, offset)
        except Exception as error:
            print(f"Poll error: {error} -- retrying in 5 seconds")
            logger.error("Poll error: %s", error)
            time.sleep(5)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            save_offset(offset)
            message = update.get("message") or {}
            text = message.get("text") or ""
            chat_id = (message.get("chat") or {}).get("id")
            if chat_id is None:
                continue
            reply = handle_message(text, chat_id, config, connection)
            if reply is None:
                print(f"Ignored message from chat {chat_id} (not the allowed chat).")
                logger.warning("Ignored message from chat %s (not the allowed chat)", chat_id)
                continue
            print(f"Chat {chat_id}: {text[:80]!r}")
            logger.info("Message from chat %s: %r", chat_id, text[:120])
            try:
                send_message(token, chat_id, reply)
            except Exception as error:
                print(f"Could not send reply: {error}")
                logger.error("Could not send reply to chat %s: %s", chat_id, error)


if __name__ == "__main__":
    try:
        poll_forever()
    except KeyboardInterrupt:
        print("\nTelegram agent stopped.")
    except ValueError as error:
        print(error)
