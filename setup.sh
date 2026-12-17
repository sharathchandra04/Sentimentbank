#!/usr/bin/env bash
# Sentimentbank -- one-time project setup.
#
# Run it once after cloning, from inside the project folder:
#   bash setup.sh
#
# It does everything mechanical: checks Python, creates a virtual
# environment, installs the one dependency, creates your config files
# from the examples (never overwriting ones you already filled in),
# creates the SQLite database, and runs the tests.
#
# It never asks for secrets and never prompts. When it finishes it lists
# exactly which config values are still dummy values, so you know what
# to fill in -- in the files, not in the terminal.

set -e
cd "$(dirname "$0")"

echo "== Sentimentbank setup =="

# 1. Python 3.10 or newer
if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 not found. Install Python 3.10+ first."
    exit 1
fi
python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    raise SystemExit(f"Python 3.10+ is required, found {sys.version.split()[0]}")
print(f"Python {sys.version.split()[0]} OK")
PY

# 2. Virtual environment + the one dependency (PyYAML)
if [ ! -d .venv ]; then
    python3 -m venv .venv
    echo "Created .venv"
fi
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -r requirements.txt
echo "Dependencies installed (PyYAML)"

# 3. Config files from the examples -- only when missing, never overwrite
for pair in "llm_config.example.yaml llm_config.yaml" "app_config.example.yaml app_config.yaml"; do
    set -- $pair
    if [ ! -f "$2" ]; then
        cp "$1" "$2"
        echo "Created $2 from $1"
    else
        echo "$2 already exists -- left as it is"
    fi
done
chmod 600 llm_config.yaml app_config.yaml 2>/dev/null || true

# 4. Create the database (tables only; safe to re-run)
.venv/bin/python - <<'PY'
import app_config, db
connection = db.connect(app_config.database_path())
print("Database ready:", app_config.database_path())
print("Stats:", db.stats(connection))
PY

# 5. Run the whole test suite (offline, no keys needed)
echo "Running tests..."
.venv/bin/python -m unittest discover -p "test_*.py"

# 6. Report what is still a dummy value, plainly
echo ""
echo "== Still to fill in (dummy values found) =="
missing=0
if grep -q "api_key: dummy-api-key" llm_config.yaml; then
    echo "- llm_config.yaml: every model still has api_key: dummy-api-key."
    echo "  Fill in the key for the model named by current_model (only that one is needed)."
    missing=1
fi
if grep -q "api_key: dummy-api-key" app_config.yaml; then
    echo "- app_config.yaml: youtube.api_key is still dummy-api-key (needed for 'fetch' / 'run')."
    missing=1
fi
if grep -q "bot_token: dummy-bot-token" app_config.yaml; then
    echo "- app_config.yaml: telegram.bot_token is still dummy-bot-token (needed only for telegram_agent.py)."
    missing=1
fi
if grep -q 'allowed_chat_id: ""' app_config.yaml; then
    echo "- app_config.yaml: telegram.allowed_chat_id is empty (required before Telegram commands run)."
    echo "  Start telegram_agent.py once and message the bot: it replies with your chat id. Fill it in and restart."
    missing=1
fi
if [ ! -f google_credentials.json ]; then
    echo "- google_credentials.json is missing (needed only for the Drive backup command)."
    echo "  Download an OAuth client JSON (Desktop app) from Google Cloud Console and save it under that name."
    missing=1
fi
if [ "$missing" -eq 0 ]; then
    echo "None -- all keys are filled in."
fi

echo ""
echo "== Ready =="
echo "Use the venv python, for example:"
echo "  .venv/bin/python app.py add-source <youtube-link>"
echo "  .venv/bin/python app.py run"
echo "  .venv/bin/python telegram_agent.py     # optional, leave running"
echo "Stop the Telegram agent with Ctrl+C."
