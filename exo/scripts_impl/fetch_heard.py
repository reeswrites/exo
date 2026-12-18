"""`exo fetch-heard` — records heard outside the scrobble stream, from Notion.

`unheard` knows a record was heard only if Last.fm saw it played. A record heard
on a friend's speaker, at a show or on a phone that does not scrobble came back
as unheard, and nothing could say otherwise. This reads a small Notion database
the owner (or an assistant, in chat) adds a row to, and `loaders.album_pool`
drops those records the same way it drops scrobbled ones — on the loose key, so
"Blonde (Deluxe)" is Blonde.

A Notion database rather than a file in the instance repo: an assistant with
the Notion connector can add a row from a chat, with no commit and no code.

Expected properties (a missing one reads as empty, never an error):

    Album    title    the record, as it is usually spelled
    Artist   text     the act
    Marked   date     when it was marked heard
    Source   select   where the mark came from: chat | the owner

Delete or archive a row to undo it. No new table: the rows only ever subtract
from `t0_album_pool` at load, and the cache is the whole store.

Which database: `EXO_HEARD_DATABASE`, else `[heard] database` in exo.toml. The
database id as API 2022-06-28 addresses it, not a `collection://` id.
"""
from __future__ import annotations

import os

from .. import config
from ..notes.sources.notion import api
from . import _fetch

CACHE = "heard-cache.json"
KEY = "heard"
MAX_DROP = 0.5
GUARD_FROM = 10   # below this many rows, a deletion is an edit, not a failure


def database_id() -> str:
    raw = (os.environ.get("EXO_HEARD_DATABASE", "").strip()
           or str(config.setting("heard", "database", "") or "").strip())
    return api._norm_id(raw.removeprefix("collection://"))


def _title(page: dict) -> str:
    for prop in (page.get("properties") or {}).values():
        if prop.get("type") == "title":
            return "".join(p.get("plain_text", "") for p in prop.get("title") or []).strip()
    return ""


def parse(page: dict) -> dict | None:
    """One Notion row -> one cache entry, or None for a row missing either half."""
    props = page.get("properties") or {}
    album = _title(page)
    artist = api._prop_text(props.get("Artist") or {}).strip()
    if not album or not artist:
        return None
    marked = ((props.get("Marked") or {}).get("date") or {}).get("start") or None
    return {
        "page_id": api._norm_id(page.get("id", "")),
        "artist": artist,
        "album": album,
        "marked": marked or (page.get("created_time") or "")[:10] or None,
        "source": api._prop_text(props.get("Source") or {}).strip(),
    }


def run() -> int:
    database = database_id()
    if not database:
        print("fetch-heard: set EXO_HEARD_DATABASE or [heard] database in exo.toml")
        return 1
    try:
        pages = list(api._paged(f"/databases/{database}/query", method="POST", body={}))
    except api.NotionError as exc:
        print(f"  fetch failed: {exc} — keeping the existing cache")
        return 1

    rows = [h for h in (parse(p) for p in pages
                        if not (p.get("archived") or p.get("in_trash"))) if h]
    had, _ = _fetch.read_cache(CACHE, KEY)
    if len(had) >= GUARD_FROM and len(rows) < int(len(had) * (1 - MAX_DROP)):
        print(f"fetch-heard: {len(rows):,} records, but the cache held {len(had):,} — "
              f"more than {MAX_DROP:.0%} gone in one run; refusing to write")
        return 1
    path = _fetch.write_cache(CACHE, KEY, rows, had=0)
    print(f"  wrote {len(rows):,} records heard outside Last.fm -> {path.name}")
    return 0
