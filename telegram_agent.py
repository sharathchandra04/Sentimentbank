"""Telegram agent: poll a bot, take YouTube links, run the pipeline.

Run it in the foreground and leave it running:

    python telegram_agent.py
    (stop with Ctrl+C)

It long-polls your Telegram bot. A message in the format

    codeac10 <youtube-link>

starts the work: the link is extracted, added as a source, its comments
are fetched from YouTube, processed by the LLM, and the agent replies
in the same chat with a summary (comments pulled, comments processed,
phrases in the bank, top phrases). Any other message gets a short reply
showing the expected format.

Settings are in app_config.yaml under "telegram":
  bot_token        from BotFather (dummy value = agent will not start)
  allowed_chat_id  if set, only this chat is obeyed. Recommended.
  trigger          the trigger word, "codeac10" by default.

The last seen update id is kept in telegram_state.json (git-ignored), so
restarting the agent does not reprocess old messages.
Only the Python standard library plus PyYAML are used.
"""

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import app_config
import db
import processor
import youtube

BASE_DIR = Path(__file__).resolve().parent
STATE_FILE = BASE_DIR / "telegram_state.json"
API_BASE = "https://api.telegram.org/bot{token}/{method}"

DEFAULT_TRIGGER = "codeac10"


# --------------------------------------------------------------------------
# Message parsing:  "codeac10 <link>"  ->  the link, anything else -> None
# --------------------------------------------------------------------------

def parse_command(text, trigger=DEFAULT_TRIGGER):
    """Extract the link from a trigger message, or return None.

    Accepts the trigger as the first word, case-insensitive, followed by
    exactly one link. A link pasted with text after it is not accepted --
    the format is strict on purpose, so random chat messages never start
    work by accident.
    """
    if not text:
        return None
    match = re.match(rf"^\s*{re.escape(trigger)}\s+(\S+)\s*$", text.strip(), re.IGNORECASE)
    if not match:
        return None
    return match.group(1)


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

    report = processor.process_comments(
        connection, max_phrases=config["processing"]["max_phrases_per_comment"])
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


def handle_message(text, chat_id, config, connection, runner=run_pipeline_for_link):
    """Decide the reply for one incoming message. Returns the reply text,
    or None when the message must be ignored (wrong chat)."""
    allowed = str(config["telegram"].get("allowed_chat_id") or "").strip()
    if allowed and str(chat_id) != allowed:
        return None
    trigger = config["telegram"].get("trigger") or DEFAULT_TRIGGER
    link = parse_command(text, trigger)
    if link is None:
        return (f"Send me a link in this format:\n{trigger} <youtube-link>\n"
                "and I will pull its comments and build the phrase bank.")
    try:
        result = runner(connection, config, link)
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
                continue
            print(f"Chat {chat_id}: {text[:80]!r}")
            try:
                send_message(token, chat_id, reply)
            except Exception as error:
                print(f"Could not send reply: {error}")


if __name__ == "__main__":
    try:
        poll_forever()
    except KeyboardInterrupt:
        print("\nTelegram agent stopped.")
    except ValueError as error:
        print(error)
