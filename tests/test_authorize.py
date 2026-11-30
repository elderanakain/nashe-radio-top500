import base64
import subprocess
import urllib.error
import urllib.parse
from unittest import mock

import pytest

import authorize
from authorize import REDIRECT_URI, SCOPES, authorize_url, code_from, exchange, store_secrets
from fake_spotify import FakeSpotify
from spotify import SpotifyError, urllib_transport

REPO = "elderanakain/nashe-radio-top500"
WORKFLOW = "https://github.com/elderanakain/nashe-radio-top500/actions/workflows/sync.yml"


def test_authorize_url_carries_client_scopes_redirect_and_state():
    url = authorize_url("the-client-id", "st4te")
    parts = urllib.parse.urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == "https://accounts.spotify.com/authorize"
    assert dict(urllib.parse.parse_qsl(parts.query)) == {
        "response_type": "code",
        "client_id": "the-client-id",
        "scope": SCOPES,
        "redirect_uri": REDIRECT_URI,
        "state": "st4te",
    }
    assert SCOPES == "playlist-read-private playlist-modify-public"
    assert REDIRECT_URI == "http://127.0.0.1:8888/callback"


# --- code_from ---


def test_code_from_returns_the_code_of_the_pasted_address():
    assert code_from(f"  {REDIRECT_URI}?code=abc&state=good\n", "good") == "abc"


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("code=abc&state=evil", "the address is not from the sign-in this script started"),
        ("code=abc", "the address is not from the sign-in this script started"),
        ("error=access_denied&state=good", "Spotify refused the sign-in: access_denied"),
        ("state=good", "the address carries no code"),
    ],
    ids=["wrong-state", "no-state", "error", "no-code"],
)
def test_code_from_turns_away_a_bad_address(query, message):
    with pytest.raises(SpotifyError) as e:
        code_from(f"{REDIRECT_URI}?{query}", "good")
    assert str(e.value) == message


# --- exchange ---


def test_exchange_sends_the_code_grant_with_basic_auth():
    fake = FakeSpotify([])
    assert exchange(fake.code, fake.client_id, fake.client_secret, fake)["refresh_token"] == fake.refresh_token
    request = fake.requests[0]
    assert (request.method, request.url) == ("POST", "https://accounts.spotify.com/api/token")
    basic = base64.b64encode(f"{fake.client_id}:{fake.client_secret}".encode()).decode()
    assert request.headers["authorization"] == f"Basic {basic}"
    assert request.headers["content-type"] == "application/x-www-form-urlencoded"


def test_exchange_turns_invalid_grant_into_a_refused_code():
    fake = FakeSpotify([])
    fake.invalid_grant = True
    with pytest.raises(SpotifyError) as e:
        exchange(fake.code, fake.client_id, fake.client_secret, fake)
    assert str(e.value) == "Spotify refused the authorization code; run the script again"


def test_exchange_rejects_a_reply_that_is_not_json_without_the_secret():
    with pytest.raises(SpotifyError) as e:
        exchange("c", "id", "the-secret", lambda *a: (200, {}, b"not json"))
    assert "the-secret" not in str(e.value)


def test_store_secrets_puts_values_on_stdin_only():
    calls = []
    values = {"SPOTIFY_CLIENT_ID": "id-1d", "SPOTIFY_CLIENT_SECRET": "s3cr3t", "SPOTIFY_REFRESH_TOKEN": "r3fr3sh"}
    store_secrets(values, lambda argv, **kw: calls.append((argv, kw)))
    assert [argv for argv, _ in calls] == [["gh", "secret", "set", name, "--env", "spotify", "--repo", REPO] for name in values]
    for (argv, kw), value in zip(calls, values.values()):
        assert (kw["input"], kw["check"]) == (value, True)
        assert value not in argv


# --- main ---


@pytest.fixture
def owner(monkeypatch):
    """The owner at the terminal: types the fake's client id and secret, then pastes the address Spotify redirected to."""
    fake = FakeSpotify([])
    seen = {"opened": [], "runs": [], "query": None}

    def type_in(prompt=""):
        if prompt.startswith("Paste"):
            state = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(seen["opened"][0]).query))["state"]
            return f"{REDIRECT_URI}?{seen['query'] or f'code={fake.code}&state={state}'}"
        return fake.client_id

    monkeypatch.setattr("builtins.input", type_in)
    monkeypatch.setattr(authorize.getpass, "getpass", lambda prompt="": fake.client_secret)
    monkeypatch.setattr(authorize.webbrowser, "open", lambda url: seen["opened"].append(url) or True)
    seen["run"] = lambda argv, **kw: seen["runs"].append((argv, kw))
    return fake, seen


def test_main_stores_the_secrets_and_points_at_the_workflow(owner, capsys):
    fake, seen = owner
    assert authorize.main(transport=fake, run=seen["run"]) == 0

    assert [kw["input"] for _, kw in seen["runs"]] == [fake.client_id, fake.client_secret, fake.refresh_token]
    assert all(fake.client_secret not in argv and fake.refresh_token not in argv for argv, _ in seen["runs"])
    assert len(seen["opened"]) == 1 and fake.client_id in seen["opened"][0]
    out = capsys.readouterr()
    assert out.err == ""
    assert out.out.splitlines()[-2:] == [
        f"Stored SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET, SPOTIFY_REFRESH_TOKEN in the spotify environment of {REPO}.",
        f"Now run the Sync playlist workflow with dry_run ticked: {WORKFLOW}",
    ]
    for secret in (fake.client_secret, fake.refresh_token, fake.access_token, fake.code):
        assert secret not in out.out + out.err


def test_main_needs_both_the_client_id_and_secret(owner, monkeypatch, capsys):
    fake, seen = owner
    monkeypatch.setattr(authorize.getpass, "getpass", lambda prompt="": "  ")
    assert authorize.main(transport=fake, run=seen["run"]) == 1
    assert capsys.readouterr().err == "error: client id and secret are both needed\n"
    assert seen["opened"] == [] and fake.requests == []


def test_main_stops_before_the_exchange_when_the_address_is_wrong(owner, capsys):
    fake, seen = owner
    seen["query"] = f"code={fake.code}&state=evil"
    assert authorize.main(transport=fake, run=seen["run"]) == 1
    assert capsys.readouterr().err == "error: the address is not from the sign-in this script started\n"
    assert fake.requests == [] and seen["runs"] == []


def test_main_reports_a_network_failure_during_the_exchange(owner, capsys):
    _, seen = owner
    with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
        assert authorize.main(transport=urllib_transport, run=seen["run"]) == 1
    assert seen["runs"] == []
    assert capsys.readouterr().err == "error: POST accounts.spotify.com/api/token: offline\n"


def test_main_reports_a_failed_gh_without_the_secret(owner, capsys):
    fake, _ = owner

    def failing(argv, **kw):
        raise subprocess.CalledProcessError(1, argv)

    assert authorize.main(transport=fake, run=failing) == 1
    err = capsys.readouterr().err
    assert err.startswith("error: Command ") and "SPOTIFY_CLIENT_ID" in err
    for secret in (fake.client_secret, fake.refresh_token, fake.access_token):
        assert secret not in err
