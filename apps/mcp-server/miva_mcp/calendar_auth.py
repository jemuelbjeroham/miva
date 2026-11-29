"""One-time Google Calendar consent for the bot account (`make calendar-auth`).

Opens Google's consent page (sign in as the MIVA bot account), receives the code on a loopback port, exchanges it
for a refresh token and writes GOOGLE_CALENDAR_REFRESH_TOKEN into .env. The token is never printed.
Needs GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET (OAuth client of type "Desktop app") in .env.
"""

from __future__ import annotations

import re
import secrets
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
from miva_config import settings
from miva_config.config import REPO_ROOT

ENV_KEY = "GOOGLE_CALENDAR_REFRESH_TOKEN"


def upsert_env(path: Path, key: str, value: str) -> None:
    """Set KEY=value in a .env file, replacing an existing line or appending one. Other lines are untouched."""
    text = path.read_text() if path.exists() else ""
    line = f"{key}={value}"
    pattern = re.compile(rf"^{re.escape(key)}=.*$", re.M)
    text = pattern.sub(line, text, count=1) if pattern.search(text) else text.rstrip("\n") + f"\n{line}\n"
    path.write_text(text)


def main() -> int:
    cfg = settings()
    t = cfg.tools
    if not (cfg.google_oauth_client_id and cfg.google_oauth_client_secret):
        print("Set GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET in .env first (see .env.example).")
        return 1
    state = secrets.token_urlsafe(16)
    got: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            q = parse_qs(urlparse(self.path).query)
            got.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"MIVA: Calendar access received. You can close this tab.")

        def log_message(self, *args) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{server.server_port}/"
    url = (
        t.google_oauth_auth_url
        + "?"
        + urlencode(
            {
                "client_id": cfg.google_oauth_client_id,
                "redirect_uri": redirect,
                "response_type": "code",
                "scope": t.calendar_scope,
                "access_type": "offline",
                "prompt": "consent",  # always return a refresh token
                "state": state,
            }
        )
    )
    print("Opening Google consent. Sign in as the MIVA bot account and allow Calendar access.\n" + url)
    webbrowser.open(url)
    while "code" not in got and "error" not in got:
        server.handle_request()
    server.server_close()
    if got.get("state") != state:
        print("State mismatch: ignoring the response.")
        return 1
    if "error" in got:
        print(f"Consent failed: {got['error']}")
        return 1
    r = httpx.post(
        t.google_oauth_token_url,
        data={
            "code": got["code"],
            "client_id": cfg.google_oauth_client_id,
            "client_secret": cfg.google_oauth_client_secret.get_secret_value(),
            "redirect_uri": redirect,
            "grant_type": "authorization_code",
        },
        timeout=20,
    )
    r.raise_for_status()
    token = r.json().get("refresh_token")
    if not token:
        print("Google returned no refresh token. Remove MIVA's access at myaccount.google.com/permissions and retry.")
        return 1
    upsert_env(REPO_ROOT / ".env", ENV_KEY, token)
    print(f"Saved {ENV_KEY} to .env. Restart the MCP server to use it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
