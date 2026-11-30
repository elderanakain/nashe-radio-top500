"""Pull-request check: validates playlist.csv, looks up the ids it adds, and shows what the sync would change.

Run as `python3 sync/check.py HEAD_CSV --base BASE_CSV`. It holds no secrets and calls no Spotify Web API endpoint.
"""

import argparse
import os
import sys

import playlist
from spotify import MAX_REMOVALS, Remove, SpotifyError, Transport, describe, plan, urllib_transport

OEMBED = "https://open.spotify.com/oembed?url=spotify:track:"


def lookup(track_id: str, transport: Transport = urllib_transport) -> bool:
    """True when Spotify knows the track (a greyed one has an empty title), False on 404; anything else raises."""
    status, _, _ = transport("GET", f"{OEMBED}{track_id}", {"Accept": "application/json"}, None)
    if status == 200:
        return True
    if status == 404:
        return False
    raise SpotifyError(f"oembed lookup of {track_id} answered HTTP {status}")


def main(argv=None, transport: Transport = urllib_transport) -> int:
    parser = argparse.ArgumentParser(description="Check a pull request's playlist.csv against the base branch's.")
    parser.add_argument("head", help="the pull request's playlist.csv")
    parser.add_argument("--base", required=True, help="the base branch's playlist.csv")
    args = parser.parse_args(argv)

    try:
        header, rows = playlist.read(args.head)
    except (OSError, ValueError) as e:
        print(f"{args.head}: {e}", file=sys.stderr)
        return 1
    found = playlist.problems(header, rows)
    if found:  # the plan of a malformed CSV would mean nothing
        print("\n".join(["playlist.csv has problems:", *found]), file=sys.stderr)
        return 1

    try:
        _, base_rows = playlist.read(args.base)
    except (OSError, ValueError) as e:
        print(f"{args.base}: {e}", file=sys.stderr)
        return 1
    # only well-formed base ids count as known; any other cell (such as "Removed by artist") is not one
    base_rows = [row for row in base_rows if playlist.TRACK_ID.fullmatch(row.track_id)]
    known = {row.track_id for row in base_rows}

    failed = False
    try:
        for position, row in enumerate(rows, start=1):
            if row.track_id not in known and not lookup(row.track_id, transport):
                print(f"position {position}: track id {row.track_id!r} is not on Spotify", file=sys.stderr)
                failed = True
    except SpotifyError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    edits = plan(playlist.uris(base_rows), playlist.uris(rows))
    lines = describe(edits, playlist.uris(rows))
    removals = sum(len(e.uris) for e in edits if isinstance(e, Remove))
    note = []
    if removals > MAX_REMOVALS:  # a warning, not a failure: the owner merges and runs the sync by hand
        sentence = (
            f"this would remove {removals} tracks; the sync stops above {MAX_REMOVALS} — "
            f"merge, then run the sync by hand with max_removals {removals}"
        )
        print(f"::warning file=playlist.csv::{sentence}")
        note = ["", sentence]
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("\n".join(["```", *lines, "```", *note]) + "\n")
    else:
        print("\n".join([*lines, *note]))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
