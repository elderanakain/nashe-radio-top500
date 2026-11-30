import csv
import json
import urllib.error
from unittest import mock

import pytest

import check
from playlist import HEADER
from spotify import SpotifyError, urllib_transport

OEMBED = "https://open.spotify.com/oembed?url=spotify:track:"
WARNING = "this would remove 11 tracks; the sync stops above 10 — merge, then run the sync by hand with max_removals 11"


def tid(n):
    return f"{n:022d}"


class FakeOembed:
    """A transport answering oembed lookups: ids in `status` get that code, every other id 200 with a title."""

    def __init__(self, status=None, body=None):
        self.status = status or {}
        self.body = body
        self.requests = []

    def __call__(self, method, url, headers, body):
        self.requests.append((method, url, headers, body))
        track_id = url.removeprefix(OEMBED)
        status = self.status.get(track_id, 200)
        payload = self.body if self.body is not None else {"title": "A song"}
        return status, {}, json.dumps(payload).encode()

    @property
    def looked_up(self):
        return [url.removeprefix(OEMBED) for _, url, _, _ in self.requests]


def write_csv(path, ids):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(HEADER)
        for i, track_id in enumerate(ids, start=1):
            writer.writerow([i, f"Original {i}", f"Spotify {i}", track_id])
    return str(path)


@pytest.fixture
def files(tmp_path):
    def make(head_ids, base_ids):
        return write_csv(tmp_path / "head.csv", head_ids), write_csv(tmp_path / "base.csv", base_ids)

    return make


@pytest.fixture
def summary(tmp_path, monkeypatch):
    path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(path))
    return path


def run(head, base, transport=None):
    return check.main([head, "--base", base], transport=transport or FakeOembed())


# --- lookup ---


def test_lookup_gets_the_oembed_url_and_accepts_a_200():
    fake = FakeOembed()
    assert check.lookup(tid(7), fake) is True
    assert fake.requests[0][:2] == ("GET", f"{OEMBED}{tid(7)}")


def test_lookup_accepts_a_200_with_an_empty_title():
    assert check.lookup(tid(7), FakeOembed(body={"title": ""})) is True


def test_lookup_404_is_false():
    assert check.lookup(tid(7), FakeOembed({tid(7): 404})) is False


def test_lookup_any_other_status_raises():
    with pytest.raises(SpotifyError, match="500"):
        check.lookup(tid(7), FakeOembed({tid(7): 500}))


# --- main ---


def test_clean_csv_without_new_ids_makes_no_lookups(files, summary):
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ids)
    fake = FakeOembed()
    assert run(head, base, fake) == 0
    assert fake.requests == []
    assert summary.read_text().splitlines() == ["```", "no changes", "```"]


def test_unknown_new_id_fails_and_names_the_position(files, summary, capsys):
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ids[:2] + ids[3:])
    assert run(head, base, FakeOembed({tid(2): 404})) == 1
    assert "position 3" in capsys.readouterr().err


def test_a_200_with_an_empty_title_passes(files, summary):
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ids[:2] + ids[3:])
    assert run(head, base, FakeOembed(body={"title": ""})) == 0


def test_only_ids_missing_from_the_base_are_looked_up(files, summary):
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ids[:2] + ids[4:])
    fake = FakeOembed()
    assert run(head, base, fake) == 0
    assert fake.looked_up == [tid(2), tid(3)]


def test_a_lookup_error_fails_instead_of_raising(files, summary, capsys):
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ids[:2] + ids[3:])
    assert run(head, base, FakeOembed({tid(2): 500})) == 1
    assert "500" in capsys.readouterr().err


def test_one_insert_near_the_top_is_one_add_and_no_moves(files, summary):
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ids[:2] + ids[3:])
    assert run(head, base) == 0
    lines = summary.read_text().splitlines()
    assert lines == ["```", f"added at 3: spotify:track:{tid(2)}", "```"]


def test_eleven_removals_warn_and_do_not_fail(files, summary, capsys):
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ids + [tid(i) for i in range(500, 511)])
    assert run(head, base) == 0
    assert f"::warning file=playlist.csv::{WARNING}" in capsys.readouterr().out.splitlines()
    text = summary.read_text()
    assert text.count("removed:") == 11
    assert text.endswith(f"```\n\n{WARNING}\n")


def test_ten_removals_pass(files, summary):
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ids + [tid(i) for i in range(500, 510)])
    assert run(head, base) == 0


def test_a_base_with_removed_by_artist_cells_is_accepted(files, summary):
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ["Removed by artist" if i in (4, 9) else t for i, t in enumerate(ids)])
    fake = FakeOembed()
    assert run(head, base, fake) == 0
    assert fake.looked_up == [tid(4), tid(9)]


def test_head_problems_fail_and_skip_lookups_and_planning(files, summary, capsys):
    ids = [tid(i) for i in range(499)]
    head, base = files(ids, [tid(i) for i in range(500)])
    fake = FakeOembed()
    assert run(head, base, fake) == 1
    assert "expected 500 rows, found 499" in capsys.readouterr().err
    assert fake.requests == []
    assert not summary.exists()


def test_a_malformed_head_row_is_a_problem_not_a_traceback(files, summary, capsys):
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ids)
    with open(head, "a", encoding="utf-8") as f:
        f.write("501,only,three\n")
    assert run(head, base) == 1
    assert "expected 4 columns, found 3" in capsys.readouterr().err


def test_the_summary_goes_to_stdout_without_github_step_summary(files, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ids)
    assert run(head, base) == 0
    assert capsys.readouterr().out.strip() == "no changes"


def test_a_network_failure_is_one_error_line_and_exit_1(files, summary, capsys):
    ids = [tid(i) for i in range(500)]
    head, base = files(ids, ids[:2] + ids[3:])
    with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
        assert run(head, base, urllib_transport) == 1
    assert capsys.readouterr().err == "error: GET open.spotify.com/oembed: offline\n"
