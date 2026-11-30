"""`exo fetch-memories` — the owner's standing memories, from a Notion database.

One row per fact, preference or decision about the owner, each a sentence in
properties rather than a page of prose (ADR-0030). That is why this is its own
fetcher and not the notion-writing one: `fetch-notion-writing` decides what is
writing by `body_chars >= min_body_chars`, and a memory is a one-liner with no
body at all, so every one of them would fall out of the index as a bare row.

This file only fetches, into `memories-cache.json`; `loaders.memories` turns
the cache into `t1_memory`. Properties only — a body is never read.

Expected properties (a missing one reads as empty, never an error):

    Memory          title     the memory, one plain line
    Subject         text      who or what it is about
    Quote           text      the owner's own words, verbatim, where there are some
    Source          select    where it came from: a chat, a digest, the owner, a save …
    Source path     text      where it came from inside that source
    Source link     url       a link back to it
    Status          select    Pending | Confirmed | Superseded
    Type            select    Fact | Preference | Decision | Person | Project
    Authorship      select    AI | Mixed | <the owner>
    Line key        text      a stable key for the source line it was lifted from
    Synced at       date
    Superseded by   relation  -> another row of this database
    Supersedes      relation  -> another row of this database

`Status` is the whole publication question and it is the OWNER's word, which is
why it is copied verbatim and normalised only for case. An unrecognised status
is kept as written, and the loader treats it as Pending: a typo must not serve.

Which database: `EXO_MEMORIES_DATABASE`, else `[memories] database` in exo.toml.
The id is the database's, as API version 2022-06-28 addresses it — not a
`collection://` data-source id, which that version does not know.

The shrink guard is tight. Memories are superseded, not deleted, so a row that
disappears is unusual, and half the database vanishing is a revoked integration
or a truncated query rather than an edit.
"""
from __future__ import annotations

import os

from .. import config
from ..notes.sources.notion import api
from . import _fetch

CACHE = "memories-cache.json"
KEY = "memories"
MAX_DROP = 0.25

STATUSES = ("Pending", "Confirmed", "Superseded")


def database_id() -> str:
    raw = (os.environ.get("EXO_MEMORIES_DATABASE", "").strip()
           or str(config.setting("memories", "database", "") or "").strip())
    return api._norm_id(raw.removeprefix("collection://"))


def _prop(page: dict, name: str) -> dict:
    return (page.get("properties") or {}).get(name) or {}


def _text(page: dict, name: str) -> str:
    return api._prop_text(_prop(page, name)).strip()


def _title(page: dict) -> str:
    for prop in (page.get("properties") or {}).values():
        if prop.get("type") == "title":
            return "".join(p.get("plain_text", "") for p in prop.get("title") or []).strip()
    return ""


def _date(page: dict, name: str) -> str | None:
    value = _prop(page, name).get("date") or {}
    return (value.get("start") or "").strip() or None


def _relation(page: dict, name: str) -> list[str]:
    """Related page ids, dashless. A relation over 25 targets is truncated by the
    API (`has_more`); a memory superseding 25 others is not a shape that occurs."""
    return sorted(api._norm_id(r.get("id", ""))
                  for r in _prop(page, name).get("relation") or [] if r.get("id"))


def status_of(raw: str) -> str:
    """The owner's Status, case-normalised onto the known three, else as written."""
    for s in STATUSES:
        if raw.strip().lower() == s.lower():
            return s
    return raw.strip()


def parse(page: dict) -> dict | None:
    """One Notion row -> one cache entry, or None for a row with no memory in it."""
    memory = _title(page)
    if not memory:
        return None
    return {
        "page_id": api._norm_id(page.get("id", "")),
        "memory": memory,
        "subject": _text(page, "Subject"),
        "quote": _text(page, "Quote"),
        "source": _text(page, "Source"),
        "source_path": _text(page, "Source path"),
        "source_link": _text(page, "Source link"),
        "status": status_of(_text(page, "Status")),
        "type": _text(page, "Type"),
        "authorship": _text(page, "Authorship"),
        "line_key": _text(page, "Line key"),
        "synced_at": _date(page, "Synced at"),
        "superseded_by": _relation(page, "Superseded by"),
        "supersedes": _relation(page, "Supersedes"),
        "created": page.get("created_time", ""),
        "edited": page.get("last_edited_time", ""),
        "url": page.get("url", ""),
    }


def run() -> int:
    database = database_id()
    if not database:
        print("fetch-memories: set EXO_MEMORIES_DATABASE or [memories] database in exo.toml")
        return 1
    try:
        pages = list(api._paged(f"/databases/{database}/query", method="POST", body={}))
    except api.NotionError as exc:
        print(f"  fetch failed: {exc} — keeping the existing cache")
        return 1

    rows = [m for m in (parse(p) for p in pages
                        if not (p.get("archived") or p.get("in_trash"))) if m]
    had, _ = _fetch.read_cache(CACHE, KEY)
    if not rows and had:
        print("fetch-memories: the query returned no memories — refusing to overwrite the cache")
        return 1
    if len(rows) < int(len(had) * (1 - MAX_DROP)):
        print(f"fetch-memories: {len(rows):,} memories, but the cache held {len(had):,} — "
              f"more than {MAX_DROP:.0%} gone in one run; refusing to write")
        return 1

    path = _fetch.write_cache(CACHE, KEY, rows, had=0)
    by: dict[str, int] = {}
    for m in rows:
        by[m["status"] or "?"] = by.get(m["status"] or "?", 0) + 1
    print(f"  wrote {len(rows):,} memories ("
          + ", ".join(f"{n:,} {s}" for s, n in sorted(by.items())) + f") -> {path.name}")
    return 0
