"""A stand-in for Spotify, written on its own: the test oracle for sync/spotify.py's planner (apply) and a fake web API (FakeSpotify)."""

import base64
import json
from typing import NamedTuple
from urllib.parse import parse_qs, urlparse

from playlist import PLAYLIST_ID
from spotify import Add, Move, Remove

MAX_URIS = 100  # Spotify refuses an add or remove with more uris than this


def apply(items: list[str], edit) -> list[str]:
    """Return the list after one edit, with Spotify's semantics; an out-of-range index or a batch over 100 uris raises."""
    if isinstance(edit, (Remove, Add)) and len(edit.uris) > MAX_URIS:
        raise ValueError(f"{len(edit.uris)} uris in one call, the most is {MAX_URIS}")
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


class Request(NamedTuple):
    method: str
    url: str
    headers: dict[str, str]
    json: dict | None


class FakeSpotify:
    """A transport serving the token and playlist endpoints; edits go through apply and every request is recorded."""

    API = "https://api.spotify.com/v1"
    TOKEN_URL = "https://accounts.spotify.com/api/token"

    def __init__(
        self,
        items: list[str],
        *,
        playlist_id: str = PLAYLIST_ID,
        client_id: str = "client-id-1d",
        client_secret: str = "client-secret-s3cr3t",
        refresh_token: str = "refresh-token-r3fr3sh",
        access_token: str = "access-token-4cc355",
    ):
        self.items = list(items)
        self.playlist_id = playlist_id
        self.client_id, self.client_secret = client_id, client_secret
        self.refresh_token, self.access_token = refresh_token, access_token
        self.invalid_grant = False  # the token endpoint answers 400 invalid_grant
        self.new_refresh_token: str | None = None  # sent back with the access token
        self.throttle = 0  # the next this-many playlist requests answer 429
        self.retry_after = 1
        self.raw: dict[int, dict] = {}  # index -> entry served instead of the usual one
        self.relinked: dict[str, str] = {}  # stored uri -> uri of the playable version
        self.requests: list[Request] = []
        self._version = 0

    @property
    def snapshot(self) -> str:
        return f"snapshot-{self._version}"

    @property
    def writes(self) -> list[Request]:
        return [r for r in self.requests if r.method != "GET" and r.url.startswith(self.API)]

    def __call__(self, method, url, headers, body):
        headers = {k.lower(): v for k, v in headers.items()}
        form = parse_qs(body.decode()) if body and url == self.TOKEN_URL else None
        data = json.loads(body) if body and url != self.TOKEN_URL else None
        self.requests.append(Request(method, url, headers, data))
        if url == self.TOKEN_URL:
            return self._token(method, headers, form)
        return self._playlist(method, url, headers, data)

    def _reply(self, status, payload, headers=None):
        return status, headers or {}, json.dumps(payload).encode()

    def _token(self, method, headers, form):
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        if method != "POST" or headers.get("authorization") != f"Basic {basic}":
            return self._reply(401, {"error": "invalid_client"})
        if self.invalid_grant:
            return self._reply(400, {"error": "invalid_grant", "error_description": "Refresh token revoked"})
        if form.get("grant_type") != ["refresh_token"] or form.get("refresh_token") != [self.refresh_token]:
            return self._reply(400, {"error": "invalid_request"})
        reply = {"access_token": self.access_token, "token_type": "Bearer", "expires_in": 3600}
        if self.new_refresh_token:
            reply["refresh_token"] = self.new_refresh_token
        return self._reply(200, reply)

    def _playlist(self, method, url, headers, data):
        if headers.get("authorization") != f"Bearer {self.access_token}":
            return self._reply(401, {"error": {"status": 401, "message": "Invalid access token"}})
        if self.throttle:
            self.throttle -= 1
            return self._reply(429, {}, {"Retry-After": str(self.retry_after)})
        parsed = urlparse(url)
        query = parse_qs(parsed.query)
        if "market" in query:
            return self._reply(400, {"error": {"status": 400, "message": "market is never sent"}})
        base = f"/v1/playlists/{self.playlist_id}"
        if parsed.path == base and method == "GET" and query.get("fields") == ["snapshot_id"]:
            return self._reply(200, {"snapshot_id": self.snapshot})
        if parsed.path != f"{base}/items":
            return self._reply(404, {"error": {"status": 404, "message": "Not found"}})
        if method == "GET":
            return self._page(query)
        try:
            return self._edit(method, data)
        except (ValueError, KeyError, TypeError) as e:
            return self._reply(400, {"error": {"status": 400, "message": str(e)}})

    def _page(self, query):
        limit = int(query.get("limit", ["20"])[0])
        offset = int(query.get("offset", ["0"])[0])
        if not 1 <= limit <= 50:
            return self._reply(400, {"error": {"status": 400, "message": "limit must be 1..50"}})
        page = range(offset, min(offset + limit, len(self.items)))
        more = offset + limit < len(self.items)
        return self._reply(200, {"items": [self._entry(i) for i in page], "total": len(self.items), "next": "more" if more else None})

    def _entry(self, i):
        if i in self.raw:
            return self.raw[i]
        uri = self.items[i]
        item = {"id": uri.rsplit(":", 1)[-1], "uri": uri, "type": "track"}
        if uri in self.relinked:
            playable = self.relinked[uri]
            item = {"id": playable.rsplit(":", 1)[-1], "uri": playable, "type": "track", "linked_from": {"uri": uri}}
        return {"added_at": "2026-01-01T00:00:00Z", "is_local": False, "item": item}

    def _edit(self, method, data):
        if method == "POST":
            edit = Add(tuple(data["uris"]), data["position"])
        elif method == "PUT":
            self._check_snapshot(data)
            if data.get("range_length", 1) != 1:
                raise ValueError("only one item moves at a time")
            edit = Move(data["range_start"], data["insert_before"])
        elif method == "DELETE":
            self._check_snapshot(data)
            edit = Remove(tuple(entry["uri"] for entry in data["items"]))
        else:
            return self._reply(405, {})
        self.items = apply(self.items, edit)
        self._version += 1
        return self._reply(201 if method == "POST" else 200, {"snapshot_id": self.snapshot})

    def _check_snapshot(self, data):
        if data.get("snapshot_id") != self.snapshot:
            raise ValueError(f"snapshot_id {data.get('snapshot_id')!r} is not the current {self.snapshot!r}")
