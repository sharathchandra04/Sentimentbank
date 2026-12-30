"""Sentimentbank -- the command-line application. No UI, no web server.

    python app.py add-source <youtube-link>   store a Short / video link
    python app.py sources                     list stored sources
    python app.py fetch                       pull comments for queued sources
    python app.py import-comments <id> <file> add comments from a text file
                                              (one comment per line; for
                                              testing without a YouTube key)
    python app.py process                     run the LLM on new comments
    python app.py run                         fetch, then process
    python app.py retry-failed [--source ID]  clear errors on failed comments and process them again
                                              (no refetching; --source limits it to one video)
    python app.py phrases [--sort rank|newest|az]
    python app.py phrase <id>                 a phrase, its comments, sources
    python app.py source <id>                 a source, its comments, phrases
    python app.py stats
    python app.py backup                      upload the database to Google Drive

Sources are YouTube Shorts / videos for now. Instagram comes later.
Settings live in app_config.yaml; the LLM choice lives in llm_config.yaml.
"""

import argparse
import logging
import sys
from pathlib import Path

import app_config
import db
import drive_backup
import logging_setup
import processor
import youtube

logger = logging.getLogger(__name__)


def connect(args):
    config = app_config.load_app_config()
    path = args.db or app_config.database_path(config)
    return db.connect(path), config


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def cmd_add_source(args):
    connection, _config = connect(args)
    platform = youtube.detect_platform(args.url)
    if platform is None:
        print("That is not a YouTube link I can read. For now, sources must be "
              "YouTube Shorts or YouTube videos (Instagram comes later).")
        return 1
    source = db.add_source(connection, args.url, platform, youtube.parse_video_id(args.url))
    print(f"Source #{source['id']}: {source['url']} (video {source['video_id']}, status {source['status']})")
    return 0


def cmd_sources(args):
    connection, _config = connect(args)
    sources = db.list_sources(connection)
    if not sources:
        print("No sources yet. Add one:  python app.py add-source <youtube-link>")
        return 0
    for source in sources:
        title = f" -- {source['title']}" if source["title"] else ""
        print(f"#{source['id']} [{source['status']}] {source['url']}{title}")
        if source["error"]:
            print(f"    error: {source['error']}")
    return 0


def fetch_source(connection, source, config):
    """Fetch one source's comments into the comments table."""
    api_key = app_config.youtube_api_key(config)
    db.set_source_status(connection, source["id"], "fetching")
    try:
        title = youtube.fetch_video_title(source["video_id"], api_key)
        comments = youtube.fetch_comments(
            source["video_id"], api_key,
            order=config["youtube"]["order"],
            max_comments=config["youtube"]["max_comments_per_source"],
        )
    except Exception as error:
        db.set_source_status(connection, source["id"], "failed", error=str(error))
        print(f"#{source['id']}: FAILED -- {error}")
        return 0
    added = 0
    for comment in comments:
        if db.add_comment(connection, source["id"], comment["platform_comment_id"],
                          comment["author"], comment["text"],
                          comment["like_count"], comment["published_at"]):
            added += 1
    db.set_source_status(connection, source["id"], "fetched", title=title)
    print(f"#{source['id']}: {title} -- {len(comments)} comments pulled, {added} new")
    return added


def cmd_fetch(args):
    connection, config = connect(args)
    queued = db.sources_with_status(connection, "queued")
    if not queued:
        print("No queued sources to fetch.")
        return 0
    try:
        app_config.youtube_api_key(config)
    except ValueError as error:
        print(error)
        return 1
    for source in queued:
        fetch_source(connection, source, config)
    return 0


def cmd_import_comments(args):
    connection, _config = connect(args)
    source = db.get_source(connection, args.source_id)
    if source is None:
        print(f"No source with id {args.source_id}.")
        return 1
    lines = [line.strip() for line in Path(args.file).read_text(encoding="utf-8").splitlines()]
    added = 0
    for number, text in enumerate((line for line in lines if line), start=1):
        if db.add_comment(connection, source["id"], f"import-{args.source_id}-{number}",
                          None, text):
            added += 1
    db.set_source_status(connection, source["id"], "fetched", title=source["title"])
    print(f"Imported {added} new comments into source #{source['id']}.")
    return 0


def pacing_kwargs(config):
    """Rate-limit pacing for processing, from app_config.yaml."""
    processing = config["processing"]
    return {
        "delay_seconds": processing.get("delay_seconds_between_calls", 3),
        "rate_limit_retries": processing.get("rate_limit_retries", 3),
        "rate_limit_backoff_seconds": processing.get("rate_limit_backoff_seconds", 20),
    }


def cmd_process(args):
    connection, config = connect(args)
    report = processor.process_comments(
        connection,
        max_phrases=config["processing"]["max_phrases_per_comment"],
        limit=args.limit,
        **pacing_kwargs(config),
    )
    print(f"Processed {report['comments']} comments, "
          f"stored {report['phrases_stored']} phrase links, "
          f"{report['failed']} failed.")
    return 0


def cmd_retry_failed(args):
    connection, config = connect(args)
    scope = f" for source #{args.source}" if args.source else ""
    report = processor.retry_failed_comments(
        connection,
        source_id=args.source,
        max_phrases=config["processing"]["max_phrases_per_comment"],
        limit=args.limit,
        **pacing_kwargs(config),
    )
    print(f"Reset {report['reset']} failed comments{scope}; "
          f"processed {report['comments']}, "
          f"stored {report['phrases_stored']} phrase links, "
          f"{report['failed']} failed.")
    return 0


def cmd_run(args):
    fetch_args = argparse.Namespace(db=args.db)
    code = cmd_fetch(fetch_args)
    if code != 0:
        return code
    return cmd_process(args)


def cmd_phrases(args):
    connection, _config = connect(args)
    phrases = db.list_phrases(connection, sort=args.sort)
    if not phrases:
        print("The phrase bank is empty. Fetch and process some comments first.")
        return 0
    for phrase in phrases:
        tags = ", ".join(phrase["tags"])
        print(f"#{phrase['id']} [rank {phrase['rank']}] {phrase['phrase']} "
              f"({tags}) -- used {phrase['use_count']}x")
    return 0


def cmd_phrase(args):
    connection, _config = connect(args)
    detail = db.phrase_detail(connection, args.id)
    if detail is None:
        print(f"No phrase with id {args.id}.")
        return 1
    phrase = detail["phrase"]
    print(f"{phrase['phrase']}  (rank {phrase['rank']}, tags: {', '.join(phrase['tags'])})")
    print(f"  literal: {phrase['literal_meaning']}")
    print(f"  mock:    {phrase['mock_meaning']}")
    print(f"  target:  {phrase['best_target']}")
    print(f"  from {len(detail['comments'])} comment(s):")
    for comment in detail["comments"]:
        print(f"    - \"{comment['text']}\"  [{comment['source_title'] or comment['source_url']}]")
    return 0


def cmd_source(args):
    connection, _config = connect(args)
    detail = db.source_detail(connection, args.id)
    if detail is None:
        print(f"No source with id {args.id}.")
        return 1
    source = detail["source"]
    print(f"#{source['id']} {source['title'] or source['url']} [{source['status']}]")
    print(f"  {source['url']}")
    print(f"Comments ({len(detail['comments'])}):")
    for comment in detail["comments"]:
        mark = "processed" if comment["processed"] else "pending"
        print(f"  #{comment['id']} [{mark}] {comment['text']}")
    print(f"Phrases ({len(detail['phrases'])}):")
    for phrase in detail["phrases"]:
        print(f"  #{phrase['id']} [rank {phrase['rank']}] {phrase['phrase']}")
    return 0


def cmd_backup(args):
    _connection, config = connect(args)
    try:
        result = drive_backup.backup_database(
            config, db_path=args.db or app_config.database_path(config))
    except Exception as error:
        print(f"Backup failed: {error}")
        return 1
    print(f"Backed up to Google Drive folder '{result['folder_name']}' as {result['name']} "
          f"({result['size_bytes']} bytes).")
    if result.get("web_view_link"):
        print(result["web_view_link"])
    return 0


def cmd_stats(args):
    connection, _config = connect(args)
    values = db.stats(connection)
    for name, value in values.items():
        print(f"{name}: {value}")
    return 0


# --------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description="Sentimentbank (no UI -- CLI + SQLite)")
    parser.add_argument("--db", help="use a different SQLite file than app_config.yaml says")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("add-source"); p.add_argument("url"); p.set_defaults(func=cmd_add_source)
    p = sub.add_parser("sources"); p.set_defaults(func=cmd_sources)
    p = sub.add_parser("fetch"); p.set_defaults(func=cmd_fetch)
    p = sub.add_parser("import-comments"); p.add_argument("source_id", type=int); p.add_argument("file"); p.set_defaults(func=cmd_import_comments)
    p = sub.add_parser("process"); p.add_argument("--limit", type=int); p.set_defaults(func=cmd_process)
    p = sub.add_parser("run"); p.add_argument("--limit", type=int); p.set_defaults(func=cmd_run)
    p = sub.add_parser("retry-failed"); p.add_argument("--limit", type=int); p.add_argument("--source", type=int, help="only this source's failed comments"); p.set_defaults(func=cmd_retry_failed)
    p = sub.add_parser("phrases"); p.add_argument("--sort", default="rank", choices=["rank", "newest", "az"]); p.set_defaults(func=cmd_phrases)
    p = sub.add_parser("phrase"); p.add_argument("id", type=int); p.set_defaults(func=cmd_phrase)
    p = sub.add_parser("source"); p.add_argument("id", type=int); p.set_defaults(func=cmd_source)
    p = sub.add_parser("stats"); p.set_defaults(func=cmd_stats)
    p = sub.add_parser("backup"); p.set_defaults(func=cmd_backup)

    args = parser.parse_args(argv)
    logging_setup.setup_logging()
    logger.info("Command: %s", args.command)
    result = args.func(args)
    logger.info("Done: %s (exit %s)", args.command, result)
    return result


if __name__ == "__main__":
    sys.exit(main())
