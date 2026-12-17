"""Offline tests for drive_backup: token cache/refresh and the Drive
folder/upload calls with a fake urlopen. No Google, no network, and the
browser consent flow is not exercised (it needs a real browser).
Run with:  python -m unittest test_drive_backup -v
"""

import io
import json
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import app_config
import drive_backup


def make_config(folder, **overrides):
    config = {
        "backup": {
            "drive_folder_name": "Sentimentbank Backups",
            "credentials_file": str(Path(folder) / "google_credentials.json"),
            "token_file": str(Path(folder) / "google_token.json"),
        },
        "database": {"path": str(Path(folder) / "sentimentbank.db")},
        "youtube": {"api_key": "x", "order": "relevance", "max_comments_per_source": 1},
        "processing": {"max_phrases_per_comment": 5},
        "telegram": {"bot_token": "t", "allowed_chat_id": "", "trigger": "codeac10"},
    }
    config["backup"].update(overrides)
    return config


def write_credentials(folder):
    (Path(folder) / "google_credentials.json").write_text(json.dumps({
        "installed": {"client_id": "cid", "client_secret": "csecret",
                      "redirect_uris": ["http://localhost"]}
    }))


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class TokenTests(unittest.TestCase):
    def test_missing_credentials_file_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "Missing google_credentials.json"):
                drive_backup.get_access_token(make_config(folder))

    def test_valid_cached_token_is_used_without_network(self):
        with tempfile.TemporaryDirectory() as folder:
            write_credentials(folder)
            (Path(folder) / "google_token.json").write_text(json.dumps({
                "access_token": "cached-token", "expires_at": time.time() + 3600}))
            with mock.patch.object(urllib.request, "urlopen",
                                   side_effect=AssertionError("network used")):
                self.assertEqual(drive_backup.get_access_token(make_config(folder)),
                                 "cached-token")

    def test_expired_token_is_refreshed_and_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            write_credentials(folder)
            token_file = Path(folder) / "google_token.json"
            token_file.write_text(json.dumps({
                "access_token": "old", "refresh_token": "rt",
                "expires_at": time.time() - 10}))
            captured = {}

            def fake_urlopen(request, timeout=None):
                captured["body"] = request.data.decode("utf-8")
                return FakeResponse({"access_token": "fresh", "expires_in": 3600})

            with mock.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
                self.assertEqual(drive_backup.get_access_token(make_config(folder)), "fresh")
            self.assertIn("refresh_token=rt", captured["body"])
            saved = json.loads(token_file.read_text())
            self.assertEqual(saved["access_token"], "fresh")
            self.assertEqual(saved["refresh_token"], "rt")


class BackupFlowTests(unittest.TestCase):
    def test_backup_finds_folder_uploads_timestamped_copy(self):
        with tempfile.TemporaryDirectory() as folder:
            write_credentials(folder)
            (Path(folder) / "google_token.json").write_text(json.dumps({
                "access_token": "tok", "expires_at": time.time() + 3600}))
            db_file = Path(folder) / "sentimentbank.db"
            db_file.write_bytes(b"sqlite-bytes")
            calls = []

            def fake_urlopen(request, timeout=None):
                calls.append(request)
                url = request.full_url
                if "uploadType=multipart" in url:
                    return FakeResponse({"id": "f1", "name": "n",
                                         "webViewLink": "https://drive.google.com/file/d/f1/view"})
                return FakeResponse({"files": [{"id": "folder1", "name": "Sentimentbank Backups"}]})

            with mock.patch.object(urllib.request, "urlopen", side_effect=fake_urlopen):
                result = drive_backup.backup_database(make_config(folder))
            self.assertRegex(result["name"], r"^sentimentbank-\d{8}-\d{6}\.db$")
            self.assertEqual(result["folder_name"], "Sentimentbank Backups")
            self.assertEqual(result["size_bytes"], len(b"sqlite-bytes"))
            upload = calls[-1]
            self.assertIn(b"sqlite-bytes", upload.data)
            self.assertIn(b'"parents": ["folder1"]', upload.data)
            self.assertEqual(upload.headers["Authorization"], "Bearer tok")

    def test_missing_database_is_a_clear_error(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "Database file not found"):
                drive_backup.backup_database(make_config(folder))


if __name__ == "__main__":
    unittest.main()
