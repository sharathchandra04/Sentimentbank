"""Connect to whichever LLM is chosen in llm_config.yaml.

How choosing a model works
--------------------------
llm_config.yaml holds two things:

  "current_model"  the chosen model. Its value must be the "key" of one
                   entry in the models list. To switch models, change only
                   this value -- in the file, in a UI dropdown that writes
                   the file, or with:
                       python llm_client.py --set groq-llama-3.3-70b

  "models"         a list of every model we can connect to. Each entry is
                   complete by itself -- everything needed to connect to
                   that one model is in its own entry:

                       key         unique name, used by current_model
                       label       what a dropdown shows
                       provider    groq / openai / anthropic / ...
                       model       the provider's own model name
                       api_style   openai / anthropic / google
                       base_url    where that provider's API lives
                       api_key     THIS model's own API key
                       temperature, max_tokens

                   Every model has its own api_key field. Replace the
                   dummy value with the real key for the models you use;
                   only the chosen model's key is needed for a run.

llm_config.yaml is git-ignored so real keys never get pushed. The tracked
template with dummy keys is llm_config.example.yaml.

Every provider below has real connection code. Providers with
api_style "openai" (Groq, OpenAI, xAI, DeepSeek, OpenRouter) share one
helper and each gets its own small wrapper. Anthropic and Google Gemini
use different APIs, so they have their own request builders and parsers.

Needs one package: PyYAML (see requirements.txt). Everything else is the
Python standard library.
"""

import argparse
import json
import logging
import sys
import urllib.error
import urllib.request
from pathlib import Path

try:
    import yaml
except ImportError as error:  # pragma: no cover - depends on environment
    raise SystemExit(
        "PyYAML is not installed. Run:  pip install -r requirements.txt"
    ) from error

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "llm_config.yaml"

DUMMY_KEY = "dummy-api-key"
DEFAULT_SYSTEM = "You are a helpful assistant."

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------
# Config: read the model list, find the chosen one, switch the chosen one
# --------------------------------------------------------------------------

def load_config():
    """Return the whole llm_config.yaml as a dict."""
    with open(CONFIG_FILE, encoding="utf-8") as file:
        return yaml.safe_load(file)


def save_config(config):
    """Write the config dict back to llm_config.yaml."""
    with open(CONFIG_FILE, "w", encoding="utf-8") as file:
        yaml.safe_dump(config, file, sort_keys=False, allow_unicode=True, width=200)


def rewrite_current_model_line(key):
    """Change only the "current_model:" line in the file, as text.

    Doing it as a one-line text edit keeps the file's comments, ordering
    and every model's entry exactly as they are.
    """
    import re

    text = CONFIG_FILE.read_text(encoding="utf-8")
    new_text, count = re.subn(r"^current_model:.*$", f"current_model: {key}", text, count=1, flags=re.MULTILINE)
    if count != 1:
        raise ValueError('llm_config.yaml has no "current_model:" line to change.')
    CONFIG_FILE.write_text(new_text, encoding="utf-8")


def list_models(config=None):
    """Return the list of model entries. A UI dropdown is built from this."""
    if config is None:
        config = load_config()
    return config["models"]


def find_model(key, config=None):
    """Return the model entry for a key, or raise a clear error."""
    for entry in list_models(config):
        if entry["key"] == key:
            return entry
    known = ", ".join(entry["key"] for entry in list_models(config))
    raise ValueError(f"Unknown model key '{key}'. Known keys: {known}")


def get_current_model(config=None):
    """Return the entry named by the "current_model" key in the config.

    The value of "current_model" must be one of the keys in the models
    list. If it is not, that is a config error and we say so plainly.
    """
    if config is None:
        config = load_config()
    key = config.get("current_model")
    if not key:
        raise ValueError('llm_config.yaml has no "current_model" key.')
    return find_model(key, config)


def set_current_model(key):
    """Make `key` the chosen model by rewriting "current_model" in the file.

    This is exactly what a UI dropdown should call when the user picks a
    different model. An unknown key is rejected and the file is untouched.
    """
    config = load_config()
    find_model(key, config)  # raises if the key is not in the list
    rewrite_current_model_line(key)
    return get_current_model()


# --------------------------------------------------------------------------
# API key: each model entry carries its own
# --------------------------------------------------------------------------

def get_api_key(entry):
    """Return this model entry's own API key, or raise a clear error."""
    value = (entry.get("api_key") or "").strip()
    if not value or value == DUMMY_KEY:
        raise ValueError(
            f"No real API key for model '{entry['key']}'. Open llm_config.yaml, "
            f"find that model's entry, and replace its api_key value "
            f"('{DUMMY_KEY}') with the real key."
        )
    return value


# --------------------------------------------------------------------------
# One small HTTP helper every provider uses
# --------------------------------------------------------------------------

# Some providers sit behind Cloudflare, which rejects the default
# "Python-urllib" User-Agent with HTTP 403 / error code 1010 (seen live
# from Groq, 2026-12-29). Always send a normal browser-style User-Agent.
USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0 Safari/537.36 Sentimentbank/1.0")


def post_json(url, headers, payload):
    """POST JSON and return the parsed JSON reply. Keys are never logged."""
    body = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=body, method="POST")
    request.add_header("Content-Type", "application/json")
    request.add_header("User-Agent", USER_AGENT)
    for name, value in headers.items():
        request.add_header(name, value)
    logger.debug("POST %s", url)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:500]
        logger.error("LLM request failed: HTTP %s from %s", error.code, url)
        raise RuntimeError(f"LLM request failed: HTTP {error.code} from {url}\n{detail}") from error
    except urllib.error.URLError as error:
        logger.error("LLM request failed: could not reach %s (%s)", url, error.reason)
        raise RuntimeError(f"LLM request failed: could not reach {url} ({error.reason})") from error


# --------------------------------------------------------------------------
# OpenAI-style providers: Groq, OpenAI, xAI, DeepSeek, OpenRouter
# Same request/response shape; each entry brings its own base_url and key.
# --------------------------------------------------------------------------

def call_openai_style(entry, prompt, system):
    payload = {
        "model": entry["model"],
        "temperature": entry.get("temperature", 0.2),
        "max_tokens": entry.get("max_tokens", 1000),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
    }
    headers = {"Authorization": f"Bearer {get_api_key(entry)}"}
    result = post_json(f"{entry['base_url']}/chat/completions", headers, payload)
    return result["choices"][0]["message"]["content"]


def call_groq(entry, prompt, system):
    return call_openai_style(entry, prompt, system)


def call_openai(entry, prompt, system):
    return call_openai_style(entry, prompt, system)


def call_xai(entry, prompt, system):
    return call_openai_style(entry, prompt, system)


def call_deepseek(entry, prompt, system):
    return call_openai_style(entry, prompt, system)


def call_openrouter(entry, prompt, system):
    return call_openai_style(entry, prompt, system)


# --------------------------------------------------------------------------
# Anthropic (Claude): Messages API -- different headers and response shape
# --------------------------------------------------------------------------

def call_anthropic(entry, prompt, system):
    payload = {
        "model": entry["model"],
        "max_tokens": entry.get("max_tokens", 1000),
        "system": system,
        "messages": [{"role": "user", "content": prompt}],
    }
    headers = {
        "x-api-key": get_api_key(entry),
        "anthropic-version": entry.get("anthropic_version", "2023-06-01"),
    }
    result = post_json(f"{entry['base_url']}/messages", headers, payload)
    # Claude replies with a list of content blocks; keep only the text ones.
    return "".join(block.get("text", "") for block in result["content"])


# --------------------------------------------------------------------------
# Google (Gemini): generateContent API -- different URL, headers and shape
# --------------------------------------------------------------------------

def call_google(entry, prompt, system):
    url = f"{entry['base_url']}/models/{entry['model']}:generateContent"
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": entry.get("temperature", 0.2),
            "maxOutputTokens": entry.get("max_tokens", 1000),
        },
    }
    headers = {"x-goog-api-key": get_api_key(entry)}
    result = post_json(url, headers, payload)
    parts = result["candidates"][0]["content"]["parts"]
    return "".join(part.get("text", "") for part in parts)


# --------------------------------------------------------------------------
# Dispatch: provider name -> its connection function
# --------------------------------------------------------------------------

PROVIDER_CALLERS = {
    "groq": call_groq,
    "openai": call_openai,
    "xai": call_xai,
    "deepseek": call_deepseek,
    "openrouter": call_openrouter,
    "anthropic": call_anthropic,
    "google": call_google,
}


def chat(prompt, model_key=None, system=DEFAULT_SYSTEM):
    """Send `prompt` to the chosen model (or to `model_key`) and return text.

    With no model_key, the "current_model" from llm_config.yaml is used --
    this is the one call the rest of Sentimentbank needs.
    """
    entry = find_model(model_key) if model_key else get_current_model()
    caller = PROVIDER_CALLERS.get(entry["provider"])
    if caller is None:
        raise ValueError(f"No connection code for provider '{entry['provider']}'.")
    return caller(entry, prompt, system)


# --------------------------------------------------------------------------
# Small command line: list models (dropdown source), show/switch current,
# and make a live test call.
#   python llm_client.py --list
#   python llm_client.py --current
#   python llm_client.py --set gemini-2.5-flash
#   python llm_client.py --ask "Say hello in Telugu"
# --------------------------------------------------------------------------

def main(argv=None):
    parser = argparse.ArgumentParser(description="Sentimentbank LLM connector")
    parser.add_argument("--list", action="store_true", help="list every model key in the config")
    parser.add_argument("--current", action="store_true", help="show the chosen model")
    parser.add_argument("--set", metavar="KEY", help="choose a model by its key and save it to the config")
    parser.add_argument("--ask", metavar="PROMPT", help="send a prompt to the chosen model (live call)")
    args = parser.parse_args(argv)

    try:
        import logging_setup
        logging_setup.setup_logging()
    except Exception:
        pass  # the connector must still work if app config is unavailable

    if args.list:
        current = load_config()["current_model"]
        for entry in list_models():
            mark = " <- current" if entry["key"] == current else ""
            print(f"{entry['key']:28} {entry['label']}{mark}")
        return 0
    if args.set:
        entry = set_current_model(args.set)
        print(f"Current model is now: {entry['key']} ({entry['label']})")
        return 0
    if args.current:
        entry = get_current_model()
        print(f"{entry['key']} ({entry['label']}, model: {entry['model']})")
        return 0
    if args.ask:
        print(chat(args.ask))
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
