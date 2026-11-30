"""Spotify playlist edits: the planner turns the playlist's current order into the CSV's with the fewest calls."""

from bisect import bisect_left
from dataclasses import dataclass

BATCH = 100  # most uris Spotify takes in one add or remove


@dataclass(frozen=True)
class Remove:
    uris: tuple[str, ...]


@dataclass(frozen=True)
class Add:
    uris: tuple[str, ...]
    position: int  # zero-based position of the first inserted uri


@dataclass(frozen=True)
class Move:
    """Move one item; both indices are positions in the list before the move."""

    range_start: int
    insert_before: int


def _longest_increasing(seq: list[int]) -> set[int]:
    """Return the indices into seq of one longest strictly increasing subsequence."""
    tails: list[int] = []  # tails[k]: index in seq of the smallest tail of a run of length k + 1
    prev: list[int | None] = []
    for i, x in enumerate(seq):
        k = bisect_left([seq[t] for t in tails], x)
        prev.append(tails[k - 1] if k else None)
        if k == len(tails):
            tails.append(i)
        else:
            tails[k] = i
    kept: set[int] = set()
    i = tails[-1] if tails else None
    while i is not None:
        kept.add(i)
        i = prev[i]
    return kept


def plan(current: list[str], target: list[str]) -> list[Remove | Add | Move]:
    """Edits that turn current into target; ids are unique in both."""
    wanted = set(target)
    edits: list[Remove | Add | Move] = []

    gone = [u for u in current if u not in wanted]
    edits += [Remove(tuple(gone[i : i + BATCH])) for i in range(0, len(gone), BATCH)]
    items = [u for u in current if u in wanted]

    # Ids in a longest run already in target order stay put; every other id is placed after its predecessor.
    rank = {u: i for i, u in enumerate(target)}
    stay = {items[i] for i in _longest_increasing([rank[u] for u in items])}
    present = set(items)

    for t, uri in enumerate(target):
        if uri in stay:
            continue
        at = items.index(target[t - 1]) + 1 if t else 0
        if uri in present:
            start = items.index(uri)
            edits.append(Move(start, at))
            items.insert(at - 1 if at > start else at, items.pop(start))
            continue
        items.insert(at, uri)
        last = edits[-1] if edits else None
        if isinstance(last, Add) and last.position + len(last.uris) == at and len(last.uris) < BATCH:
            edits[-1] = Add(last.uris + (uri,), last.position)
        else:
            edits.append(Add((uri,), at))
    return edits
