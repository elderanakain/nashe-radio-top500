import base64
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

import pytest

import authorize
from authorize import REDIRECT_URI, SCOPES, authorize_url, exchange, store_secrets
from fake_spotify import FakeSpotify
from spotify import TOKEN_URL, SpotifyError, urllib_transport

CLIENT_ID = "the-client-id"
CLIENT_SECRET = "the-client-secret-value"
REFRESH = "the-refresh-token-value"
ACCESS = "the-access-token-value"
REPO = "elderanakain/nashe-radio-top500"


def test_authorize_url_carries_client_scopes_redirect_and_state():
    url = authorize_url(CLIENT_ID, "st4te")
    parts = urllib.parse.urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == "https://accounts.spotify.com/authorize"
    assert dict(urllib.parse.parse_qsl(parts.query)) == {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "scope": SCOPES,
        "redirect_uri": REDIRECT_URI,
        "state": "st4te",
    }
    assert SCOPES == "playlist-read-private playlist-modify-public"
    assert REDIRECT_URI == "http://127.0.0.1:8888/callback"


def test_exchange_sends_the_code_grant_with_basic_auth():
    seen = []

    def transport(method, url, headers, body):
        seen.append((method, url, headers, body))
        return 200, {}, b'{"access_token": "a", "refresh_token": "r"}'

    assert exchange("the-code", CLIENT_ID, CLIENT_SECRET, transport) == {"access_token": "a", "refresh_token": "r"}
    method, url, headers, body = seen[0]
    assert (method, url) == ("POST", "https://accounts.spotify.com/api/token")
    assert headers["Authorization"] == "Basic " + base64.b64encode(f"{CLIENT_ID}:{CLIENT_SECRET}".encode()).decode()
    assert headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert dict(urllib.parse.parse_qsl(body.decode())) == {
        "grant_type": "authorization_code",
        "code": "the-code",
        "redirect_uri": REDIRECT_URI,
    }


@pytest.mark.parametrize(
    "reply",
    [
        (400, b'{"error": "invalid_grant"}'),
        (200, b'{"access_token": "a"}'),  # no refresh token: nothing to store
        (200, b"not json"),
    ],
)
def test_exchange_rejects_a_reply_without_both_tokens(reply):
    with pytest.raises(SpotifyError) as e:
        exchange("c", CLIENT_ID, CLIENT_SECRET, lambda *a: (reply[0], {}, reply[1]))
    assert CLIENT_SECRET not in str(e.value)


def test_store_secrets_puts_values_on_stdin_only():
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))

    values = {"SPOTIFY_CLIENT_ID": CLIENT_ID, "SPOTIFY_CLIENT_SECRET": CLIENT_SECRET, "SPOTIFY_REFRESH_TOKEN": REFRESH}
    store_secrets(values, run)

    assert [argv for argv, _ in calls] == [
        ["gh", "secret", "set", name, "--env", "spotify", "--repo", REPO] for name in values
    ]
    for (argv, kw), value in zip(calls, values.values()):
        assert kw["input"] == value
        assert kw["check"] is True
        assert value not in argv


# --- the callback ---


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serve(state, query, before=lambda port: None):
    """Run wait_for_callback on a free loopback port, run before(port), send one GET to /callback, return (code, error, status, body)."""
    port = free_port()
    ready = threading.Event()
    box = {}

    def server():
        try:
            box["code"] = authorize.wait_for_callback(state, ready.set, port=port)
        except SpotifyError as e:
            box["error"] = e

    t = threading.Thread(target=server)
    t.start()
    assert ready.wait(5)
    before(port)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/callback?{query}", timeout=5) as r:
            status, body = r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read().decode()
    t.join(5)
    return box.get("code"), box.get("error"), status, body


def test_callback_returns_the_code_for_the_right_state():
    code, error, status, body = serve("good", "code=abc&state=good")
    assert (code, error, status) == ("abc", None, 200)
    assert "terminal" in body


def test_callback_ignores_a_stray_path_and_an_empty_connection():
    seen = []

    def stray(port):
        socket.create_connection(("127.0.0.1", port), timeout=5).close()  # a browser's speculative connection
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/favicon.ico", timeout=5)
        except urllib.error.HTTPError as e:
            seen.append(e.code)

    code, error, status, _ = serve("good", "code=abc&state=good", before=stray)
    assert seen == [404]
    assert (code, error, status) == ("abc", None, 200)


def test_callback_turns_away_a_wrong_state():
    code, error, status, body = serve("good", "code=abc&state=evil")
    assert code is None
    assert isinstance(error, SpotifyError)
    assert status == 400


def test_callback_turns_away_an_error_parameter():
    code, error, _, _ = serve("good", "error=access_denied&state=good")
    assert code is None
    assert "access_denied" in str(error)


def test_callback_turns_away_a_missing_code():
    code, error, _, _ = serve("good", "state=good")
    assert code is None
    assert isinstance(error, SpotifyError)


# --- main ---


@pytest.fixture
def stubbed(monkeypatch):
    stubs = {"opened": [], "waits": [], "runs": []}
    monkeypatch.setattr("builtins.input", lambda prompt="": CLIENT_ID)
    monkeypatch.setattr(authorize.getpass, "getpass", lambda prompt="": CLIENT_SECRET)

    def wait(state, opener, **kw):
        stubs["waits"].append(state)
        opener()
        return "the-code"

    monkeypatch.setattr(authorize, "wait_for_callback", wait)
    monkeypatch.setattr(authorize.webbrowser, "open", lambda url: stubs["opened"].append(url) or True)
    return stubs


def test_main_stores_the_secrets_and_prints_only_the_dry_run(stubbed, capsys):
    fake = FakeSpotify([])
    fake.client_id, fake.client_secret = CLIENT_ID, CLIENT_SECRET
    fake.refresh_token, fake.access_token = REFRESH, ACCESS
    grants = []

    def transport(method, url, headers, body):
        if url == TOKEN_URL:
            grant = dict(urllib.parse.parse_qsl(body.decode()))
            grants.append(grant["grant_type"])
            if grant["grant_type"] == "authorization_code":
                return 200, {}, f'{{"access_token": "exchange-token", "refresh_token": "{REFRESH}"}}'.encode()
            return fake(method, url, headers, body)  # the refresh grant, as the sync job will send it
        assert headers["Authorization"] == f"Bearer {ACCESS}"
        return fake(method, url, headers, body)

    runs = []
    assert authorize.main(transport=transport, run=lambda argv, **kw: runs.append((argv, kw))) == 0

    assert grants == ["authorization_code", "refresh_token"]  # the dry run uses the stored pair, not the exchange's token
    assert [kw["input"] for _, kw in runs] == [CLIENT_ID, CLIENT_SECRET, REFRESH]
    assert all(CLIENT_SECRET not in argv and REFRESH not in argv for argv, _ in runs)
    assert len(stubbed["opened"]) == 1 and CLIENT_ID in stubbed["opened"][0]
    state = stubbed["waits"][0]
    assert f"state={state}" in stubbed["opened"][0]

    out = capsys.readouterr()
    shown = out.out + out.err
    for secret in (CLIENT_SECRET, ACCESS, REFRESH):
        assert secret not in shown
    assert "added at 1" in shown  # the dry run against the empty playlist


def test_main_keeps_the_stored_secrets_when_the_dry_run_fails(stubbed, capsys):
    def transport(method, url, headers, body):
        if url == TOKEN_URL:
            return 200, {}, f'{{"access_token": "{ACCESS}", "refresh_token": "{REFRESH}"}}'.encode()
        return 403, {}, b'{"error": {"message": "Forbidden"}}'

    runs = []
    assert authorize.main(transport=transport, run=lambda argv, **kw: runs.append(argv)) == 1
    assert len(runs) == 3
    shown = "".join(capsys.readouterr())
    assert "Forbidden" in shown
    for secret in (CLIENT_SECRET, ACCESS, REFRESH):
        assert secret not in shown


def test_main_stops_before_storing_when_the_callback_fails(stubbed, monkeypatch, capsys):
    def wait(state, opener, **kw):
        raise SpotifyError("state does not match")

    monkeypatch.setattr(authorize, "wait_for_callback", wait)
    runs = []
    assert authorize.main(transport=lambda *a: pytest.fail("no request"), run=lambda *a, **kw: runs.append(a)) == 1
    assert runs == []
    assert "state does not match" in "".join(capsys.readouterr())


def test_main_reports_a_network_failure_during_the_exchange(stubbed, capsys):
    runs = []
    with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
        assert authorize.main(transport=urllib_transport, run=lambda *a, **kw: runs.append(a)) == 1
    assert runs == []
    assert capsys.readouterr().err == "error: POST accounts.spotify.com/api/token: offline\n"  # not "cannot listen"


def test_main_reports_a_network_failure_during_the_dry_run(stubbed, capsys):
    def transport(method, url, headers, body):
        if dict(urllib.parse.parse_qsl(body.decode())).get("grant_type") == "authorization_code":
            return 200, {}, f'{{"access_token": "{ACCESS}", "refresh_token": "{REFRESH}"}}'.encode()
        return urllib_transport(method, url, headers, body)  # the refresh grant finds the network down

    runs = []
    with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
        assert authorize.main(transport=transport, run=lambda argv, **kw: runs.append(argv)) == 1
    assert len(runs) == 3
    assert capsys.readouterr().err == "error: POST accounts.spotify.com/api/token: offline\n"  # not "playlist.csv: ..."


def test_csv_path_is_the_repo_root_playlist():
    assert authorize.CSV_PATH.name == "playlist.csv"
    assert authorize.CSV_PATH.parent.name != "sync"
    assert authorize.CSV_PATH.exists()
