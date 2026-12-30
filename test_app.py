"""Offline tests for the backend application: db, youtube link parsing,
and the processor with a fake LLM. No network, no real keys.
Run with:  python -m unittest test_app -v
"""

import json
import tempfile
import unittest
from pathlib import Path

import db
import processor
import youtube
from conversation import LLMConversation


class TempDb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.connection = db.connect(str(Path(self.tmp.name) / "test.db"))

    def tearDown(self):
        self.connection.close()
        self.tmp.cleanup()


class YouTubeLinkTests(unittest.TestCase):
    def test_all_link_shapes(self):
        video_id = "dQw4w9WgXcQ"
        for url in (
            f"https://www.youtube.com/shorts/{video_id}",
            f"https://www.youtube.com/shorts/{video_id}?feature=share",
            f"https://www.youtube.com/watch?v={video_id}",
            f"https://www.youtube.com/watch?v={video_id}&t=42s",
            f"https://youtu.be/{video_id}",
            f"https://www.youtube.com/embed/{video_id}",
            f"https://www.youtube.com/live/{video_id}",
        ):
            self.assertEqual(youtube.parse_video_id(url), video_id, url)

    def test_non_youtube_links_are_rejected(self):
        self.assertIsNone(youtube.parse_video_id("https://www.instagram.com/reel/abc/"))
        self.assertIsNone(youtube.parse_video_id("https://example.com/watch?v=dQw4w9WgXcQ"))
        self.assertIsNone(youtube.detect_platform("https://www.instagram.com/reel/abc/"))


class DbTests(TempDb):
    def test_add_source_dedupes_by_url(self):
        url = "https://www.youtube.com/shorts/dQw4w9WgXcQ"
        first = db.add_source(self.connection, url, "youtube", "dQw4w9WgXcQ")
        second = db.add_source(self.connection, url, "youtube", "dQw4w9WgXcQ")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(db.list_sources(self.connection)), 1)

    def test_add_comment_dedupes_by_platform_id(self):
        source = db.add_source(self.connection, "https://youtu.be/dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ")
        self.assertTrue(db.add_comment(self.connection, source["id"], "c1", "@a", "hello", 3))
        self.assertFalse(db.add_comment(self.connection, source["id"], "c1", "@a", "hello", 3))
        self.assertEqual(db.stats(self.connection)["comments"], 1)

    def test_phrase_dedupe_and_links(self):
        source = db.add_source(self.connection, "https://youtu.be/dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ")
        db.add_comment(self.connection, source["id"], "c1", None, "comment one")
        db.add_comment(self.connection, source["id"], "c2", None, "comment two")
        comments = db.unprocessed_comments(self.connection)
        first = db.upsert_phrase(self.connection, "Katha Addam Tirigindi", "lit", "mock", "target", 4, ["Light Fun"])
        again = db.upsert_phrase(self.connection, "katha  addam tirigindi", "other", "other", "other", 9, ["Roast"])
        self.assertEqual(first, again)  # same phrase, one row
        for comment in comments:
            db.link_comment_phrase(self.connection, comment["id"], first)
        phrases = db.list_phrases(self.connection)
        self.assertEqual(len(phrases), 1)
        self.assertEqual(phrases[0]["use_count"], 2)
        self.assertEqual(phrases[0]["rank"], 4)  # first stored values win
        detail = db.phrase_detail(self.connection, first)
        self.assertEqual(len(detail["comments"]), 2)
        source_view = db.source_detail(self.connection, source["id"])
        self.assertEqual(len(source_view["comments"]), 2)
        self.assertEqual(len(source_view["phrases"]), 1)


def fake_send_factory(replies_by_marker):
    """A fake LLM send: picks a canned reply by a marker in the prompt."""
    def send(prompt_text):
        for marker, reply in replies_by_marker.items():
            if marker in prompt_text:
                return reply
        return json.dumps({"language": ["English"], "script": ["Latin"], "phrases": []})
    return send


class ProcessorTests(TempDb):
    def setUp(self):
        super().setUp()
        self.source = db.add_source(
            self.connection, "https://youtu.be/dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ")

    def test_end_to_end_with_fake_llm(self):
        db.add_comment(self.connection, self.source["id"], "c1", "@mahesh",
                       "Aa malabaddhakam expressions entra babu", 10)
        db.add_comment(self.connection, self.source["id"], "c2", None, "super video bro", 1)
        reply = json.dumps({
            "language": ["Telugu", "English"], "script": ["Telugu", "Latin"],
            "phrases": [{"phrase": "malabaddhakam expressions",
                         "literal_meaning": "constipated expressions",
                         "mock_meaning": "stuck face", "best_target": "acting",
                         "rank": 6, "tags": ["Roast", "Exaggeration"]}],
        })
        conversation = LLMConversation(send=fake_send_factory({"malabaddhakam": reply}))
        report = processor.process_comments(self.connection, conversation=conversation)
        self.assertEqual(report, {"comments": 2, "phrases_stored": 1, "failed": 0})
        phrases = db.list_phrases(self.connection)
        self.assertEqual(phrases[0]["phrase"], "malabaddhakam expressions")
        comments = db.source_detail(self.connection, self.source["id"])["comments"]
        self.assertEqual(comments[0]["language"], "Telugu, English")
        self.assertTrue(all(c["processed"] for c in comments))

    def test_bad_json_marks_failed_and_batch_continues(self):
        db.add_comment(self.connection, self.source["id"], "c1", None, "broken one")
        db.add_comment(self.connection, self.source["id"], "c2", None, "fine one")
        def send(prompt_text):
            if "broken" in prompt_text:
                return "I could not do that, sorry"
            return json.dumps({"language": ["English"], "script": ["Latin"], "phrases": []})
        conversation = LLMConversation(send=send)
        report = processor.process_comments(self.connection, conversation=conversation)
        self.assertEqual(report["failed"], 1)
        self.assertEqual(report["comments"], 1)
        values = db.stats(self.connection)
        self.assertEqual(values["comments_failed"], 1)
        self.assertEqual(values["comments_processed"], 1)

    def test_failed_comments_can_be_reset_and_retried(self):
        # A failed comment is excluded from normal processing until its
        # error is cleared; retry-failed must make it eligible again.
        db.add_comment(self.connection, self.source["id"], "c1", None, "broken one")
        def bad_send(prompt_text):
            return "not json at all"
        processor.process_comments(self.connection,
                                   conversation=LLMConversation(send=bad_send))
        self.assertEqual(db.stats(self.connection)["comments_failed"], 1)
        self.assertEqual(db.unprocessed_comments(self.connection), [])
        self.assertEqual(db.reset_failed_comments(self.connection), 1)
        self.assertEqual(len(db.unprocessed_comments(self.connection)), 1)
        def good_send(prompt_text):
            return json.dumps({"language": ["English"], "script": ["Latin"], "phrases": []})
        report = processor.process_comments(self.connection,
                                            conversation=LLMConversation(send=good_send))
        self.assertEqual(report["comments"], 1)
        self.assertEqual(db.stats(self.connection)["comments_failed"], 0)

    def test_retry_failed_comments_end_to_end(self):
        db.add_comment(self.connection, self.source["id"], "c1", None, "broken one")
        def bad_send(prompt_text):
            return "not json at all"
        processor.process_comments(self.connection,
                                   conversation=LLMConversation(send=bad_send))
        def good_send(prompt_text):
            return json.dumps({"language": ["English"], "script": ["Latin"], "phrases": []})
        report = processor.retry_failed_comments(
            self.connection, conversation=LLMConversation(send=good_send))
        self.assertEqual(report["reset"], 1)
        self.assertEqual(report["comments"], 1)
        self.assertEqual(db.stats(self.connection)["comments_failed"], 0)

    def test_retry_failed_can_be_scoped_to_one_source(self):
        other = db.add_source(self.connection, "https://youtu.be/ZZZZZZZZZZZ",
                              "youtube", "ZZZZZZZZZZZ")
        db.add_comment(self.connection, self.source["id"], "a1", None, "broken A")
        db.add_comment(self.connection, other["id"], "b1", None, "broken B")
        def bad_send(prompt_text):
            return "not json at all"
        processor.process_comments(self.connection,
                                   conversation=LLMConversation(send=bad_send))
        self.assertEqual(db.stats(self.connection)["comments_failed"], 2)
        # Retry only the first source's comments: reset is scoped, and
        # scoped processing must not touch the other source's comment.
        def good_send(prompt_text):
            return json.dumps({"language": ["English"], "script": ["Latin"], "phrases": []})
        reset = db.reset_failed_comments(self.connection, source_id=self.source["id"])
        self.assertEqual(reset, 1)
        report = processor.process_comments(
            self.connection, source_id=self.source["id"],
            conversation=LLMConversation(send=good_send))
        self.assertEqual(report["comments"], 1)
        values = db.stats(self.connection)
        self.assertEqual(values["comments_failed"], 1)   # source B still parked
        self.assertEqual(values["comments_processed"], 1)

    def test_rank_clamped_and_tags_filtered(self):
        cleaned = processor._clean_phrase({
            "phrase": "some phrase", "rank": 42,
            "tags": ["Roast", "Not A Real Tag", "Satire", "Wordplay"],
        })
        self.assertEqual(cleaned["rank"], 10)
        self.assertEqual(cleaned["tags"], ["Roast", "Satire"])  # allowed only, max 2

    def test_parse_llm_json_tolerates_fences(self):
        reply = "Here you go:\n```json\n{\"language\": [], \"script\": [], \"phrases\": []}\n```"
        self.assertEqual(processor.parse_llm_json(reply)["phrases"], [])


if __name__ == "__main__":
    unittest.main()
