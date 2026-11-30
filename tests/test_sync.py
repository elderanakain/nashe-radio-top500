import csv
import io
import random
import urllib.error
from unittest import mock

import pytest

import spotify
from fake_spotify import FakeSpotify, apply
from playlist import HEADER, PLAYLIST_ID
from spotify import Add, Client, Move, Remove, SignInExpired, SpotifyError, access_token, describe, plan, removals, sync

REAL_TRANSPORT = spotify.urllib_transport  # the env fixture replaces it on the module
EXPIRED = "Spotify sign-in expired: run python3 sync/authorize.py, then re-run this job"


def ids(n, start=0):
    return [f"spotify:track:{i:022d}" for i in range(start, start + n)]


def client_for(fake, sleeps=None):
    sleeps = [] if sleeps is None else sleeps
    return Client(fake.access_token, fake, sleeps.append)


def run(fake, target, **kw):
    kw = {"dry_run": False, "max_removals": 10} | kw
    return sync(client_for(fake), PLAYLIST_ID, target, **kw)


# --- access_token ---


def test_access_token_sends_basic_auth_and_a_refresh_grant():
    fake = FakeSpotify([])
    assert access_token(fake.client_id, fake.client_secret, fake.refresh_token, fake) == fake.access_token
    assert fake.requests[0].url == "https://accounts.spotify.com/api/token"


def test_invalid_grant_raises_sign_in_expired_with_the_expiry_line():
    fake = FakeSpotify([])
    fake.invalid_grant = True
    with pytest.raises(SignInExpired) as e:
        access_token(fake.client_id, fake.client_secret, fake.refresh_token, fake)
    assert isinstance(e.value, SpotifyError)
    assert str(e.value) == EXPIRED


def test_another_token_error_is_a_spotify_error_without_the_secret():
    fake = FakeSpotify([])
    with pytest.raises(SpotifyError) as e:
        access_token(fake.client_id, "wrong-secret", fake.refresh_token, fake)
    assert "wrong-secret" not in str(e.value)


# --- reading ---


def test_items_reads_120_through_three_pages():
    fake = FakeSpotify(ids(120))
    assert client_for(fake).items(PLAYLIST_ID) == ids(120)
    reads = [r.url for r in fake.requests]
    assert len(reads) == 3
    assert all("market" not in u and "limit=50" in u for u in reads)


def test_a_relinked_item_reads_as_its_linked_from_uri():
    fake = FakeSpotify(ids(3))
    fake.relinked[ids(3)[1]] = ids(1, start=900)[0]
    assert client_for(fake).items(PLAYLIST_ID) == ids(3)


@pytest.mark.parametrize(
    "entry",
    [
        {"added_at": "x", "is_local": False, "item": None},
        {"added_at": "x", "is_local": True, "item": {"id": None, "uri": "spotify:local:a:b:c:1", "type": "track"}},
        {"added_at": "x", "is_local": False, "item": {"id": "e" * 22, "uri": "spotify:episode:" + "e" * 22, "type": "episode"}},
    ],
)
def test_a_null_local_or_non_track_item_stops_the_run(entry):
    fake = FakeSpotify(ids(5))
    fake.raw[2] = entry
    with pytest.raises(SpotifyError, match="position 3 has no track id"):
        client_for(fake).items(PLAYLIST_ID)


def test_a_uri_twice_in_the_playlist_stops_the_run():
    fake = FakeSpotify(ids(4) + [ids(4)[1]])
    with pytest.raises(SpotifyError, match=f"position 5: {ids(4)[1]} is in the playlist twice"):
        run(fake, ids(4))
    assert fake.writes == []


# --- retries ---


def test_a_429_sleeps_for_retry_after_and_succeeds():
    fake = FakeSpotify(ids(3))
    fake.throttle, fake.retry_after = 1, 2
    sleeps = []
    assert client_for(fake, sleeps).items(PLAYLIST_ID) == ids(3)
    assert sleeps == [2]


def test_five_429s_in_a_row_raise():
    fake = FakeSpotify(ids(3))
    fake.throttle = 5
    sleeps = []
    with pytest.raises(SpotifyError, match="429"):
        client_for(fake, sleeps).items(PLAYLIST_ID)
    assert len(sleeps) == 4


def test_a_retry_after_of_hours_raises_instead_of_sleeping():
    fake = FakeSpotify(ids(3))
    fake.throttle, fake.retry_after = 1, 21600
    sleeps = []
    with pytest.raises(SpotifyError):
        client_for(fake, sleeps).items(PLAYLIST_ID)
    assert sleeps == []


def test_a_rejected_edit_is_a_spotify_error_with_spotifys_message():
    fake = FakeSpotify(ids(3))
    with pytest.raises(SpotifyError, match="answered HTTP 400: 101 uris in one call"):
        client_for(fake).edit(PLAYLIST_ID, Add(tuple(ids(101, start=500)), 0))


# --- sync ---


def test_equal_lists_need_no_write_and_say_so():
    fake = FakeSpotify(ids(60))
    assert run(fake, ids(60)) == ["no changes"]
    assert fake.writes == []


def test_one_changed_row_is_one_post_and_one_delete():
    current = ids(500)
    new = "spotify:track:" + "n" * 22
    target = current[:205] + [new] + current[206:]
    fake = FakeSpotify(current)
    lines = run(fake, target)
    assert [w.method for w in fake.writes] == ["DELETE", "POST"]
    assert fake.items == target
    assert lines == [f"removed: {current[205]}", f"added at 206: {new}"]


def test_each_edit_sends_its_body():
    current = ids(5)
    new = "spotify:track:" + "n" * 22
    fake = FakeSpotify(current)
    run(fake, [current[4], new] + current[1:4])  # remove 0, move 4 to the front, add new
    assert [(w.method, w.json) for w in fake.writes] == [
        ("DELETE", {"items": [{"uri": current[0]}]}),
        ("PUT", {"range_start": 3, "insert_before": 0}),
        ("POST", {"uris": [new], "position": 1}),
    ]


def test_a_dry_run_sends_no_write_and_gives_the_same_lines():
    current = ids(40)
    target = current[:10] + current[11:] + [current[10]] + ids(2, start=900)
    fake = FakeSpotify(current)
    dry = run(fake, target, dry_run=True)
    assert fake.writes == [] and fake.items == current
    assert run(fake, target) == dry
    assert fake.items == target


def test_eleven_removals_stop_before_any_write_and_the_limit_can_be_raised():
    current = ids(30)
    target = current[11:]
    fake = FakeSpotify(current)
    with pytest.raises(SpotifyError) as e:
        run(fake, target)
    assert str(e.value) == (
        "11 removals exceed the limit of 10; nothing was changed. "
        "If they are intended, run the Sync playlist workflow by hand with max_removals 11"
    )
    assert fake.writes == []
    run(fake, target, max_removals=11)
    assert fake.items == target


def test_ten_removals_are_allowed():
    fake = FakeSpotify(ids(30))
    run(fake, ids(30)[10:])
    assert fake.items == ids(30)[10:]


def test_removals_counts_uris_across_batches():
    assert removals(plan(ids(250), ids(3))) == 247
    assert removals([Add(tuple(ids(2)), 0), Move(0, 2, ids(1)[0])]) == 0


# --- describe ---


def test_describe_gives_one_line_per_edit_kind_with_target_positions():
    current = ids(10)
    new = "spotify:track:" + "n" * 22
    target = [current[1], new] + current[2:9] + [current[0]]  # removes current[9], moves 0 to the end, adds new
    lines = describe(plan(current, target), target)
    assert lines == [f"removed: {current[9]}", f"added at 2: {new}", f"moved to 10: {current[0]}"]


def test_describe_no_edits_is_no_changes():
    assert describe([], ids(3)) == ["no changes"]


def test_describe_names_the_moved_uri_for_random_plans():
    for seed in range(100):
        rng = random.Random(seed)
        current = rng.sample(ids(40), 30)
        target = rng.sample(current, 25) + rng.sample(ids(10, start=100), 3)
        rng.shuffle(target)
        edits = plan(current, target)
        lines = describe(edits, target)
        items = list(current)
        expected = []
        for edit in edits:
            before = items
            items = apply(items, edit)
            if isinstance(edit, Move):
                moved = before[edit.range_start]
                expected.append(f"moved to {target.index(moved) + 1}: {moved}")
            elif isinstance(edit, Add):
                expected += [f"added at {target.index(u) + 1}: {u}" for u in edit.uris]
            else:
                expected += [f"removed: {u}" for u in edit.uris]
        assert lines == (expected or ["no changes"]), seed


# --- the transport ---


def test_urllib_transport_returns_http_errors_as_values():
    def error(code, headers):
        return urllib.error.HTTPError("https://x", code, "msg", headers, io.BytesIO(b'{"e": 1}'))

    with mock.patch("urllib.request.urlopen", side_effect=[error(404, {}), error(429, {"Retry-After": "1"})]) as urlopen:
        status, _, body = spotify.urllib_transport("GET", "https://x", {"Authorization": "Bearer t"}, None)
        assert (status, body) == (404, b'{"e": 1}')
        status, headers, _ = spotify.urllib_transport("POST", "https://x", {}, b"{}")
        assert (status, headers["Retry-After"]) == (429, "1")
    request = urlopen.call_args_list[0].args[0]
    assert request.get_header("User-agent") == "nashe-radio-top500-sync"
    assert request.get_header("Authorization") == "Bearer t"


@pytest.mark.parametrize("failure", [urllib.error.URLError("offline"), TimeoutError("timed out"), ConnectionResetError("reset")])
def test_urllib_transport_turns_a_network_failure_into_a_spotify_error(failure):
    url = "https://api.spotify.com/v1/playlists/p/items?limit=50&access_token=hush"
    with mock.patch("urllib.request.urlopen", side_effect=failure):
        with pytest.raises(SpotifyError) as e:
            spotify.urllib_transport("POST", url, {}, b"secret-body")
    text = str(e.value)
    assert text.startswith("POST api.spotify.com/v1/playlists/p/items: ")
    assert "hush" not in text and "secret-body" not in text


# --- main ---

SECRETS = ("client-secret-s3cr3t", "refresh-token-r3fr3sh", "access-token-4cc355")


def write_csv(path, uris):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        for i, uri in enumerate(uris, start=1):
            w.writerow([i, f"Song {i}", f"Track {i}", uri.rsplit(":", 1)[-1]])


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A CSV of 500 rows, the fake as the default transport, the environment main reads, and no job summary."""
    target = ids(500)
    fake = FakeSpotify(target)
    write_csv(tmp_path / "playlist.csv", target)
    monkeypatch.setattr(spotify, "CSV_PATH", tmp_path / "playlist.csv")
    monkeypatch.setattr(spotify, "urllib_transport", fake)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    environ = {
        "SPOTIFY_CLIENT_ID": fake.client_id,
        "SPOTIFY_CLIENT_SECRET": fake.client_secret,
        "SPOTIFY_REFRESH_TOKEN": fake.refresh_token,
    }
    return fake, target, environ, tmp_path


def test_main_prints_the_lines_without_a_summary_file(env, capsys):
    fake, target, environ, _ = env
    fake.items = target[:5] + target[6:]
    assert spotify.main(environ) == 0
    assert capsys.readouterr().out.splitlines() == [f"added at 6: {target[5]}"]
    assert fake.items == target


def test_main_appends_to_the_step_summary_when_it_is_set(env, monkeypatch, capsys):
    fake, target, environ, tmp_path = env
    summary = tmp_path / "summary.md"
    summary.write_text("earlier\n")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert spotify.main(environ) == 0
    assert summary.read_text() == "earlier\n```\nno changes\n```\n"
    assert capsys.readouterr().out == ""


def test_main_reads_dry_run_and_max_removals_from_the_environment(env, capsys):
    fake, target, environ, _ = env
    fake.items = target + ids(12, start=900)
    assert spotify.main(environ | {"DRY_RUN": "true"}) == 1  # the guard applies to a dry run too
    assert capsys.readouterr().err.startswith("12 removals exceed the limit of 10")
    assert spotify.main(environ | {"DRY_RUN": "true", "MAX_REMOVALS": "12"}) == 0
    assert fake.writes == []
    assert len(capsys.readouterr().out.splitlines()) == 12
    assert spotify.main(environ | {"DRY_RUN": "false", "MAX_REMOVALS": "12"}) == 0
    assert fake.items == target


def test_main_treats_empty_inputs_as_the_defaults(env):
    fake, target, environ, _ = env
    fake.items = target + ids(11, start=900)
    assert spotify.main(environ | {"DRY_RUN": "", "MAX_REMOVALS": ""}) == 1
    fake.items = target + ids(10, start=900)
    assert spotify.main(environ | {"DRY_RUN": "", "MAX_REMOVALS": ""}) == 0
    assert fake.items == target


def test_main_prints_the_expiry_line_and_returns_1(env, capsys):
    fake, _, environ, _ = env
    fake.invalid_grant = True
    assert spotify.main(environ) == 1
    assert capsys.readouterr().err == EXPIRED + "\n"


def test_main_refuses_a_csv_with_problems(env, capsys):
    fake, target, environ, tmp_path = env
    write_csv(tmp_path / "playlist.csv", target[:499])
    assert spotify.main(environ) == 1
    assert capsys.readouterr().err == "playlist.csv has problems:\nexpected 500 rows, found 499\n"
    assert fake.requests == []


def test_main_reports_a_network_failure_in_one_line(env, monkeypatch, capsys):
    _, _, environ, _ = env
    monkeypatch.setattr(spotify, "urllib_transport", REAL_TRANSPORT)
    with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
        assert spotify.main(environ) == 1
    assert capsys.readouterr().err == "POST accounts.spotify.com/api/token: offline\n"


def test_main_reads_the_csv_next_to_the_sync_folder_by_default():
    assert spotify.CSV_PATH == spotify.Path(spotify.__file__).resolve().parent.parent / "playlist.csv"


def test_secrets_never_reach_output_summary_or_exceptions(env, monkeypatch, capsys):
    fake, target, environ, tmp_path = env
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    seen = []

    def attempt(**flags):
        for key, value in flags.items():
            setattr(fake, key, value)
        try:
            spotify.main(environ)
        except Exception as e:  # an escaped exception must not carry a secret either
            seen.append(str(e))
        captured = capsys.readouterr()
        seen.extend([captured.out, captured.err])

    attempt()  # a good run
    fake.items = target[:5] + target[6:]
    attempt()  # a run that edits
    attempt(throttle=5, retry_after=0)  # five 429s
    attempt(items=target + ids(20, start=900))  # the removal guard
    attempt(raw={3: {"added_at": "x", "is_local": False, "item": None}})  # a null item
    attempt(invalid_grant=True)  # an expired sign-in
    seen.append(summary.read_text())
    seen.extend(str(r.url) for r in fake.requests)
    blob = "\n".join(seen)
    assert blob
    for secret in SECRETS:
        assert secret not in blob
