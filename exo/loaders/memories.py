"""T1 memory loader — `t1_memory` from `exo fetch-memories`' cache (ADR-0030).

One row per standing fact, preference or decision about the owner, kept in a
Notion database the owner reviews. The database is the original; this zone is a
rebuildable index of it (ADR-0029), and it does nothing at all when the cache is
absent, so an instance that never fetched gets an empty zone.

The tier is T1 because a Confirmed memory is authored: the owner read the line
and said yes to it, and confirming IS authorship — the same act as typing it,
whoever drafted the words. Status decides the envelope, row by row:

  Confirmed    author=human,  grounds=True    his record; servable
  Pending      author=machine, grounds=False  a proposal nobody has accepted.
                                              Never grounds, never served.
  Superseded   grounds=False                  history. Kept, so a reader can see
                                              what changed; never current evidence.

Anything else the Status column says — blank, a typo, a status added in Notion
later — is read as Pending. A memory is promoted by the owner's word and by
nothing else, so an unrecognised word cannot promote one.

`superseded` is true when the Status says so OR a `Superseded by` relation is
set: a row can be replaced in Notion and its Status left behind, and the newer
row is the one a reader should see.

Keyed on the Notion page id, not the payload: a memory's wording is edited and
its status flips, and neither should make it a different memory (the same
reason `t0_attention_thread` keys on its page).
"""
from __future__ import annotations

import json

from .. import config
from ..provenance import Row, stable_id

CACHE = "memories-cache.json"
SOURCE = "notion/memories"

# What the Authorship select may say, folded onto the vocabulary notes use.
# Anything else non-empty — the owner's name, "Mine", "Human" — is his.
_AUTHORSHIP = {"ai": "ai", "claude": "ai", "mixed": "mixed"}


def authorship(raw: str) -> str:
    raw = (raw or "").strip().lower()
    if not raw:
        return ""
    return _AUTHORSHIP.get(raw, "human")


def envelope(status: str) -> tuple[str, bool]:
    """(author, grounds) for one Status. Only Confirmed grounds."""
    if status == "Confirmed":
        return "human", True
    return "machine", False


def is_superseded(m: dict) -> bool:
    return m.get("status") == "Superseded" or bool(m.get("superseded_by"))


def row(m: dict) -> Row:
    status = m.get("status") or ""
    if status not in ("Confirmed", "Superseded"):
        status = "Pending"
    author, grounds = envelope(status)
    if status == "Superseded" and authorship(m.get("authorship", "")) == "human":
        # Still his words, only no longer current. Not grounds either way.
        author = "human"
    return Row(
        tier="t1", zone="memory", source=SOURCE, author=author, grounds=grounds,
        created=(m.get("synced_at") or m.get("created") or "")[:10] or None,
        origin_ref=m.get("page_id", ""),
        id=stable_id("memory", m.get("page_id", "")),
        payload={
            "memory": m.get("memory", ""),
            "subject": m.get("subject", ""),
            # His words, verbatim, where the row has some. `memory` may be a
            # model's paraphrase even when Confirmed; this never is.
            "quote": m.get("quote", ""),
            "status": status,
            # What the owner typed in Status, when it was not one of the three.
            "status_raw": "" if status == (m.get("status") or "") else (m.get("status") or ""),
            "type": m.get("type", ""),
            "authorship": authorship(m.get("authorship", "")),
            "source_kind": m.get("source", ""),
            "source_path": m.get("source_path", ""),
            "source_link": m.get("source_link", ""),
            "line_key": m.get("line_key", ""),
            "synced_at": m.get("synced_at") or "",
            "superseded": is_superseded(m),
            "superseded_by": json.dumps(m.get("superseded_by") or []),
            "supersedes": json.dumps(m.get("supersedes") or []),
            # The page itself, same column notes use, so a hit opens in Notion.
            "notion_id": m.get("page_id", ""),
            "edited": m.get("edited", ""),
        },
    )


def load() -> list[Row]:
    path = config.EXPORTS / CACHE
    if not path.exists():
        return []
    try:
        memories = json.loads(path.read_text(encoding="utf-8")).get("memories", [])
    except (json.JSONDecodeError, OSError, UnicodeDecodeError, AttributeError):
        print(f"  memory: {CACHE} is unreadable — skipping")
        return []
    rows = [row(m) for m in memories if m.get("page_id") and m.get("memory")]
    by: dict[str, int] = {}
    for r in rows:
        by[r.payload["status"]] = by.get(r.payload["status"], 0) + 1
    print(f"  memory: {len(rows):,} from {CACHE} ("
          + ", ".join(f"{n:,} {s}" for s, n in sorted(by.items())) + ")")
    return rows
