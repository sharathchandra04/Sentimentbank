"""Back the SQLite database up to Google Drive.

Used by the Telegram command  codeac10 --backup database  and by
`python app.py backup`.

The agent runs on your own machine, so it uses YOUR Google Drive access,
not Muse's: a one-time OAuth consent in your browser, then a cached
token. Setup (once):

  1. In Google Cloud Console (the same project as your YouTube key):
     APIs & Services -> Credentials -> Create Credentials ->
     OAuth client ID -> Desktop app -> Download JSON.
  2. Save that file as google_credentials.json in this project folder
     (the name is set in app_config.yaml; the file is git-ignored).
  3. Run a backup. The first time, your browser opens for consent;
     after that, google_token.json (also git-ignored) is reused and
     refreshed silently.

Backups go to a folder named by app_config.yaml
(backup.drive_folder_name, default "Sentimentbank Backups") in your
Drive root -- created if it does not exist. Each backup is a new,
timestamped copy: sentimentbank-YYYYMMDD-HHMMSS.db. Nothing is ever
overwritten or deleted in Drive.

Only the Python standard library is used.
"""

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import app_config

DRIVE_API = "https://www.googleapis.com/drive/v3"
UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
SCOPE = "https://www.googleapis.com/auth/drive.file"

logger = logging.getLogger(__name__)
FOLDER_MIME = "application/vnd.google-apps.folder"


# --------------------------------------------------------------------------
# OAuth: cached token -> refresh -> one-time browser consent
# --------------------------------------------------------------------------

def _load_client(config):
    credentials_path = app_config.backup_file_path(config, "credentials_file")
    if not credentials_path.exists():
        raise ValueError(
            f"Missing {credentials_path.name}. Download an OAuth client JSON "
            "(Google Cloud Console -> Credentials -> OAuth client ID -> Desktop app) "
            f"and save it as {credentials_path.name} in the project folder. "
            "See drive_backup.py for the full steps."
        )
    data = json.loads(credentials_path.read_text(encoding="utf-8"))
    client = data.get("installed") or data.get("web") or {}
    if not client.get("client_id") or not client.get("client_secret"):
        raise ValueError(f"{credentials_path.name} has no client_id / client_secret in it.")
    return client


def _load_token(config):
    token_path = app_config.backup_file_path(config, "token_file")
    if token_path.exists():
        try:
            return json.loads(token_path.read_text(encoding="utf-8"))
        except ValueError:
            return None
    return None


def _save_token(config, token):
    token_path = app_config.backup_file_path(config, "token_file")
    token_path.write_text(json.dumps(token), encoding="utf-8")
    try:
        token_path.chmod(0o600)
    except OSError:
        pass


def _post_form(url, fields):
    data = urllib.parse.urlencode(fields).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST")
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Google token request failed (HTTP {error.code}): {detail}") from error


def _exchange_code(client, code, redirect_uri):
    return _post_form(TOKEN_URL, {
        "code": code, "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "redirect_uri": redirect_uri, "grant_type": "authorization_code",
    })


def _refresh(client, refresh_token):
    return _post_form(TOKEN_URL, {
        "refresh_token": refresh_token, "client_id": client["client_id"],
        "client_secret": client["client_secret"], "grant_type": "refresh_token",
    })


def _consent_for_code(client):
    """Open the browser for Google consent and catch the code on a local
    loopback server. Returns (code, redirect_uri)."""
    captured = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" in params:
                captured["code"] = params["code"][0]
                body = b"Sentimentbank: Drive access granted. You can close this tab."
            else:
                body = b"Sentimentbank: no code received. You can close this tab."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{port}/"
    auth_url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect_uri,
        "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent",
    })
    print("Opening your browser for Google Drive consent...")
    print(f"If it does not open, visit:\n{auth_url}")
    webbrowser.open(auth_url)
    server.timeout = 300
    server.handle_request()
    server.server_close()
    if "code" not in captured:
        raise RuntimeError("Drive consent did not complete (no code received in 5 minutes).")
    return captured["code"], redirect_uri


def get_access_token(config):
    """Return a valid Drive access token, from cache, refresh, or consent."""
    client = _load_client(config)
    token = _load_token(config)
    if token and token.get("access_token") and token.get("expires_at", 0) > time.time() + 60:
        return token["access_token"]
    if token and token.get("refresh_token"):
        refreshed = _refresh(client, token["refresh_token"])
        token = {**token, **refreshed}
    else:
        code, redirect_uri = _consent_for_code(client)
        token = _exchange_code(client, code, redirect_uri)
    token["expires_at"] = time.time() + int(token.get("expires_in", 3600))
    _save_token(config, token)
    return token["access_token"]


# --------------------------------------------------------------------------
# Drive calls
# --------------------------------------------------------------------------

def _drive_request(method, url, access_token, body=None, content_type=None):
    request = urllib.request.Request(url, data=body, method=method)
    request.add_header("Authorization", f"Bearer {access_token}")
    if content_type:
        request.add_header("Content-Type", content_type)
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            text = response.read().decode("utf-8")
            return json.loads(text) if text else {}
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"Drive request failed (HTTP {error.code}): {detail}") from error


def find_or_create_folder(access_token, folder_name):
    query = urllib.parse.urlencode({
        "q": f"name = '{folder_name}' and mimeType = '{FOLDER_MIME}' and trashed = false",
        "fields": "files(id,name)",
    })
    result = _drive_request("GET", f"{DRIVE_API}/files?{query}", access_token)
    files = result.get("files", [])
    if files:
        return files[0]["id"]
    created = _drive_request(
        "POST", f"{DRIVE_API}/files", access_token,
        body=json.dumps({"name": folder_name, "mimeType": FOLDER_MIME}).encode("utf-8"),
        content_type="application/json",
    )
    return created["id"]


def upload_file(access_token, local_path, drive_name, folder_id):
    """Multipart upload of one file into the folder. Returns the Drive
    file dict (id, name, webViewLink)."""
    metadata = {"name": drive_name, "parents": [folder_id]}
    boundary = "sentimentbank-backup-boundary"
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        + json.dumps(metadata)
        + f"\r\n--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + Path(local_path).read_bytes() + f"\r\n--{boundary}--\r\n".encode("utf-8")
    created = _drive_request(
        "POST", f"{UPLOAD_API}/files?uploadType=multipart&fields=id,name,webViewLink",
        access_token, body=body,
        content_type=f"multipart/related; boundary={boundary}",
    )
    return created


# --------------------------------------------------------------------------
# The backup itself
# --------------------------------------------------------------------------

def backup_database(config=None, db_path=None):
    """Upload a timestamped copy of the database to the Drive folder.
    Returns {name, folder_name, web_view_link, size_bytes}."""
    if config is None:
        config = app_config.load_app_config()
    if db_path is None:
        db_path = app_config.database_path(config)
    db_file = Path(db_path)
    if not db_file.exists():
        raise ValueError(f"Database file not found: {db_file}")
    folder_name = config["backup"]["drive_folder_name"]
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    drive_name = f"sentimentbank-{stamp}.db"
    access_token = get_access_token(config)
    folder_id = find_or_create_folder(access_token, folder_name)
    uploaded = upload_file(access_token, db_file, drive_name, folder_id)
    logger.info("Backed up %s (%d bytes) to Drive folder '%s'",
                drive_name, db_file.stat().st_size, folder_name)
    return {
        "name": drive_name,
        "folder_name": folder_name,
        "web_view_link": uploaded.get("webViewLink"),
        "size_bytes": db_file.stat().st_size,
    }
