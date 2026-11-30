"""The playlist CSV: reading it and checking it. Positions in messages are 1-based CSV positions."""

import csv
import re
from pathlib import Path
from typing import NamedTuple

HEADER = ["Position", "Original song", "Spotify song (S for substituted)", "Spotify song id"]
PLAYLIST_ID = "1cWd0EDNj7bRd44a8KH5sE"
ROW_COUNT = 500
TRACK_ID = re.compile(r"[0-9A-Za-z]{22}")


class Row(NamedTuple):
    position: str
    original: str
    spotify: str
    track_id: str


def read(path) -> tuple[list[str], list[Row]]:
    """Return the header and the rows; fully blank rows (a spreadsheet's trailing ones) are skipped."""
    with Path(path).open(encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        records = [(reader.line_num, cells) for cells in reader if any(cells)]
    if not records:
        return [], []
    header = records[0][1]
    rows = []
    for line, cells in records[1:]:
        if len(cells) != len(Row._fields):
            raise ValueError(f"{Path(path).name} line {line}: expected {len(Row._fields)} columns, found {len(cells)}")
        rows.append(Row(*cells))
    return header, rows


def load(path) -> list[Row]:
    """Return the rows of a CSV that has no problems; otherwise raise a ValueError listing them."""
    header, rows = read(path)
    found = problems(header, rows)
    if found:
        raise ValueError("\n".join([f"{Path(path).name} has problems:", *found]))
    return rows


def problems(header: list[str], rows: list[Row]) -> list[str]:
    found = []
    if header != HEADER:
        found.append(f"header is {header}, expected {HEADER}")
    if len(rows) != ROW_COUNT:
        found.append(f"expected {ROW_COUNT} rows, found {len(rows)}")
    first_seen: dict[str, int] = {}
    for i, row in enumerate(rows, start=1):
        if row.position != str(i):
            found.append(f"position {i}: position cell {row.position!r} is not {i}")
        if not row.original.strip():
            found.append(f"position {i}: original song is empty")
        if not row.spotify.strip():
            found.append(f"position {i}: Spotify song is empty")
        if not TRACK_ID.fullmatch(row.track_id):
            found.append(f"position {i}: track id {row.track_id!r} is not 22 letters and digits")
        elif row.track_id in first_seen:
            found.append(f"position {i}: track id {row.track_id!r} is also at position {first_seen[row.track_id]}")
        else:
            first_seen[row.track_id] = i
    return found


def uris(rows: list[Row]) -> list[str]:
    return [f"spotify:track:{row.track_id}" for row in rows]
