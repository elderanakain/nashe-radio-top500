"""Spotify playlist sync: the planner turns the playlist's current order into the CSV's with the fewest calls, the client makes them.

Run as `python3 sync/spotify.py`; the SPOTIFY_* variables carry the secrets. `DRY_RUN=true` plans and reports without
changing anything; `MAX_REMOVALS=N` sets the most removals the run may make.
"""

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass
from itertools import batched
from pathlib import Path

import playlist

BATCH = 100  # most uris Spotify takes in one add or remove
PAGE = 50  # most items Spotify returns in one read
API = "https://api.spotify.com/v1"
TOKEN_URL = "https://accounts.spotify.com/api/token"
USER_AGENT = "nashe-radio-top500-sync"
ATTEMPTS = 5  # tries per request while Spotify answers 429
MAX_REMOVALS = 10  # most removals one run may make unless told otherwise
MAX_WAIT = 120  # seconds; a longer Retry-After ends the run instead of holding the job
CSV_PATH = Path(__file__).resolve().parent.parent / "playlist.csv"
EXPIRED = "Spotify sign-in expired: run python3 sync/authorize.py, then re-run this job"
SECRET_VARS = ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET", "SPOTIFY_REFRESH_TOKEN")

# method, url, headers, body -> status, headers, body
Transport = Callable[[str, str, dict[str, str], bytes | None], tuple[int, dict[str, str], bytes]]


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
    uri: str  # the moved track


def _longest_increasing(seq: list[int]) -> set[int]:
    """Return the indices into seq of one longest strictly increasing subsequence."""
    tails: list[int] = []  # tails[k]: index in seq of the smallest tail of a run of length k + 1
    prev: list[int | None] = []
    for i, x in enumerate(seq):
        k = bisect_left(tails, x, key=seq.__getitem__)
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
    rank = {u: i for i, u in enumerate(target)}
    gone = [u for u in current if u not in rank]
    edits: list[Remove | Add | Move] = [Remove(batch) for batch in batched(gone, BATCH)]
    items = [u for u in current if u in rank]

    # Ids in a longest run already in target order stay put; every other id is placed after its predecessor.
    stay = {items[i] for i in _longest_increasing([rank[u] for u in items])}
    present = set(items)

    for t, uri in enumerate(target):
        if uri in stay:
            continue
        at = items.index(target[t - 1]) + 1 if t else 0
        if uri in present:
            start = items.index(uri)
            edits.append(Move(start, at, uri))
            items.insert(at - 1 if at > start else at, items.pop(start))
            continue
        items.insert(at, uri)
        last = edits[-1] if edits else None
        if isinstance(last, Add) and last.position + len(last.uris) == at and len(last.uris) < BATCH:
            edits[-1] = Add(last.uris + (uri,), last.position)
        else:
            edits.append(Add((uri,), at))
    return edits


def removals(edits: list[Remove | Add | Move]) -> int:
    return sum(len(e.uris) for e in edits if isinstance(e, Remove))


class SpotifyError(Exception):
    pass


class SignInExpired(SpotifyError):
    pass


def urllib_transport(method, url, headers, body):
    request = urllib.request.Request(url, data=body, headers={**headers, "User-Agent": USER_AGENT}, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, dict(response.headers.items()), response.read()
    except urllib.error.HTTPError as e:  # 400, 404 and 429 are answers the caller handles
        return e.code, dict(e.headers.items()), e.read()
    except OSError as e:  # no answer at all: offline, DNS, timeout, reset; the text names no query or body
        target = urllib.parse.urlparse(url)
        raise SpotifyError(f"{method} {target.netloc}{target.path}: {getattr(e, 'reason', e)}") from None


def _json(raw: bytes) -> dict:
    try:
        return json.loads(raw)
    except ValueError:
        return {}


def token_request(client_id: str, client_secret: str, form: dict, transport: Transport) -> dict:
    """POST a grant to Spotify's token endpoint and return the reply, which carries an access token."""
    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    headers = {"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"}
    status, _, raw = transport("POST", TOKEN_URL, headers, urllib.parse.urlencode(form).encode())
    data = _json(raw)
    if status == 400 and data.get("error") == "invalid_grant":
        raise SignInExpired(EXPIRED)
    if status != 200 or "access_token" not in data:
        reason = " ".join(str(data[k]) for k in ("error", "error_description") if isinstance(data.get(k), str))
        raise SpotifyError(f"token request failed: HTTP {status} {reason}".rstrip())
    return data


def access_token(client_id: str, client_secret: str, refresh_token: str, transport: Transport) -> str:
    form = {"grant_type": "refresh_token", "refresh_token": refresh_token}
    return token_request(client_id, client_secret, form, transport)["access_token"]


def _failure(method: str, url: str, status: int, raw: bytes) -> str:
    error = _json(raw).get("error")
    detail = f": {error.get('message')}" if isinstance(error, dict) else ""
    return f"{method} {urllib.parse.urlparse(url).path} answered HTTP {status}{detail}"


class Client:
    def __init__(self, token: str, transport: Transport = urllib_transport, sleep=time.sleep):
        self._token, self._transport, self._sleep = token, transport, sleep

    def _request(self, method: str, url: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        for attempt in range(1, ATTEMPTS + 1):
            status, response_headers, raw = self._transport(method, url, headers, data)
            if status != 429:
                break
            wait = _retry_after(response_headers)
            if attempt == ATTEMPTS or wait > MAX_WAIT:
                break
            self._sleep(wait)
        if not 200 <= status < 300:
            raise SpotifyError(_failure(method, url, status, raw))
        return _json(raw)

    def items(self, playlist_id: str) -> list[str]:
        """Return the playlist's uris in order."""
        found: list[str] = []
        seen: set[str] = set()
        while True:
            page = self._request("GET", f"{API}/playlists/{playlist_id}/items?limit={PAGE}&offset={len(found)}")
            for entry in page["items"]:
                position = len(found) + 1
                item = entry.get("item")
                if not item or entry.get("is_local") or item.get("type") != "track" or not item.get("id"):
                    raise SpotifyError(f"position {position} has no track id")
                uri = (item.get("linked_from") or {}).get("uri") or item["uri"]
                if uri in seen:
                    raise SpotifyError(f"position {position}: {uri} is in the playlist twice")
                seen.add(uri)
                found.append(uri)
            if not page["items"] or not page.get("next"):
                return found

    def edit(self, playlist_id: str, edit: Remove | Add | Move) -> None:
        url = f"{API}/playlists/{playlist_id}/items"
        if isinstance(edit, Remove):
            self._request("DELETE", url, {"items": [{"uri": u} for u in edit.uris]})
        elif isinstance(edit, Add):
            self._request("POST", url, {"uris": list(edit.uris), "position": edit.position})
        else:
            self._request("PUT", url, {"range_start": edit.range_start, "insert_before": edit.insert_before})


def _retry_after(headers: dict[str, str]) -> int:
    value = next((v for k, v in headers.items() if k.lower() == "retry-after"), "")
    return int(value) if value.isdigit() else 1


def describe(edits: list[Remove | Add | Move], target: list[str]) -> list[str]:
    """One line per change in plan order, with 1-based positions in the target."""
    pos = {uri: i for i, uri in enumerate(target, start=1)}
    lines: list[str] = []
    for e in edits:
        if isinstance(e, Remove):
            lines += [f"removed: {u}" for u in e.uris]
        elif isinstance(e, Add):
            lines += [f"added at {pos[u]}: {u}" for u in e.uris]
        else:
            lines.append(f"moved to {pos[e.uri]}: {e.uri}")
    return lines or ["no changes"]


def sync(client: Client, playlist_id: str, target: list[str], *, dry_run: bool, max_removals: int) -> list[str]:
    """Edit the playlist into target (a dry run only plans) and return what changes."""
    edits = plan(client.items(playlist_id), target)
    n = removals(edits)
    if n > max_removals:
        raise SpotifyError(
            f"{n} removals exceed the limit of {max_removals}; nothing was changed. "
            f"If they are intended, run the Sync playlist workflow by hand with max_removals {n}"
        )
    if not dry_run:
        for edit in edits:
            client.edit(playlist_id, edit)
    return describe(edits, target)


def report(lines: list[str], notes=()) -> None:
    """Append lines as a fenced block, then notes, to the job summary; print them outside Actions."""
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("\n".join(["```", *lines, "```", *(f"\n{n}" for n in notes)]) + "\n")
    else:
        print("\n".join([*lines, *(f"\n{n}" for n in notes)]))


def main(environ=os.environ) -> int:
    try:
        dry_run = environ.get("DRY_RUN") == "true"
        max_removals = int(environ.get("MAX_REMOVALS") or MAX_REMOVALS)
        rows = playlist.load(CSV_PATH)  # a malformed CSV must never become removals
        token = access_token(*(environ.get(name, "") for name in SECRET_VARS), urllib_transport)
        client = Client(token, urllib_transport)
        report(sync(client, playlist.PLAYLIST_ID, playlist.uris(rows), dry_run=dry_run, max_removals=max_removals))
    except (OSError, ValueError, SpotifyError) as e:
        print(e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
