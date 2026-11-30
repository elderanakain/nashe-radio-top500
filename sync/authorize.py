"""One-time sign-in for the owner, run on their Mac: `python3 sync/authorize.py`.

Gets a Spotify refresh token through the Authorization Code flow, stores it and the app's client id and secret as the
GitHub environment secrets the sync job reads, then dry-runs the sync against the live playlist. Needs the `gh` CLI.
"""

import getpass
import hmac
import secrets
import subprocess
import sys
import urllib.parse
import webbrowser
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, HTTPServer

import playlist
from spotify import (
    CSV_PATH,
    MAX_REMOVALS,
    SECRET_VARS,
    Client,
    SignInExpired,
    SpotifyError,
    Transport,
    access_token,
    sync,
    token_request,
    urllib_transport,
)

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
HOST, PORT = "127.0.0.1", 8888  # the redirect URI registered in the Spotify app
REDIRECT_URI = f"http://{HOST}:{PORT}/callback"
SCOPES = "playlist-read-private playlist-modify-public"
REPO = "elderanakain/nashe-radio-top500"
ENVIRONMENT = "spotify"


def authorize_url(client_id: str, state: str) -> str:
    query = {"response_type": "code", "client_id": client_id, "scope": SCOPES, "redirect_uri": REDIRECT_URI, "state": state}
    return f"{AUTHORIZE_URL}?{urllib.parse.urlencode(query)}"


def exchange(code: str, client_id: str, client_secret: str, transport: Transport) -> dict:
    """Trade the authorization code for tokens; the reply carries both an access and a refresh token."""
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI}
    try:
        data = token_request(client_id, client_secret, form, transport)
    except SignInExpired:  # invalid_grant here means Spotify refused the code
        raise SpotifyError("Spotify refused the authorization code (invalid_grant); run the script again") from None
    if "refresh_token" not in data:
        raise SpotifyError("token request failed: the reply carries no refresh token")
    return data


def store_secrets(values: dict[str, str], run: Callable = subprocess.run) -> None:
    """Set each value as an environment secret; it goes to gh on stdin, never into argv."""
    for name, value in values.items():
        run(["gh", "secret", "set", name, "--env", ENVIRONMENT, "--repo", REPO], input=value, text=True, check=True)


class _Callback(BaseHTTPRequestHandler):
    def do_GET(self):
        target = urllib.parse.urlsplit(self.path)
        if target.path != urllib.parse.urlsplit(REDIRECT_URI).path:  # a favicon or stray request is not the reply
            self.send_response(404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Not found.")
            return
        self.server.answered = True
        query = {k: v[0] for k, v in urllib.parse.parse_qs(target.query).items()}
        state = query.get("state", "")
        if not hmac.compare_digest(state.encode(), self.server.state.encode()):
            problem = "the state does not match: this reply did not come from the sign-in this script started"
        elif "error" in query:
            problem = f"Spotify refused the sign-in: {query['error']}"
        elif not query.get("code"):
            problem = "the reply carries no code"
        else:
            problem = None
            self.server.code = query["code"]
        self.server.problem = problem
        page = "Sign-in failed. Return to the terminal." if problem else "Signed in. Return to the terminal."
        self.send_response(400 if problem else 200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(page.encode())

    def log_message(self, *args):  # the request line holds the code
        pass


def wait_for_callback(state: str, opener: Callable[[], object], port: int = PORT) -> str:
    """Serve loopback until one request to /callback has been answered, call opener once the port is bound, and return its code."""
    with HTTPServer((HOST, port), _Callback) as server:
        server.state, server.code, server.problem, server.answered = state, "", None, False
        opener()
        while not server.answered:  # other paths and empty connections do not end the wait
            server.handle_request()
    if server.problem:
        raise SpotifyError(server.problem)
    return server.code


def main(transport: Transport = urllib_transport, run: Callable = subprocess.run) -> int:
    client_id = input("Spotify client id: ").strip()
    client_secret = getpass.getpass("Spotify client secret (hidden): ").strip()
    if not client_id or not client_secret:
        print("error: client id and secret are both needed", file=sys.stderr)
        return 1

    state = secrets.token_urlsafe(16)
    url = authorize_url(client_id, state)
    print(f"Opening the browser to sign in; if it does not open, visit:\n{url}")
    try:
        code = wait_for_callback(state, lambda: webbrowser.open(url))
    except OSError as e:
        print(f"error: cannot listen on {HOST}:{PORT}: {e.strerror or e}", file=sys.stderr)
        return 1
    except SpotifyError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    try:
        tokens = exchange(code, client_id, client_secret, transport)
    except SpotifyError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    values = dict(zip(SECRET_VARS, (client_id, client_secret, tokens["refresh_token"])))
    try:
        store_secrets(values, run)
    except (OSError, subprocess.CalledProcessError) as e:  # CalledProcessError's text is the argv, which holds no value
        print(f"error: gh could not store the secrets: {e}", file=sys.stderr)
        return 1
    print(f"Stored {', '.join(values)} in the {ENVIRONMENT} environment of {REPO}.")

    try:
        _, rows = playlist.read(CSV_PATH)
    except (OSError, ValueError) as e:
        print(f"playlist.csv: {e}", file=sys.stderr)
        return 1
    try:  # the stored secrets are used here the way the sync job will use them
        token, _ = access_token(client_id, client_secret, tokens["refresh_token"], transport)
        lines = sync(Client(token, transport), playlist.PLAYLIST_ID, playlist.uris(rows), dry_run=True, max_removals=MAX_REMOVALS)
    except SignInExpired:
        print("error: Spotify refused the stored refresh token; run the script again", file=sys.stderr)
        return 1
    except SpotifyError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print("Dry run against the live playlist (nothing changed):")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
