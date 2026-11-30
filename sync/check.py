"""Pull-request check: validates playlist.csv, looks up the ids it adds, and shows what the sync would change.

Run as `python3 sync/check.py HEAD_CSV BASE_CSV`. It holds no secrets and calls no Spotify Web API endpoint.
"""

import sys

import playlist
from spotify import MAX_REMOVALS, SpotifyError, Transport, describe, plan, removals, report, urllib_transport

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
    try:
        head, base = sys.argv[1:] if argv is None else argv
        rows = playlist.load(head)
        _, base_rows = playlist.read(base)  # unvalidated: the base may predate the checks
        known = {r.track_id for r in base_rows}
        new = [(i, r.track_id) for i, r in enumerate(rows, start=1) if r.track_id not in known]
        unknown = [(i, track_id) for i, track_id in new if not lookup(track_id, transport)]
        target = playlist.uris(rows)
        edits = plan(playlist.uris(base_rows), target)
        n = removals(edits)
        notes = []
        if n > MAX_REMOVALS:  # a note, not a failure: the owner merges and runs the sync by hand
            notes.append(
                f"This would remove {n} tracks; the sync stops above {MAX_REMOVALS}. "
                f"After merging, run the Sync playlist workflow by hand with max_removals {n}."
            )
        report(describe(edits, target), notes)
    except (OSError, ValueError, SpotifyError) as e:
        print(e, file=sys.stderr)
        return 1
    for position, track_id in unknown:
        print(f"position {position}: track id {track_id!r} is not on Spotify", file=sys.stderr)
    return 1 if unknown else 0


if __name__ == "__main__":
    sys.exit(main())
