"""A stand-in for Spotify's playlist edits, written on its own: the test oracle for sync/spotify.py's planner."""

from spotify import Add, Move, Remove


def apply(items: list[str], edit) -> list[str]:
    """Return the list after one edit, with Spotify's semantics; an out-of-range index raises."""
    if isinstance(edit, Remove):
        gone = set(edit.uris)
        return [u for u in items if u not in gone]
    if isinstance(edit, Add):
        if not 0 <= edit.position <= len(items):
            raise ValueError(f"add position {edit.position} outside 0..{len(items)}")
        return items[: edit.position] + list(edit.uris) + items[edit.position :]
    if isinstance(edit, Move):
        start, before = edit.range_start, edit.insert_before
        if not 0 <= start < len(items):
            raise ValueError(f"range_start {start} outside 0..{len(items) - 1}")
        if not 0 <= before <= len(items):
            raise ValueError(f"insert_before {before} outside 0..{len(items)}")
        # Both indices count positions in the list before the move.
        result = []
        for i, uri in enumerate(items):
            if i == before:
                result.append(items[start])
            if i != start:
                result.append(uri)
        if before == len(items):
            result.append(items[start])
        return result
    raise TypeError(f"unknown edit {edit!r}")
