"""Offline tests for telegram_agent: message parsing and message
handling with a fake pipeline runner. No Telegram, no network.
Run with:  python -m unittest test_telegram_agent -v
"""

import unittest

import telegram_agent


def make_config(allowed="123"):
    return {"telegram": {"trigger": "codeac10", "allowed_chat_id": allowed,
                         "bot_token": "dummy-bot-token"}}


class ParseCommandTests(unittest.TestCase):
    def test_exact_format(self):
        link = "https://www.youtube.com/shorts/dQw4w9WgXcQ"
        self.assertEqual(telegram_agent.parse_command(f"codeac10 {link}"), ("link", link))

    def test_link_flag_format(self):
        link = "https://www.youtube.com/shorts/dQw4w9WgXcQ"
        self.assertEqual(telegram_agent.parse_command(f"codeac10 --link {link}"), ("link", link))

    def test_retry_formats(self):
        self.assertEqual(telegram_agent.parse_command("codeac10 --retry-failed"),
                         ("retry", None))
        self.assertEqual(telegram_agent.parse_command("codeac10 --retry-failed 2"),
                         ("retry", 2))
        self.assertIsNone(telegram_agent.parse_command("codeac10 --retry-failed abc"))
        self.assertIsNone(telegram_agent.parse_command("codeac10 --retry-failed 2 extra"))

    def test_backup_format(self):
        self.assertEqual(telegram_agent.parse_command("codeac10 --backup database"),
                         ("backup", None))
        self.assertEqual(telegram_agent.parse_command("CODEAC10 --BACKUP Database"),
                         ("backup", None))

    def test_trigger_is_case_insensitive_and_spaces_are_ok(self):
        link = "https://youtu.be/dQw4w9WgXcQ"
        self.assertEqual(telegram_agent.parse_command(f"  CODEAC10   {link}  "), ("link", link))

    def test_anything_else_is_not_a_command(self):
        for text in (
            "hello",
            "codeac10",
            "codeac10 ",
            "please codeac10 https://youtu.be/dQw4w9WgXcQ",
            "codeac10 https://youtu.be/dQw4w9WgXcQ extra words",
            "codeac11 https://youtu.be/dQw4w9WgXcQ",
            "codeac10 --link",
            "codeac10 --backup videos",
            "codeac10 --unknown https://youtu.be/dQw4w9WgXcQ",
            "",
            None,
        ):
            self.assertIsNone(telegram_agent.parse_command(text), repr(text))

    def test_custom_trigger(self):
        self.assertEqual(
            telegram_agent.parse_command("go https://youtu.be/dQw4w9WgXcQ", trigger="go"),
            ("link", "https://youtu.be/dQw4w9WgXcQ"),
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
        self.assertIn("codeac10 --backup database", reply)

    def test_link_flag_form_runs_pipeline(self):
        reply = telegram_agent.handle_message(
            "codeac10 --link https://youtu.be/dQw4w9WgXcQ", chat_id=123,
            config=make_config(), connection=None, runner=self.fake_runner)
        self.assertIn("A Funny Video", reply)

    def fake_backup_runner(self, config, db_path):
        return {"name": "sentimentbank-20261217-130000.db",
                "folder_name": "Sentimentbank Backups",
                "web_view_link": "https://drive.google.com/file/d/xyz/view",
                "size_bytes": 12345}

    def fake_retry_runner(self, connection, config, source_id=None):
        self.retried_source = source_id
        return {"reset": 5, "comments": 4, "phrases_stored": 3, "failed": 1}

    def test_retry_command_all_sources(self):
        reply = telegram_agent.handle_message(
            "codeac10 --retry-failed", chat_id=123, config=make_config(),
            connection=None, runner=self.fake_runner,
            retry_runner=self.fake_retry_runner)
        self.assertIsNone(self.retried_source)
        self.assertIn("5 failed comments back in the queue", reply)
        self.assertIn("4 processed", reply)

    def test_retry_command_one_source(self):
        reply = telegram_agent.handle_message(
            "codeac10 --retry-failed 2", chat_id=123, config=make_config(),
            connection=None, runner=self.fake_runner,
            retry_runner=self.fake_retry_runner)
        self.assertEqual(self.retried_source, 2)
        self.assertIn("(source #2)", reply)

    def test_retry_with_nothing_failed(self):
        def empty_retry(connection, config, source_id=None):
            return {"reset": 0, "comments": 0, "phrases_stored": 0, "failed": 0}
        reply = telegram_agent.handle_message(
            "codeac10 --retry-failed", chat_id=123, config=make_config(),
            connection=None, runner=self.fake_runner, retry_runner=empty_retry)
        self.assertIn("No failed comments to retry", reply)

    def test_backup_command_uploads_and_reports_link(self):
        reply = telegram_agent.handle_message(
            "codeac10 --backup database", chat_id=123, config=make_config(),
            connection=None, runner=self.fake_runner,
            backup_runner=self.fake_backup_runner, db_path="/tmp/whatever.db")
        self.assertIn("Sentimentbank Backups", reply)
        self.assertIn("sentimentbank-20261217-130000.db", reply)
        self.assertIn("https://drive.google.com/file/d/xyz/view", reply)

    def test_backup_failure_is_reported_not_raised(self):
        def failing_backup(config, db_path):
            raise ValueError("Missing google_credentials.json")
        reply = telegram_agent.handle_message(
            "codeac10 --backup database", chat_id=123, config=make_config(),
            connection=None, runner=self.fake_runner,
            backup_runner=failing_backup, db_path="/tmp/whatever.db")
        self.assertIn("Backup failed", reply)
        self.assertIn("google_credentials.json", reply)

    def test_no_allowed_chat_configured_runs_nothing(self):
        # Secure default: until allowed_chat_id is set, even a perfect
        # command (link or backup) must not run -- anyone who finds the
        # bot could otherwise trigger it and, for backup, receive the
        # Drive link to the database. The reply carries only the
        # sender's own chat id, for first-time setup.
        for text in ("codeac10 https://youtu.be/dQw4w9WgXcQ",
                     "codeac10 --backup database"):
            reply = telegram_agent.handle_message(
                text, chat_id=123, config=make_config(allowed=""),
                connection=None, runner=self.fake_runner,
                backup_runner=self.fake_backup_runner,
                db_path="/tmp/whatever.db")
            self.assertIn("no allowed_chat_id", reply)
            self.assertIn("Your chat id is 123", reply)
            self.assertNotIn("drive.google.com", reply)
            self.assertNotIn("Done:", reply)

    def test_backup_from_wrong_chat_is_ignored(self):
        reply = telegram_agent.handle_message(
            "codeac10 --backup database", chat_id=999,
            config=make_config(allowed="123"), connection=None,
            runner=self.fake_runner, backup_runner=self.fake_backup_runner)
        self.assertIsNone(reply)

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

