"""Offline tests for telegram_agent: message parsing and message
handling with a fake pipeline runner. No Telegram, no network.
Run with:  python -m unittest test_telegram_agent -v
"""

import unittest

import telegram_agent


def make_config(allowed=""):
    return {"telegram": {"trigger": "codeac10", "allowed_chat_id": allowed,
                         "bot_token": "dummy-bot-token"}}


class ParseCommandTests(unittest.TestCase):
    def test_exact_format(self):
        link = "https://www.youtube.com/shorts/dQw4w9WgXcQ"
        self.assertEqual(telegram_agent.parse_command(f"codeac10 {link}"), link)

    def test_trigger_is_case_insensitive_and_spaces_are_ok(self):
        link = "https://youtu.be/dQw4w9WgXcQ"
        self.assertEqual(telegram_agent.parse_command(f"  CODEAC10   {link}  "), link)

    def test_anything_else_is_not_a_command(self):
        for text in (
            "hello",
            "codeac10",
            "codeac10 ",
            "please codeac10 https://youtu.be/dQw4w9WgXcQ",
            "codeac10 https://youtu.be/dQw4w9WgXcQ extra words",
            "codeac11 https://youtu.be/dQw4w9WgXcQ",
            "",
            None,
        ):
            self.assertIsNone(telegram_agent.parse_command(text), repr(text))

    def test_custom_trigger(self):
        self.assertEqual(
            telegram_agent.parse_command("go https://youtu.be/dQw4w9WgXcQ", trigger="go"),
            "https://youtu.be/dQw4w9WgXcQ",
        )


class HandleMessageTests(unittest.TestCase):
    def fake_runner(self, connection, config, url):
        return {
            "source_id": 7, "title": "A Funny Video", "url": url,
            "comments_pulled": 120, "comments_new": 118,
            "processed": 118, "failed": 2, "phrases_total": 40,
            "top_phrases": [{"rank": 8, "phrase": "katha addam tirigindi",
                             "tags": ["Satire"]}],
        }

    def test_command_runs_pipeline_and_summarizes(self):
        reply = telegram_agent.handle_message(
            "codeac10 https://youtu.be/dQw4w9WgXcQ", chat_id=123,
            config=make_config(), connection=None, runner=self.fake_runner)
        self.assertIn("A Funny Video", reply)
        self.assertIn("120 comments pulled", reply)
        self.assertIn("katha addam tirigindi", reply)

    def test_plain_message_gets_the_format(self):
        reply = telegram_agent.handle_message(
            "hi there", chat_id=123, config=make_config(),
            connection=None, runner=self.fake_runner)
        self.assertIn("codeac10 <youtube-link>", reply)

    def test_wrong_chat_is_ignored(self):
        reply = telegram_agent.handle_message(
            "codeac10 https://youtu.be/dQw4w9WgXcQ", chat_id=999,
            config=make_config(allowed="123"), connection=None,
            runner=self.fake_runner)
        self.assertIsNone(reply)

    def test_allowed_chat_is_obeyed(self):
        reply = telegram_agent.handle_message(
            "codeac10 https://youtu.be/dQw4w9WgXcQ", chat_id=123,
            config=make_config(allowed="123"), connection=None,
            runner=self.fake_runner)
        self.assertIn("Done:", reply)

    def test_pipeline_failure_is_reported_not_raised(self):
        def failing_runner(connection, config, url):
            raise ValueError("Comments are disabled on this video")
        reply = telegram_agent.handle_message(
            "codeac10 https://youtu.be/dQw4w9WgXcQ", chat_id=123,
            config=make_config(), connection=None, runner=failing_runner)
        self.assertIn("Could not process that link", reply)
        self.assertIn("Comments are disabled", reply)

    def test_non_youtube_link_is_rejected_by_the_real_runner(self):
        reply = telegram_agent.handle_message(
            "codeac10 https://www.instagram.com/reel/abc/", chat_id=123,
            config=make_config(), connection=None)  # real runner
        self.assertIn("not a YouTube link", reply)


if __name__ == "__main__":
    unittest.main()
