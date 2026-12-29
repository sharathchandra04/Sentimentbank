"""Offline tests for llm_client. No network and no real API keys are used:
urllib's urlopen is replaced with a fake that records the request and
returns a canned reply in each provider's own response shape, and the
API key lookup is replaced with a test key.
Run with:  python -m unittest test_llm_client -v
"""

import io
import json
import unittest
import urllib.request
from unittest.mock import patch

import llm_client


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


# One canned reply per provider family, in that provider's real shape.
CANNED = {
    "openai": {"choices": [{"message": {"content": "hello from openai-style"}}]},
    "anthropic": {"content": [{"type": "text", "text": "hello from claude"}]},
    "google": {"candidates": [{"content": {"parts": [{"text": "hello from gemini"}]}}]},
}

EXPECTED_TEXT = {
    "openai": "hello from openai-style",
    "anthropic": "hello from claude",
    "google": "hello from gemini",
}


class ConfigTests(unittest.TestCase):
    def test_current_model_is_one_of_the_list(self):
        config = llm_client.load_config()
        keys = [entry["key"] for entry in config["models"]]
        self.assertIn(config["current_model"], keys)

    def test_model_keys_are_unique(self):
        keys = [entry["key"] for entry in llm_client.list_models()]
        self.assertEqual(len(keys), len(set(keys)))

    def test_every_model_has_connection_code(self):
        for entry in llm_client.list_models():
            self.assertIn(entry["provider"], llm_client.PROVIDER_CALLERS, entry["key"])

    def test_every_entry_is_complete(self):
        # Everything needed to connect must be in the model's own entry.
        for entry in llm_client.list_models():
            for field in ("key", "label", "provider", "model", "api_style",
                          "base_url", "api_key", "temperature", "max_tokens"):
                self.assertIn(field, entry, f"{entry.get('key')} missing {field}")
                self.assertNotEqual(entry[field], "", entry["key"])

    def test_every_model_has_its_own_api_key_field(self):
        models = llm_client.list_models()
        self.assertEqual(len(models), 24)
        self.assertTrue(all("api_key" in entry for entry in models))

    def test_unknown_key_is_rejected(self):
        with self.assertRaises(ValueError):
            llm_client.find_model("no-such-model")

    def test_set_current_model_rejects_unknown_key_and_keeps_file(self):
        before = llm_client.load_config()["current_model"]
        with self.assertRaises(ValueError):
            llm_client.set_current_model("no-such-model")
        self.assertEqual(llm_client.load_config()["current_model"], before)

    def test_dummy_api_key_is_rejected_with_instructions(self):
        entry = dict(llm_client.find_model("groq-gpt-oss-120b"))
        entry["api_key"] = "dummy-api-key"
        with self.assertRaises(ValueError) as caught:
            llm_client.get_api_key(entry)
        self.assertIn("llm_config.yaml", str(caught.exception))
        self.assertIn(entry["key"], str(caught.exception))

    def test_real_api_key_is_returned_from_the_entry(self):
        entry = {"key": "some-model", "api_key": "a-real-key-value"}
        self.assertEqual(llm_client.get_api_key(entry), "a-real-key-value")


class ConnectionTests(unittest.TestCase):
    """Every model in the list must build the right request and parse the
    reply, for its own provider. The network is faked, the code is real."""

    def run_one(self, key):
        entry = llm_client.find_model(key)
        shape = entry["api_style"]
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["headers"] = {name.lower(): value for name, value in request.header_items()}
            captured["payload"] = json.loads(request.data.decode("utf-8"))
            return FakeResponse(json.dumps(CANNED[shape]).encode("utf-8"))

        with patch.object(llm_client, "get_api_key", return_value="test-key-not-real"), \
                patch.object(urllib.request, "urlopen", fake_urlopen):
            text = llm_client.chat("Say hello", model_key=key)
        return entry, captured, text

    def test_every_model_in_the_list_connects(self):
        for entry in llm_client.list_models():
            with self.subTest(model=entry["key"]):
                found, captured, text = self.run_one(entry["key"])
                self.assertEqual(text, EXPECTED_TEXT[found["api_style"]])
                self.assertTrue(captured["url"].startswith(found["base_url"]))

    def test_openai_style_request_shape(self):
        entry, captured, _text = self.run_one("groq-gpt-oss-120b")
        self.assertEqual(captured["url"], "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(captured["headers"]["authorization"], "Bearer test-key-not-real")
        self.assertEqual(captured["payload"]["model"], entry["model"])
        self.assertEqual(captured["payload"]["messages"][-1]["content"], "Say hello")

    def test_user_agent_is_not_python_urllib(self):
        # Regression (2026-12-29): Groq's Cloudflare rejected the default
        # Python-urllib User-Agent with HTTP 403, error code 1010.
        _entry, captured, _text = self.run_one("groq-gpt-oss-120b")
        user_agent = captured["headers"].get("user-agent", "")
        self.assertTrue(user_agent)
        self.assertNotIn("Python-urllib", user_agent)

    def test_anthropic_request_shape(self):
        entry, captured, _text = self.run_one("claude-sonnet-4.5")
        self.assertEqual(captured["url"], "https://api.anthropic.com/v1/messages")
        self.assertEqual(captured["headers"]["x-api-key"], "test-key-not-real")
        self.assertIn("anthropic-version", captured["headers"])
        self.assertEqual(captured["payload"]["model"], entry["model"])

    def test_google_request_shape(self):
        entry, captured, _text = self.run_one("gemini-2.5-flash")
        self.assertIn(":generateContent", captured["url"])
        self.assertIn(entry["model"], captured["url"])
        self.assertEqual(captured["headers"]["x-goog-api-key"], "test-key-not-real")
        self.assertEqual(
            captured["payload"]["contents"][0]["parts"][0]["text"], "Say hello"
        )

    def test_current_model_is_used_when_no_key_is_given(self):
        entry = llm_client.get_current_model()

        def fake_urlopen(request, timeout=None):
            return FakeResponse(json.dumps(CANNED[entry["api_style"]]).encode("utf-8"))

        with patch.object(llm_client, "get_api_key", return_value="test-key-not-real"), \
                patch.object(urllib.request, "urlopen", fake_urlopen):
            self.assertEqual(llm_client.chat("hi"), EXPECTED_TEXT[entry["api_style"]])


if __name__ == "__main__":
    unittest.main()
