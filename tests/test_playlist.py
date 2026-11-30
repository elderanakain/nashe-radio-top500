import csv
from pathlib import Path

import pytest

import playlist
from playlist import HEADER, Row, load, problems, read, uris

REPO_CSV = Path(__file__).resolve().parent.parent / "playlist.csv"


def make_id(n: int) -> str:
    return f"{n:022d}"


def make_rows(count: int = 500) -> list[Row]:
    return [Row(str(i), f"Artist - Song {i}", f"Artist - Song {i}", make_id(i)) for i in range(1, count + 1)]


def test_repo_csv_has_no_problems():
    header, rows = read(REPO_CSV)
    assert problems(header, rows) == []
    assert len(rows) == 500


def test_spreadsheet_export_reads_the_same(tmp_path):
    clean = tmp_path / "clean.csv"
    with clean.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(HEADER)
        writer.writerows(make_rows(3))
        writer.writerow(["7", 'Band, "The" - Song', "Band - Song", make_id(7)])

    # A spreadsheet export: BOM, CRLF line ends, a trailing blank line.
    export = tmp_path / "export.csv"
    export.write_bytes(b"\xef\xbb\xbf" + clean.read_bytes().replace(b"\n", b"\r\n") + b"\r\n")

    assert read(export) == read(clean)
    assert len(read(export)[1]) == 4


def test_read_skips_rows_of_empty_cells(tmp_path):
    path = tmp_path / "blank.csv"
    path.write_text(",".join(HEADER) + "\n,,,\n1,a,b,c\n\n", encoding="utf-8")
    assert read(path)[1] == [Row("1", "a", "b", "c")]


def test_read_rejects_a_row_with_the_wrong_number_of_columns(tmp_path):
    path = tmp_path / "short.csv"
    path.write_text(",".join(HEADER) + "\n1,a,b\n", encoding="utf-8")
    with pytest.raises(ValueError, match="^short.csv line 2: expected 4 columns, found 3$"):
        read(path)


def test_load_returns_the_rows_of_a_clean_csv():
    assert load(REPO_CSV) == read(REPO_CSV)[1]


def test_load_names_the_file_and_lists_its_problems(tmp_path):
    path = tmp_path / "bad.csv"
    path.write_text(",".join(HEADER) + "\n1,a,b,c\n", encoding="utf-8")
    with pytest.raises(ValueError) as e:
        load(path)
    assert str(e.value) == "\n".join(
        ["bad.csv has problems:", "expected 500 rows, found 1", "position 1: track id 'c' is not 22 letters and digits"]
    )


def test_valid_rows_have_no_problems():
    assert problems(HEADER, make_rows()) == []


def replace(rows: list[Row], index: int, **fields: str) -> list[Row]:
    rows = list(rows)
    rows[index] = rows[index]._replace(**fields)
    return rows


@pytest.mark.parametrize(
    ("header", "rows", "message"),
    [
        (["Position", "Song"], make_rows(), f"header is ['Position', 'Song'], expected {HEADER}"),
        (HEADER, make_rows(499), "expected 500 rows, found 499"),
        (HEADER, replace(make_rows(), 11, position="12 "), "position 12: position cell '12 ' is not 12"),
        (HEADER, replace(make_rows(), 11, position="13"), "position 12: position cell '13' is not 12"),
        (
            HEADER,
            replace(make_rows(), 11, track_id="A" * 21),
            f"position 12: track id '{'A' * 21}' is not 22 letters and digits",
        ),
        (
            HEADER,
            replace(make_rows(), 11, track_id="A" * 21 + "-"),
            f"position 12: track id '{'A' * 21 + '-'}' is not 22 letters and digits",
        ),
        (
            HEADER,
            replace(make_rows(), 19, track_id=make_id(4)),
            f"position 20: track id '{make_id(4)}' is also at position 4",
        ),
        (HEADER, replace(make_rows(), 11, original=""), "position 12: original song is empty"),
        (HEADER, replace(make_rows(), 11, spotify=""), "position 12: Spotify song is empty"),
    ],
    ids=[
        "wrong-header",
        "499-rows",
        "position-with-space",
        "position-out-of-order",
        "id-21-chars",
        "id-with-dash",
        "duplicate-id",
        "empty-original",
        "empty-spotify",
    ],
)
def test_problems(header, rows, message):
    assert problems(header, rows) == [message]


def test_uris_follow_row_order():
    rows = make_rows(3)
    assert uris(rows) == [f"spotify:track:{make_id(i)}" for i in (1, 2, 3)]


def test_playlist_id():
    assert playlist.PLAYLIST_ID == "1cWd0EDNj7bRd44a8KH5sE"
