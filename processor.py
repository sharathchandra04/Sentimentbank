"""Processing: unprocessed comments in, phrases in the bank out.

For each unprocessed comment, in order, inside ONE LLMConversation (so
the master-prompt reminder lands on queries 1, 11, 21, ... across the
whole batch):

  1. ask the LLM (language + script + up to N funny phrases, as JSON)
  2. parse the JSON reply -- a bad reply marks that one comment failed
     with the reason and the batch carries on, it never crashes
  3. store each phrase in the bank (deduplicated) and link it to the
     comment; store the comment's language and script; mark it processed

Rank is clamped into 1..10 and tags are filtered to the fixed comedy
tag set, so one sloppy LLM reply cannot poison the bank's shape.
"""

import json
import logging

import db
import prompts
from conversation import LLMConversation

logger = logging.getLogger(__name__)


def parse_llm_json(reply_text):
    """Parse the LLM's JSON reply, tolerating code fences and chatter.

    Takes the text from the first { to the last } and parses that.
    Raises ValueError with a plain message when there is no JSON object.
    """
    if not reply_text:
        raise ValueError("LLM returned an empty reply")
    start = reply_text.find("{")
    end = reply_text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("LLM reply contained no JSON object")
    try:
        parsed = json.loads(reply_text[start:end + 1])
    except json.JSONDecodeError as error:
        raise ValueError(f"LLM reply was not valid JSON: {error}") from error
    if not isinstance(parsed, dict) or "phrases" not in parsed:
        raise ValueError("LLM JSON had no 'phrases' field")
    return parsed


def _clean_phrase(raw):
    """Validate and tidy one phrase dict from the LLM, or return None."""
    if not isinstance(raw, dict) or not (raw.get("phrase") or "").strip():
        return None
    try:
        rank = int(raw.get("rank") or 0)
    except (TypeError, ValueError):
        rank = 0
    rank = max(1, min(10, rank)) if rank else 1
    tags = [tag for tag in (raw.get("tags") or []) if tag in prompts.COMEDY_TAGS][:2]
    return {
        "phrase": raw["phrase"].strip(),
        "literal_meaning": (raw.get("literal_meaning") or "").strip(),
        "mock_meaning": (raw.get("mock_meaning") or "").strip(),
        "best_target": (raw.get("best_target") or "").strip(),
        "rank": rank,
        "tags": tags,
    }


def _join_field(value):
    """language/script come back as lists; store them comma-joined."""
    if isinstance(value, list):
        return ", ".join(str(item) for item in value)
    return str(value or "")


def process_comments(connection, conversation=None, max_phrases=prompts.DEFAULT_MAX_PHRASES,
                     limit=None, delay_seconds=None, rate_limit_retries=None,
                     rate_limit_backoff_seconds=None, source_id=None):
    """Process every unprocessed comment (or only one source's, when
    source_id is given). Returns a small report dict.

    The pacing arguments are passed to the conversation when one is
    created here; None means "use the conversation defaults"."""
    if conversation is None:
        pacing = {}
        if delay_seconds is not None:
            pacing["delay_seconds"] = delay_seconds
        if rate_limit_retries is not None:
            pacing["rate_limit_retries"] = rate_limit_retries
        if rate_limit_backoff_seconds is not None:
            pacing["rate_limit_backoff_seconds"] = rate_limit_backoff_seconds
        conversation = LLMConversation(max_phrases=max_phrases, **pacing)
    conversation.start()

    pending = db.unprocessed_comments(connection, limit=limit, source_id=source_id)
    logger.info("Processing %d comments", len(pending))
    report = {"comments": 0, "phrases_stored": 0, "failed": 0}
    for comment in pending:
        try:
            reply = conversation.extract(comment["text"])
            result = parse_llm_json(reply)
            stored = 0
            for raw_phrase in result.get("phrases") or []:
                cleaned = _clean_phrase(raw_phrase)
                if cleaned is None:
                    continue
                phrase_id = db.upsert_phrase(
                    connection,
                    cleaned["phrase"],
                    cleaned["literal_meaning"],
                    cleaned["mock_meaning"],
                    cleaned["best_target"],
                    cleaned["rank"],
                    cleaned["tags"],
                )
                db.link_comment_phrase(connection, comment["id"], phrase_id)
                stored += 1
            db.mark_comment_processed(
                connection, comment["id"],
                _join_field(result.get("language")), _join_field(result.get("script")),
            )
            report["comments"] += 1
            report["phrases_stored"] += stored
        except Exception as error:  # one bad comment must not kill the batch
            db.mark_comment_failed(connection, comment["id"], error)
            report["failed"] += 1
            logger.warning("Comment %d failed: %s", comment["id"], error)
    logger.info("Processing finished: %(comments)d processed, "
                "%(phrases_stored)d phrase links stored, %(failed)d failed", report)
    return report


def retry_failed_comments(connection, source_id=None, **kwargs):
    """The retry mechanism for failed comments -- no refetching, the
    comments are already in the database.

    Clears the stored error on every failed comment (all sources, or
    only one source's when source_id is given), which puts those
    comments back into the processing queue, then processes them.
    Accepts the same arguments as process_comments. Returns the
    process_comments report plus "reset": how many failed comments
    were put back into the queue."""
    reset = db.reset_failed_comments(connection, source_id=source_id)
    logger.info("Retry: %d failed comments back in the queue%s",
                reset, f" (source {source_id})" if source_id is not None else "")
    if reset == 0:
        return {"reset": 0, "comments": 0, "phrases_stored": 0, "failed": 0}
    report = process_comments(connection, source_id=source_id, **kwargs)
    report["reset"] = reset
    return report
