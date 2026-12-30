# Sentimentbank — Setup and Run Guide

Everything in order: what to run, and what to add in which file.
Do the steps top to bottom, once. After that, day-to-day use is only
Step 6 (terminal) or Step 7 (Telegram).

> Rule for all keys and tokens: they go only in the files named below.
> Those files are git-ignored — they are never committed or pushed.
> Never paste a real key into any other file, and never into a chat.

---

## Step 1 — Clone and set up

```bash
git clone https://github.com/sharathchandra04/Sentimentbank.git
cd Sentimentbank
bash setup.sh
```

`setup.sh` does: checks Python, creates `.venv`, installs PyYAML,
creates `llm_config.yaml` and `app_config.yaml` from the examples,
creates the database, and runs all tests.

At the end it prints a **"Still to fill in"** list. That list is your
checklist for Steps 2–4. If the tests do not say `OK`, stop and fix
that first.

---

## Step 2 — Add the LLM key → file: `llm_config.yaml`

Open `llm_config.yaml`. At the top:

```yaml
current_model: groq-gpt-oss-120b
```

Find the model entry whose `key:` is `groq-gpt-oss-120b` and replace
only its dummy value:

```yaml
  - key: groq-gpt-oss-120b
    ...
    api_key: dummy-api-key        <-- replace this with your real Groq key
```

- Only the `current_model` entry needs a real key. The other 23 model
  entries can stay dummy until you want to use one of them.
- To switch models later: change `current_model:` at the top to any
  other `key:` from the list, and make sure that entry has its real key.
- Get a free Groq key at: https://console.groq.com/keys

---

## Step 3 — Add the YouTube key → file: `app_config.yaml`

Open `app_config.yaml`, section `youtube:`:

```yaml
youtube:
  api_key: dummy-api-key          <-- replace with your YouTube Data API v3 key
```

How to get the key (free, one time):

1. https://console.cloud.google.com → create a project (any name).
2. APIs & Services → Library → enable **YouTube Data API v3**.
3. APIs & Services → Credentials → Create Credentials → **API key**.
4. Copy that key into `api_key:` above.

This key is only for reading public comments. No login, no OAuth.

---

## Step 4 — Add the Telegram bot token → file: `app_config.yaml`

Same file, section `telegram:`:

```yaml
telegram:
  bot_token: dummy-bot-token      <-- replace with your BotFather token
  allowed_chat_id: ""             <-- filled in Step 7, leave empty for now
  trigger: codeac10
```

- The token is the long string BotFather gave you, like
  `123456789:AA...` — from your BotFather chat in Telegram.
- One bot can be polled by only one running program at a time. Do not
  run this agent and another program with the same bot together.

---

## Step 5 — (Only for Drive backup) Add the Drive credentials file

Needed only if you will use the backup command. Skip for now if not.

1. Google Cloud Console → APIs & Services → Credentials →
   Create Credentials → **OAuth client ID** → type **Desktop app**.
2. Download the JSON and save it in the project folder with exactly
   this name:

```
google_credentials.json
```

3. Nothing to edit inside it. It is git-ignored.
4. The first backup opens your browser once for Google consent.
   After that, `google_token.json` (also git-ignored) is created and
   reused silently.

Where backups go: the Drive folder named in `app_config.yaml`:

```yaml
backup:
  drive_folder_name: Sentimentbank Backups
```

Change that name if you want a different Drive folder. The folder is
created if it does not exist. Every backup is a new timestamped file,
`sentimentbank-YYYYMMDD-HHMMSS.db` — nothing is overwritten.

---

## Step 6 — Test from the terminal

From the project folder:

```bash
.venv/bin/python app.py add-source <a YouTube Shorts or video link>
.venv/bin/python app.py run
.venv/bin/python app.py phrases
.venv/bin/python app.py stats
```

- `add-source` stores the link.
- `run` fetches its comments and processes them with the LLM.
- `phrases` shows the phrase bank (sorted by rank).
- If `phrases` shows results, the full pipeline works.

Other useful commands:

```bash
.venv/bin/python app.py sources            # list stored sources
.venv/bin/python app.py source <id>        # one source: its comments + phrases
.venv/bin/python app.py phrase <id>        # one phrase: its comments + sources
.venv/bin/python app.py phrases --sort az  # sort phrases A-Z (also: newest)
.venv/bin/python app.py backup             # upload the database to Drive
.venv/bin/python app.py retry-failed       # retry ALL failed comments (no refetching)
.venv/bin/python app.py retry-failed --source 2   # retry only source #2's failed comments
```

No-key testing: if you have no YouTube key yet, put comments in a text
file (one comment per line) and use:

```bash
.venv/bin/python app.py import-comments <source-id> <file>
.venv/bin/python app.py process
```

---

## Step 7 — Run the Telegram agent and lock it to your chat id

Start it (foreground — leave this terminal running):

```bash
.venv/bin/python telegram_agent.py
```

**First run — get your chat id:**

1. Open Telegram, find your bot, send it any message (for example `hi`).
2. The bot replies with your chat id and runs nothing else. That is
   deliberate: until `allowed_chat_id` is set, no command works for
   anyone.
3. Stop the agent with `Ctrl+C`.
4. In `app_config.yaml`, put that number in:

```yaml
  allowed_chat_id: "741852963"    <-- your number, in quotes
```

5. Start the agent again:

```bash
.venv/bin/python telegram_agent.py
```

Now only your chat can command it. Messages from any other chat are
ignored.

**Commands (send these to the bot):**

```
codeac10 <youtube-link>           process this video / Short
codeac10 --link <youtube-link>    same, with the --link flag
codeac10 --retry-failed [id]      retry failed comments (all, or one source's; no refetching)
codeac10 --backup database        upload the database to Google Drive
```

- A link command replies with a summary: comments pulled, processed,
  failed, phrases in the bank, and the top 5 phrases.
- The backup command replies with the Drive link to the uploaded copy.
- Any other message replies with the list of command formats.
- Stop the agent with `Ctrl+C`. Restarting is safe: it remembers the
  last message it handled (`telegram_state.json`), so old messages are
  never processed twice.

---

## Quick map — what goes in which file

| What | File | Field / place |
|---|---|---|
| Groq (or other LLM) API key | `llm_config.yaml` | `api_key:` inside the `current_model` entry only |
| Which LLM to use | `llm_config.yaml` | `current_model:` at the top |
| YouTube API key | `app_config.yaml` | `youtube.api_key` |
| Telegram bot token | `app_config.yaml` | `telegram.bot_token` |
| Your Telegram chat id | `app_config.yaml` | `telegram.allowed_chat_id` (after Step 7 first run) |
| Trigger word | `app_config.yaml` | `telegram.trigger` (default `codeac10`) |
| Drive backup folder name | `app_config.yaml` | `backup.drive_folder_name` |
| Drive OAuth client file | project folder | saved as `google_credentials.json` |
| Max comments per video | `app_config.yaml` | `youtube.max_comments_per_source` |
| Max phrases per comment | `app_config.yaml` | `processing.max_phrases_per_comment` |
| Database location | `app_config.yaml` | `database.path` (default `sentimentbank.db`) |
| Log level / file / roll size | `app_config.yaml` | `logging.level` / `logging.file` / `logging.max_bytes` / `logging.backup_count` |

Logs: everything is logged at every level to the console and to
`sentimentbank.log`. When that file reaches `max_bytes` (default 1 MB)
it is archived as `sentimentbank.log.1`, older ones shift up, and
`backup_count` (default 5) archives are kept. When something fails,
the log file is the first place to look — and the file to send when
asking for help.

Files you should never commit (already git-ignored):
`llm_config.yaml`, `app_config.yaml`, `google_credentials.json`,
`google_token.json`, `*.db`, `telegram_state.json`.

---

## If something fails

- **"No real API key for model ..."** — the `current_model` entry in
  `llm_config.yaml` still has `dummy-api-key`. See Step 2.
- **"No real YouTube API key ..."** — `youtube.api_key` in
  `app_config.yaml` is still dummy. See Step 3.
- **"No real Telegram bot token ..."** — `telegram.bot_token` is still
  dummy. See Step 4.
- **Bot replies only with a chat id** — `allowed_chat_id` is not set
  yet. See Step 7.
- **Bot does not reply at all** — another program is polling the same
  bot, or the agent is not running. Start it again and check the
  terminal for errors.
- **"Missing google_credentials.json"** on backup — see Step 5.
- **Comments are disabled / quota errors** — the video has comments
  turned off, or the daily YouTube quota is used up; the agent replies
  with the exact reason.
