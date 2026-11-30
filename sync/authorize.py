"""One-time sign-in for the owner, run on their Mac: `python3 sync/authorize.py`.

Gets a Spotify refresh token through the Authorization Code flow and stores it and the app's client id and secret as
the GitHub environment secrets the sync job reads. Needs the `gh` CLI.
"""

import getpass
import secrets
import subprocess
import sys
import urllib.parse
import webbrowser
from collections.abc import Callable

from spotify import SECRET_VARS, SignInExpired, SpotifyError, Transport, token_request, urllib_transport

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
REDIRECT_URI = "http://127.0.0.1:8888/callback"  # registered in the Spotify app; nothing listens there
SCOPES = "playlist-read-private playlist-modify-public"
REPO = "elderanakain/nashe-radio-top500"
ENVIRONMENT = "spotify"


def authorize_url(client_id: str, state: str) -> str:
    query = {"response_type": "code", "client_id": client_id, "scope": SCOPES, "redirect_uri": REDIRECT_URI, "state": state}
    return f"{AUTHORIZE_URL}?{urllib.parse.urlencode(query)}"


def code_from(pasted: str, state: str) -> str:
    """Return the code from the address Spotify redirected to; the messages never repeat the address."""
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(pasted.strip()).query))
    if query.get("state") != state:
        raise SpotifyError("the address is not from the sign-in this script started")
    if "error" in query:
        raise SpotifyError(f"Spotify refused the sign-in: {query['error']}")
    if not query.get("code"):
        raise SpotifyError("the address carries no code")
    return query["code"]


def exchange(code: str, client_id: str, client_secret: str, transport: Transport) -> dict:
    """Trade the authorization code for tokens; the reply carries both an access and a refresh token."""
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI}
    try:
        return token_request(client_id, client_secret, form, transport)
    except SignInExpired:  # invalid_grant here means Spotify refused the code
        raise SpotifyError("Spotify refused the authorization code; run the script again") from None


def store_secrets(values: dict[str, str], run: Callable = subprocess.run) -> None:
    """Set each value as an environment secret; it goes to gh on stdin, never into argv."""
    for name, value in values.items():
        run(["gh", "secret", "set", name, "--env", ENVIRONMENT, "--repo", REPO], input=value, text=True, check=True)


def main(transport: Transport = urllib_transport, run: Callable = subprocess.run) -> int:
    client_id = input("Spotify client id: ").strip()
    client_secret = getpass.getpass("Spotify client secret (hidden): ").strip()
    if not client_id or not client_secret:
        print("error: client id and secret are both needed", file=sys.stderr)
        return 1

    state = secrets.token_urlsafe(16)
    url = authorize_url(client_id, state)
    print(f"Opening Spotify's sign-in page; if it does not open, visit:\n{url}")
    webbrowser.open(url)
    print("After you approve, the browser says it cannot connect to 127.0.0.1; its address bar holds what to paste.")
    try:
        code = code_from(input("Paste the address: "), state)
        tokens = exchange(code, client_id, client_secret, transport)
        values = dict(zip(SECRET_VARS, (client_id, client_secret, tokens["refresh_token"])))
        store_secrets(values, run)
    except (OSError, SpotifyError, subprocess.CalledProcessError) as e:  # CalledProcessError's text is the argv
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"Stored {', '.join(values)} in the {ENVIRONMENT} environment of {REPO}.")
    print(f"Now run the Sync playlist workflow with dry_run ticked: https://github.com/{REPO}/actions/workflows/sync.yml")
    return 0


if __name__ == "__main__":
    sys.exit(main())
