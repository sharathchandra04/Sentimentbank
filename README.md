# Sentimentbank

## Logging

Everything logs at every level (DEBUG, INFO, WARNING, ERROR) to the
console **and** to a file — `sentimentbank.log` in the project folder
(settings in `app_config.yaml` under `logging`; set `level: DEBUG` to
also keep the DEBUG lines). The file rolls: at 1 MB the current log is
archived as `sentimentbank.log.1`, older archives shift to `.2`, `.3`,
… and 5 archives are kept (`max_bytes` / `backup_count` in the config).
Processing failures, 429 waits and retries, fetches, Telegram messages
and backups are all recorded; keys and tokens are never logged.

## Setup

```bash
bash setup.sh
```

One-time, no prompts: checks Python, creates `.venv`, installs PyYAML,
creates `llm_config.yaml` and `app_config.yaml` from the examples (never
overwrites filled-in ones), creates the database, runs all tests, and
lists exactly which config values are still dummy values to fill in.

## Telegram agent

Leave this running and the project works from your phone:

```bash
.venv/bin/python telegram_agent.py    # foreground; stop with Ctrl+C
```

It long-polls your Telegram bot (token and allowed chat id in
`app_config.yaml` under `telegram`). `allowed_chat_id` is required
before any command runs -- until it is set the agent runs nothing and
replies with the sender's own chat id, which is how you learn yours
on first setup. Commands:

```
codeac10 <youtube-link>          process this video / Short
codeac10 --link <youtube-link>   same, with the --link flag
codeac10 --retry-failed [id]     retry failed comments (all, or one source's)
codeac10 --backup database       upload the database to Google Drive
```

A link command extracts the link, adds the source, fetches the comments,
processes them with the LLM, and replies in the chat with a summary —
comments pulled, processed, phrases in the bank, top phrases. Any other
message gets a reply showing the command formats. Messages from any
other chat are ignored.

## Database backup to Google Drive

`codeac10 --backup database` (or `python app.py backup`) uploads a
timestamped copy — `sentimentbank-YYYYMMDD-HHMMSS.db` — to the Drive
folder named in `app_config.yaml` (`backup.drive_folder_name`, default
"Sentimentbank Backups", created if missing) and replies with the Drive
link. Nothing in Drive is ever overwritten or deleted.

One-time Drive setup for your machine: in Google Cloud Console create an
OAuth client ID (Desktop app), download its JSON, and save it as
`google_credentials.json` in the project folder (git-ignored). The first
backup opens your browser for consent; the token is cached in
`google_token.json` (git-ignored) and refreshed silently after that.
See `drive_backup.py` for the full steps.

## The application (backend only -- no UI, no web server)

The app is a command-line program over one SQLite file. Sources are
**YouTube Shorts / YouTube videos** for now; Instagram comes later and
will plug in beside `youtube.py`. Settings are in `app_config.yaml`
(YouTube API key, comments per source, max phrases per comment, database
path — template: `app_config.example.yaml`).

```
python app.py add-source <youtube-link>    store a Short / video link
python app.py sources                      list stored sources
python app.py fetch                        pull comments for queued sources
python app.py import-comments <id> <file>  add comments from a text file
                                           (one per line; testing without
                                           a YouTube key)
python app.py process                      run the LLM on new comments
python app.py run                          fetch, then process
python app.py phrases [--sort rank|newest|az]
python app.py phrase <id>                  phrase -> its comments + sources
python app.py source <id>                  source -> its comments + phrases
python app.py stats
```

Storage (`db.py`, file `sentimentbank.db` — open it in any SQLite
browser): `sources`, `comments` (raw, exactly as received; a comment is
one sentence), `phrases` (deduplicated bank), `comment_phrases` (the
many-to-many link). Processing (`processor.py`) runs each comment through
the conversation layer below; a bad LLM reply marks that one comment
failed and the batch carries on.

Run all tests: `python -m unittest discover -p "test_*.py"` (56 tests,
offline, no keys needed).

## Choosing an LLM — llm_config.yaml

All model choice and all connection details live in one file:
`llm_config.yaml`. It is a YAML list of models, and every model entry is
complete by itself — its own API key plus everything else needed to
connect to it:

```yaml
current_model: groq-gpt-oss-120b

models:
  - key: groq-gpt-oss-120b
    label: Groq — GPT-OSS 120B (free tier)
    provider: groq
    model: openai/gpt-oss-120b
    api_style: openai
    base_url: https://api.groq.com/openai/v1
    api_key: dummy-api-key
    temperature: 0.2
    max_tokens: 1000
```

- `models` lists 24 models across Groq, OpenAI, Anthropic, Google, xAI,
  DeepSeek and OpenRouter. A UI dropdown is built from this list, using
  each entry's `label`.
- `current_model` is the chosen model. Its value must be the `key` of one
  entry in the list — the code checks this and errors clearly if not.
- **Every model has its own `api_key` in its own entry** (24 models, 24
  key fields), shipped with the dummy value `dummy-api-key`. Replace the
  dummy with the real key for each model you use; only the chosen model's
  key is needed for a run. A dummy key is rejected with a clear message.
- To switch models, change only `current_model`:
  `python llm_client.py --set gemini-2.5-flash`

`llm_config.yaml` is git-ignored, so real keys never get pushed. The
tracked template with dummy keys is `llm_config.example.yaml` — copy it to
`llm_config.yaml` to start fresh.

## Connecting — llm_client.py

`llm_client.py` contains the connection code for every model in the list.
Providers with `api_style: openai` (Groq, OpenAI, xAI, DeepSeek,
OpenRouter) share the OpenAI chat-completions format (own wrapper each);
Anthropic and Google Gemini have their own request builders and response
parsers, driven by the details in each entry (`base_url`,
`anthropic_version`, `api_version`).

```python
from llm_client import chat
reply = chat("Say hello in Telugu")                        # uses current_model
reply = chat("Say hello", model_key="claude-sonnet-4.5")   # or one named model
```

## Prompts — prompts.py, and the master-prompt reminder rule

`prompts.py` holds the **master prompt**: the LLM's goal (build the humour
phrase bank for stand-up comedy), the extraction rules (whole phrases
only, comment = one sentence, never invent, sincere phrases with mock
potential still qualify), the rank scale, the fixed comedy tag set, the
exact JSON reply shape — and **worked examples framed from the real
comments the project owner gave and confirmed** (`malabaddhakam
expressions`, `katha addam tirigindi`, `antharinchi potunna kala`), each
with its full expected JSON and a "why" note.

`conversation.py` runs a conversation under this rule: **once a
conversation starts, every 10 queries the LLM is reminded of its goal
using the master prompt.** Query 1 carries the full master prompt;
queries 2–10 are short; queries 11, 21, 31, … carry the master prompt
again (`REMIND_EVERY = 10`, changeable). Usage:

```python
from conversation import LLMConversation

conv = LLMConversation()          # chosen model from llm_config.yaml
conv.start()
result_json = conv.extract("Aa malabaddhakam expressions entra babu")
results = conv.extract_many(list_of_comments)   # rule applies across the batch
```

Setup: `pip install -r requirements.txt` (PyYAML; everything else is the
Python standard library).

Commands:

```
python llm_client.py --list      # every model key, current one marked
python llm_client.py --current   # show the chosen model
python llm_client.py --set KEY   # choose a model and save it to the config
python llm_client.py --ask "..." # live test call to the chosen model
python -m unittest test_llm_client -v   # offline tests, no keys needed
```
