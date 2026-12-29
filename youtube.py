"""YouTube fetching: links in, comments out. YouTube Data API v3.

For now every source is a YouTube link -- a Short or a normal video;
both carry comments the same way. Instagram sources come later and will
plug in beside this module, not inside it.

What this module does:
  - recognise a YouTube link and pull the video id out of it
    (youtube.com/shorts/ID, youtube.com/watch?v=ID, youtu.be/ID, ...)
  - fetch the video title
  - fetch the top-level comments, page by page (100 at a time), in the
    order set in app_config.yaml ("relevance" = top comments first)

Replies to comments are not fetched in this version -- top-level
comments only.
"""

import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://www.googleapis.com/youtube/v3"

logger = logging.getLogger(__name__)

_VIDEO_ID = r"([A-Za-z0-9_-]{11})"
_PATTERNS = [
    r"youtube\.com/shorts/" + _VIDEO_ID,
    r"youtube\.com/watch\?[^ ]*v=" + _VIDEO_ID,
    r"youtube\.com/embed/" + _VIDEO_ID,
    r"youtube\.com/live/" + _VIDEO_ID,
    r"youtu\.be/" + _VIDEO_ID,
]


def parse_video_id(url):
    """Return the 11-character video id from a YouTube link, or None."""
    if not url:
        return None
    for pattern in _PATTERNS:
        match = re.search(pattern, url)
        if match:
            return match.group(1)
    return None


def detect_platform(url):
    """Return 'youtube' for a YouTube link, else None.

    Only YouTube sources are supported right now; Instagram comes later.
    """
    return "youtube" if parse_video_id(url) else None


def _get_json(path, params, api_key):
    query = urllib.parse.urlencode({**params, "key": api_key})
    request_url = f"{API_BASE}/{path}?{query}"
    try:
        with urllib.request.urlopen(request_url, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(_explain_error(error.code, detail)) from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"Could not reach YouTube API ({error.reason})") from error


def _explain_error(status, detail):
    """Turn YouTube API error JSON into one plain sentence."""
    try:
        parsed = json.loads(detail)
        reason = parsed["error"]["errors"][0].get("reason", "")
        message = parsed["error"].get("message", "")
    except (ValueError, KeyError, IndexError, TypeError):
        reason, message = "", detail[:200]
    if reason == "commentsDisabled":
        return "Comments are disabled on this video, so there is nothing to fetch."
    if reason in ("quotaExceeded", "dailyLimitExceeded"):
        return "YouTube API quota is used up for today. Try again tomorrow."
    if reason == "keyInvalid":
        return "YouTube API rejected the API key in app_config.yaml (keyInvalid)."
    if reason == "videoNotFound":
        return "YouTube says this video does not exist (videoNotFound)."
    return f"YouTube API error (HTTP {status}): {message or reason}"


def fetch_video_title(video_id, api_key):
    data = _get_json("videos", {"part": "snippet", "id": video_id}, api_key)
    items = data.get("items", [])
    if not items:
        raise RuntimeError("YouTube says this video does not exist (videoNotFound).")
    return items[0]["snippet"]["title"]


def fetch_comments(video_id, api_key, order="relevance", max_comments=30):
    """Return a list of comment dicts for one video.

    Each dict: platform_comment_id, author, text, like_count, published_at.
    Text is the raw display text exactly as YouTube returns it.
    """
    comments = []
    page_token = None
    while len(comments) < max_comments:
        params = {
            "part": "snippet",
            "videoId": video_id,
            "maxResults": 100,
            "order": order,
            "textFormat": "plainText",
        }
        if page_token:
            params["pageToken"] = page_token
        data = _get_json("commentThreads", params, api_key)
        for item in data.get("items", []):
            snippet = item["snippet"]["topLevelComment"]["snippet"]
            comments.append({
                "platform_comment_id": item["snippet"]["topLevelComment"]["id"],
                "author": snippet.get("authorDisplayName"),
                "text": snippet.get("textDisplay", ""),
                "like_count": snippet.get("likeCount", 0),
                "published_at": snippet.get("publishedAt"),
            })
            if len(comments) >= max_comments:
                break
        page_token = data.get("nextPageToken")
        if not page_token:
            break
    logger.info("Fetched %d comments for video %s (order=%s, cap=%d)",
                len(comments), video_id, order, max_comments)
    return comments
