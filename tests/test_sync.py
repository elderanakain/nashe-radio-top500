import csv
import io
import random
import urllib.error
from unittest import mock

import pytest

import spotify
from fake_spotify import FakeSpotify, apply
from playlist import HEADER, PLAYLIST_ID
from spotify import Client, SignInExpired, SpotifyError, access_token, describe, plan, sync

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
    token, rotated = access_token(fake.client_id, fake.client_secret, fake.refresh_token, fake)
    assert (token, rotated) == (fake.access_token, False)
    assert fake.requests[0].url == "https://accounts.spotify.com/api/token"


def test_access_token_reports_a_new_refresh_token_but_not_the_same_one():
    fake = FakeSpotify([])
    args = (fake.client_id, fake.client_secret, fake.refresh_token, fake)
    fake.new_refresh_token = "something-new"
    assert access_token(*args)[1] is True
    fake.new_refresh_token = fake.refresh_token
    assert access_token(*args)[1] is False


def test_invalid_grant_raises_sign_in_expired():
    fake = FakeSpotify([])
    fake.invalid_grant = True
    with pytest.raises(SignInExpired):
        access_token(fake.client_id, fake.client_secret, fake.refresh_token, fake)


def test_another_token_error_is_a_spotify_error_without_the_secret():
    fake = FakeSpotify([])
    with pytest.raises(SpotifyError) as e:
        access_token(fake.client_id, "wrong-secret", fake.refresh_token, fake)
    assert "wrong-secret" not in str(e.value)


# --- reading ---


def test_items_reads_120_through_three_pages_and_the_snapshot_first():
    fake = FakeSpotify(ids(120))
    items, snapshot = client_for(fake).items(PLAYLIST_ID)
    assert items == ids(120)
    assert snapshot == fake.snapshot
    reads = [r.url for r in fake.requests]
    assert "fields=snapshot_id" in reads[0]
    assert len(reads) == 4
    assert all("market" not in u and "limit=50" in u for u in reads[1:])


def test_a_relinked_item_reads_as_its_linked_from_uri():
    fake = FakeSpotify(ids(3))
    fake.relinked[ids(3)[1]] = ids(1, start=900)[0]
    assert client_for(fake).items(PLAYLIST_ID)[0] == ids(3)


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
    assert client_for(fake, sleeps).items(PLAYLIST_ID)[0] == ids(3)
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


def test_a_rejected_edit_is_a_spotify_error():
    fake = FakeSpotify(ids(3))
    with pytest.raises(SpotifyError, match="400"):
        client_for(fake).edit(PLAYLIST_ID, spotify.Add(tuple(ids(101, start=500)), 0), fake.snapshot)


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
    with pytest.raises(SpotifyError, match="11 removals"):
        run(fake, target)
    assert fake.writes == []
    run(fake, target, max_removals=11)
    assert fake.items == target


def test_ten_removals_are_allowed():
    fake = FakeSpotify(ids(30))
    run(fake, ids(30)[10:])
    assert fake.items == ids(30)[10:]


def test_every_edit_threads_the_new_snapshot_through_a_big_reorder():
    current = ids(120)
    target = current[60:] + current[:60]
    fake = FakeSpotify(current)
    run(fake, target)
    assert fake.items == target


# --- describe ---


def test_describe_gives_final_one_based_positions():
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
            if isinstance(edit, spotify.Move):
                moved = before[edit.range_start]
                expected.append(f"moved to {target.index(moved) + 1}: {moved}")
            elif isinstance(edit, spotify.Add):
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

SECRETS = ("client-secret-s3cr3t", "refresh-token-r3fr3sh", "access-token-4cc355", "rotated-refresh-n3w")


def write_csv(path, uris):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(HEADER)
        for i, uri in enumerate(uris, start=1):
            w.writerow([i, f"Song {i}", f"Track {i}", uri.rsplit(":", 1)[-1]])


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A CSV of 500 rows, the fake as the default transport, and the environment main reads."""
    target = ids(500)
    fake = FakeSpotify(target)
    write_csv(tmp_path / "playlist.csv", target)
    monkeypatch.setattr(spotify, "CSV_PATH", tmp_path / "playlist.csv")
    monkeypatch.setattr(spotify, "urllib_transport", fake)
    environ = {
        "SPOTIFY_CLIENT_ID": fake.client_id,
        "SPOTIFY_CLIENT_SECRET": fake.client_secret,
        "SPOTIFY_REFRESH_TOKEN": fake.refresh_token,
    }
    return fake, target, environ, tmp_path


def test_main_prints_the_lines_without_a_summary_file(env, capsys):
    fake, target, environ, _ = env
    fake.items = target[:5] + target[6:]
    assert spotify.main([], environ) == 0
    assert capsys.readouterr().out.splitlines() == [f"added at 6: {target[5]}"]
    assert fake.items == target


def test_main_appends_to_the_step_summary_when_it_is_set(env, capsys):
    fake, target, environ, tmp_path = env
    summary = tmp_path / "summary.md"
    summary.write_text("earlier\n")
    assert spotify.main([], environ | {"GITHUB_STEP_SUMMARY": str(summary)}) == 0
    text = summary.read_text()
    assert text.startswith("earlier\n") and "no changes" in text
    assert capsys.readouterr().out == ""


def test_main_dry_run_and_max_removals_flags(env, capsys):
    fake, target, environ, _ = env
    fake.items = target + ids(12, start=900)
    assert spotify.main(["--dry-run"], environ) == 1  # the guard applies to a dry run too
    assert "12 removals" in capsys.readouterr().err
    assert spotify.main(["--dry-run", "--max-removals", "12"], environ) == 0
    assert fake.writes == []
    assert len(capsys.readouterr().out.splitlines()) == 12
    assert spotify.main(["--max-removals", "12"], environ) == 0
    assert fake.items == target


def test_main_prints_the_expiry_line_and_returns_1(env, capsys):
    fake, _, environ, _ = env
    fake.invalid_grant = True
    assert spotify.main([], environ) == 1
    assert capsys.readouterr().out == EXPIRED + "\n"


def test_main_warns_about_a_rotated_refresh_token_without_its_value(env, capsys):
    fake, _, environ, tmp_path = env
    fake.new_refresh_token = "rotated-refresh-n3w"
    summary = tmp_path / "summary.md"
    assert spotify.main([], environ | {"GITHUB_STEP_SUMMARY": str(summary)}) == 0
    text = summary.read_text()
    assert "authorize.py" in text and "rotated-refresh-n3w" not in text


def test_main_refuses_a_csv_with_problems(env, capsys):
    fake, target, environ, tmp_path = env
    write_csv(tmp_path / "playlist.csv", target[:499])
    assert spotify.main([], environ) == 1
    assert "expected 500 rows" in capsys.readouterr().err
    assert fake.requests == []


def test_main_reports_a_network_failure_in_one_line(env, monkeypatch, capsys):
    _, _, environ, _ = env
    monkeypatch.setattr(spotify, "urllib_transport", REAL_TRANSPORT)
    with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
        assert spotify.main([], environ) == 1
    assert capsys.readouterr().err == "error: POST accounts.spotify.com/api/token: offline\n"


def test_main_names_a_missing_variable(env, capsys):
    _, _, environ, _ = env
    del environ["SPOTIFY_REFRESH_TOKEN"]
    assert spotify.main([], environ) == 1
    assert "SPOTIFY_REFRESH_TOKEN" in capsys.readouterr().err


def test_main_reads_the_csv_next_to_the_sync_folder_by_default():
    assert spotify.CSV_PATH == spotify.Path(spotify.__file__).resolve().parent.parent / "playlist.csv"


def test_secrets_never_reach_output_summary_or_exceptions(env, capsys):
    fake, target, environ, tmp_path = env
    fake.new_refresh_token = "rotated-refresh-n3w"
    summary = tmp_path / "summary.md"
    seen = []

    def attempt(**flags):
        for key, value in flags.items():
            setattr(fake, key, value)
        try:
            spotify.main([], environ | {"GITHUB_STEP_SUMMARY": str(summary)})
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
