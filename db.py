"""The SQLite storage layer. One file, four tables, nothing else.

    sources          a YouTube Short / video the user added (a "source")
    comments         the comments pulled from a source, stored raw.
                     A comment is exactly one sentence in Sentimentbank.
    phrases          the humour phrase bank, deduplicated: the same
                     phrase extracted from many comments is ONE row.
    comment_phrases  the link table: which phrases came from which
                     comment (many-to-many).

Open the .db file with any SQLite browser and you can see the whole
system. The query functions at the bottom (phrases_for_phrase,
comments_for_source, ...) are the same linked lookups the future UI
will use: phrase -> comments -> sources, and back again.
"""

import json
import sqlite3
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id         INTEGER PRIMARY KEY,
    url        TEXT NOT NULL UNIQUE,
    platform   TEXT NOT NULL,
    video_id   TEXT NOT NULL,
    title      TEXT,
    status     TEXT NOT NULL DEFAULT 'queued',
    error      TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS comments (
    id                  INTEGER PRIMARY KEY,
    source_id           INTEGER NOT NULL REFERENCES sources(id),
    platform_comment_id TEXT,
    author              TEXT,
    text                TEXT NOT NULL,
    like_count          INTEGER DEFAULT 0,
    published_at        TEXT,
    language            TEXT,
    script              TEXT,
    processed           INTEGER NOT NULL DEFAULT 0,
    process_error       TEXT,
    created_at          TEXT NOT NULL,
    UNIQUE (source_id, platform_comment_id)
);

CREATE TABLE IF NOT EXISTS phrases (
    id              INTEGER PRIMARY KEY,
    phrase          TEXT NOT NULL,
    normalized      TEXT NOT NULL UNIQUE,
    literal_meaning TEXT,
    mock_meaning    TEXT,
    best_target     TEXT,
    rank            INTEGER,
    tags            TEXT,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS comment_phrases (
    comment_id INTEGER NOT NULL REFERENCES comments(id),
    phrase_id  INTEGER NOT NULL REFERENCES phrases(id),
    PRIMARY KEY (comment_id, phrase_id)
);
"""


def now_text():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path):
    """Open the database file (creating it if needed) and ensure tables."""
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.executescript(SCHEMA)
    connection.commit()
    return connection


# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------

def add_source(connection, url, platform, video_id):
    """Add a source link. Adding the same URL twice returns the same row."""
    stamp = now_text()
    connection.execute(
        "INSERT OR IGNORE INTO sources (url, platform, video_id, status, created_at, updated_at)"
        " VALUES (?, ?, ?, 'queued', ?, ?)",
        (url, platform, video_id, stamp, stamp),
    )
    connection.commit()
    row = connection.execute("SELECT * FROM sources WHERE url = ?", (url,)).fetchone()
    return dict(row)


def get_source(connection, source_id):
    row = connection.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
    return dict(row) if row else None


def list_sources(connection):
    rows = connection.execute("SELECT * FROM sources ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def sources_with_status(connection, status):
    rows = connection.execute(
        "SELECT * FROM sources WHERE status = ? ORDER BY id", (status,)
    ).fetchall()
    return [dict(row) for row in rows]


def set_source_status(connection, source_id, status, error=None, title=None):
    connection.execute(
        "UPDATE sources SET status = ?, error = ?,"
        " title = COALESCE(?, title), updated_at = ? WHERE id = ?",
        (status, error, title, now_text(), source_id),
    )
    connection.commit()


# --------------------------------------------------------------------------
# Comments
# --------------------------------------------------------------------------

def add_comment(connection, source_id, platform_comment_id, author, text,
                like_count=0, published_at=None):
    """Store one raw comment exactly as received.

    Re-fetching a source never duplicates a comment: the same platform
    comment id for the same source is ignored. Returns True if a new
    comment was stored.
    """
    cursor = connection.execute(
        "INSERT OR IGNORE INTO comments"
        " (source_id, platform_comment_id, author, text, like_count, published_at, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (source_id, platform_comment_id, author, text, like_count, published_at, now_text()),
    )
    connection.commit()
    return cursor.rowcount == 1


def unprocessed_comments(connection, limit=None, source_id=None):
    sql = "SELECT * FROM comments WHERE processed = 0 AND process_error IS NULL"
    params = []
    if source_id is not None:
        sql += " AND source_id = ?"
        params.append(int(source_id))
    sql += " ORDER BY id"
    if limit:
        sql += f" LIMIT {int(limit)}"
    rows = connection.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def mark_comment_processed(connection, comment_id, language, script):
    connection.execute(
        "UPDATE comments SET processed = 1, process_error = NULL, language = ?, script = ?"
        " WHERE id = ?",
        (language, script, comment_id),
    )
    connection.commit()


def reset_failed_comments(connection, source_id=None):
    """Clear the error on failed comments so they become eligible for
    processing again -- all of them, or only one source's when
    source_id is given. Returns how many were reset. Used by the
    retry-failed paths after the cause of the failures is fixed."""
    sql = ("UPDATE comments SET process_error = NULL "
           "WHERE processed = 0 AND process_error IS NOT NULL")
    params = []
    if source_id is not None:
        sql += " AND source_id = ?"
        params.append(int(source_id))
    cursor = connection.execute(sql, params)
    connection.commit()
    return cursor.rowcount


def mark_comment_failed(connection, comment_id, error):
    connection.execute(
        "UPDATE comments SET process_error = ? WHERE id = ?",
        (str(error)[:500], comment_id),
    )
    connection.commit()


# --------------------------------------------------------------------------
# Phrases and their links to comments
# --------------------------------------------------------------------------

def normalize_phrase(text):
    """The dedupe key: trimmed, lowercased, single spaces."""
    return " ".join((text or "").strip().lower().split())


def upsert_phrase(connection, phrase, literal_meaning, mock_meaning,
                  best_target, rank, tags):
    """Insert a phrase if it is new and return its id.

    If the phrase already exists (same normalized text), the existing
    row is kept as it is -- the first stored meanings and rank win --
    and its id is returned.
    """
    normalized = normalize_phrase(phrase)
    connection.execute(
        "INSERT OR IGNORE INTO phrases"
        " (phrase, normalized, literal_meaning, mock_meaning, best_target, rank, tags, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (phrase.strip(), normalized, literal_meaning, mock_meaning,
         best_target, rank, json.dumps(tags or []), now_text()),
    )
    connection.commit()
    row = connection.execute(
        "SELECT id FROM phrases WHERE normalized = ?", (normalized,)
    ).fetchone()
    return row["id"]


def link_comment_phrase(connection, comment_id, phrase_id):
    connection.execute(
        "INSERT OR IGNORE INTO comment_phrases (comment_id, phrase_id) VALUES (?, ?)",
        (comment_id, phrase_id),
    )
    connection.commit()


# --------------------------------------------------------------------------
# Linked lookups -- the same browsing the UI will do later.
# Phrase -> its comments and their sources. Source -> its comments and
# its phrases (reverse search). Comment -> its phrases.
# --------------------------------------------------------------------------

def list_phrases(connection, sort="rank"):
    """All phrases, sortable: rank (highest first), newest, or az."""
    order = {
        "rank": "rank DESC, phrase COLLATE NOCASE",
        "newest": "id DESC",
        "az": "phrase COLLATE NOCASE",
    }.get(sort, "rank DESC, phrase COLLATE NOCASE")
    rows = connection.execute(
        f"SELECT p.*, COUNT(cp.comment_id) AS use_count FROM phrases p"
        f" LEFT JOIN comment_phrases cp ON cp.phrase_id = p.id"
        f" GROUP BY p.id ORDER BY {order}"
    ).fetchall()
    return [_phrase_row(row) for row in rows]


def _phrase_row(row):
    phrase = dict(row)
    phrase["tags"] = json.loads(phrase["tags"] or "[]")
    return phrase


def phrase_detail(connection, phrase_id):
    """One phrase + every comment it came from + each comment's source."""
    row = connection.execute("SELECT * FROM phrases WHERE id = ?", (phrase_id,)).fetchone()
    if row is None:
        return None
    comments = connection.execute(
        "SELECT c.*, s.url AS source_url, s.title AS source_title, s.platform AS source_platform"
        " FROM comment_phrases cp"
        " JOIN comments c ON c.id = cp.comment_id"
        " JOIN sources s ON s.id = c.source_id"
        " WHERE cp.phrase_id = ? ORDER BY c.id",
        (phrase_id,),
    ).fetchall()
    return {"phrase": _phrase_row(row), "comments": [dict(r) for r in comments]}


def comment_phrases(connection, comment_id):
    """All phrases extracted from one comment."""
    rows = connection.execute(
        "SELECT p.* FROM comment_phrases cp JOIN phrases p ON p.id = cp.phrase_id"
        " WHERE cp.comment_id = ? ORDER BY p.rank DESC",
        (comment_id,),
    ).fetchall()
    return [_phrase_row(row) for row in rows]


def source_detail(connection, source_id):
    """One source + all its comments + all its phrases (reverse search)."""
    source = get_source(connection, source_id)
    if source is None:
        return None
    comments = connection.execute(
        "SELECT * FROM comments WHERE source_id = ? ORDER BY id", (source_id,)
    ).fetchall()
    phrases = connection.execute(
        "SELECT DISTINCT p.* FROM phrases p"
        " JOIN comment_phrases cp ON cp.phrase_id = p.id"
        " JOIN comments c ON c.id = cp.comment_id"
        " WHERE c.source_id = ? ORDER BY p.rank DESC",
        (source_id,),
    ).fetchall()
    return {
        "source": source,
        "comments": [dict(r) for r in comments],
        "phrases": [_phrase_row(r) for r in phrases],
    }


def stats(connection):
    def count(sql):
        return connection.execute(sql).fetchone()[0]

    return {
        "sources": count("SELECT COUNT(*) FROM sources"),
        "comments": count("SELECT COUNT(*) FROM comments"),
        "comments_processed": count("SELECT COUNT(*) FROM comments WHERE processed = 1"),
        "comments_failed": count("SELECT COUNT(*) FROM comments WHERE process_error IS NOT NULL"),
        "phrases": count("SELECT COUNT(*) FROM phrases"),
    }
