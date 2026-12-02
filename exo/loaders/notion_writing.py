"""Notion writing → t1_notes. The index half of `exo fetch-notion-writing`.

Notion is where the owner writes now; Exo keeps a rebuildable copy to search by
meaning. The fetcher leaves `raw/notion-writing/pages.json` — every page the
integration sees, with a rendered body and an authorship verdict. This folds it
into the note rows `t1_index.notes()` has already read from the vault, and does
nothing at all when that file is absent, so an instance that never fetched is
unchanged.

What it does to the record:

  adopt       An Apple Notes archive page matched to a vault note (fetch's
              `match`) enriches that row and never replaces its identity: same
              `source`, same `origin_ref`, same vault folder, same id. The body
              stays the vault's unless the page was edited in Notion after the
              import (someone other than its creator last touched it) AND the
              text actually differs — the importer's markdown differs from the
              vault's in spelling alone (`_x_` vs `*x*`), and swapping that in
              would re-mint every id for nothing.

  versions    A vault note re-imported after an edit sits beside the original as
              `-v2`, `-v3` … under one uuid. Only the newest stays in the index;
              the rest stay on disk and stop being served.

  new         Every other page with a body of at least `min_body_chars`, outside
              the excluded subtrees (`exclude`, e.g. Private), becomes a row of
              its own: `source = "notion-writing"`, `origin_ref =
              raw/notion-writing/<page_id>`. That prefix is a path zone no
              manifest declares until the owner does, so the first publish
              after this fails closed instead of serving pages nobody reviewed.
              Archive pages keep their Apple Notes folder; other pages have
              none, which is the held, unfiled drawer.

  authorship  `payload.authorship` carries the fetch verdict (human / mixed /
              unreviewed / ai, "" where Notion has no say). A page marked ai is
              `author = "machine"`, `grounds = False`: it is not his evidence.
              The column is left out of the id hash — adding a payload column
              otherwise re-mints every note id (CONTRIBUTING), and a reviewer's
              verdict changing is not the note changing.

  spans       A page can hold several voices (ADR-0036). A page that carries
              block labels (`> [!<owner>]`, `[!claude]`, `[!quote]` …), and
              every mixed page, is cut into `t1_span` rows: one per block, each
              with a voice and its own grounds. Its note row is still written —
              same payload, same id — but no longer grounds: what derivation
              may read of it is its grounding spans, and those are only ever
              the owner's (on a mixed or ai page, only once verified verbatim
              against his own words). Whether the page is LISTED is decided on
              its whole body against `min_body_chars`, as for any page; whether
              its spans GROUND, on the owner's characters alone. So a Mixed page
              with nothing of his verified stays a note row — findable, never
              grounding. An unlabeled human or ai page is untouched by all of
              this.

  dates       `created` is when the writing happened, or absent (ADR-0039).
              `payload.created_basis` says what it rests on: `apple` (the
              archive's Created property), `property` (Started / First seen),
              `native` (Notion's created_time: the page was written in Notion),
              `import` (created_time is a migration stamp — the page was moved
              in from another workspace, per `[notion_writing] import_windows`
              / `importer_ids` — so `created` is NULL), or `override` (the
              owner's `notion-dates.json`: an exact `created`, or only a
              `created_approx` such as "2020", which leaves `created` NULL).
              None of these columns is in the id, so re-dating re-mints nothing.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

from .. import config
from ..provenance import Row, stable_id
from ..scripts_impl import fetch_notion_writing as fnw
from . import voice

SOURCE = "notion-writing"


def note_id(source: str, payload: dict) -> str:
    """The note id, as it was before `authorship`, `link` and `notion_id` existed.

    All three are pointers ABOUT a note rather than its content, and adding any
    must not re-mint every Notion note's id (first_seen is keyed on it)."""
    return stable_id(source, "note",
                     *[payload[k] for k in sorted(payload) if k not in _NOT_IDENTITY])


_NOT_IDENTITY = {"authorship", "link", "notion_id", "dated_by",
                 "created_basis", "created_approx", "created_note"}


def _dating(page: dict, rule, overrides: dict) -> tuple[str | None, dict]:
    """(Row.created, the payload columns that say what it rests on).

    An import-stamped page gets NO date: its created_time is the day it was
    moved between workspaces, and a migration stamp is not a date (ADR-0039).
    It stays in the index, undated, with `created_basis = "import"`, so every
    time-based reader (around_the_time, a window, an ORDER BY) passes over it
    rather than filing it under the move. An owner override wins over all."""
    o = overrides.get(page["page_id"])
    if o:
        note = ": ".join(x for x in (o["basis"], o["note"]) if x)
        return (o["created"] or None,
                {"created_basis": "override", "created_approx": o["created_approx"],
                 "created_note": note})
    basis = fnw.created_basis(page, rule)
    created = None if basis == "import" else ((page.get("created") or "")[:10] or None)
    return created, {"created_basis": basis, "created_approx": "", "created_note": ""}


def _loose(s: str) -> str:
    """Text with markdown spelling and whitespace removed, for 'did it change'."""
    s = unicodedata.normalize("NFKC", s or "").casefold().lstrip()
    if s.startswith("# "):                 # the vault opens on its title; Notion doesn't
        s = s.split("\n", 1)[1] if "\n" in s else ""
    s = re.sub(r"^\s*\d+\.\s|[#*_>`~\-\[\]()|]", " ", s, flags=re.M)
    return re.sub(r"\s+", " ", s).strip()


def _edited_in_notion(page: dict) -> bool:
    a = (page.get("created_by") or {}).get("id")
    b = (page.get("last_edited_by") or {}).get("id")
    return bool(a and b and a != b)


def load(path: Path | None = None) -> dict | None:
    p = path or (fnw.cache_dir() / "pages.json")
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


_KEEP = object()


def _rebuild(row: Row, payload: dict, *, author: str | None = None,
             grounds: bool | None = None, created=_KEEP) -> Row:
    return Row(tier=row.tier, zone=row.zone, source=row.source,
               author=author or row.author, payload=payload,
               created=row.created if created is _KEEP else created,
               origin_ref=row.origin_ref,
               grounds=row.grounds if grounds is None else grounds,
               id=note_id(row.source, payload))


def _envelope(verdict: str) -> tuple[str, bool]:
    return ("machine", False) if verdict == "ai" else ("human", True)


# The spans the last `overlay` cut, for the `span` zone (t1_index writes
# `notes` first, in the same process). None until an overlay has run.
_SPANS: list[Row] | None = None


def spans() -> list[Row]:
    """t1_span rows. Runs the notes index if nothing has run it yet."""
    if _SPANS is None:
        from .t1_index import notes
        notes()
    return list(_SPANS or [])


def _span_rows(page: dict, cut: list[dict], *, note_id: str, origin_ref: str,
               title: str, folder: str, created: str | None) -> list[Row]:
    out = []
    for s in cut:
        payload = {"note_id": note_id, "page_id": page["page_id"], "title": title,
                   "folder": folder, "authorship": page.get("authorship", ""),
                   **{k: v for k, v in s.items() if k != "grounds"}}
        out.append(Row(tier="t1", zone="span", source=SOURCE,
                       author=voice.author_of(s["voice"]), payload=payload,
                       created=created, origin_ref=origin_ref, grounds=s["grounds"],
                       id=stable_id(SOURCE, "span", page["page_id"], s["block_id"],
                                    s["ordinal"], s["voice"], s["text"])))
    return out


def _owner_chars(cut: list[dict]) -> int:
    return sum(len(s["text"].strip()) for s in cut if s["grounds"])


def overlay(rows: list[Row], cache: dict | None = None) -> list[Row]:
    global _SPANS
    _SPANS = []
    cache = cache if cache is not None else load()
    if cache is None:
        return rows
    pages = list((cache.get("pages") or {}).values())
    decided = fnw.decisions()
    for p in pages:
        if "body" in p:
            p["authorship"] = fnw.authorship(p, decided)
    archive = fnw._ids("EXO_NOTION_WRITING_ADOPT", "adopt_databases")
    exclude = fnw._names("EXO_NOTION_WRITING_EXCLUDE", "exclude")
    min_chars = int(fnw._cfg("min_body_chars", fnw.MIN_BODY_CHARS))
    rule = fnw._import_rule()
    overrides = fnw.created_overrides()

    vault = [r for r in rows if r.source == "second-brain"
             and r.origin_ref.startswith("raw/import/")]
    notes = [{"origin_ref": r.origin_ref, "title": r.payload.get("title", ""),
              "created": r.created or "", "folder": r.payload.get("folder", ""),
              "uuid": r.payload.get("uuid", ""), "body": r.payload.get("body", ""),
              **_version(r)} for r in vault]
    archive_pages = [p for p in pages if p.get("database") in archive]
    result = fnw.match(archive_pages, notes) if archive_pages else \
        {"map": {}, "ambiguous_pages": [], "superseded_refs": sorted(fnw.newest(notes)[1])}
    adopted = {ref: pid for pid, ref in result["map"].items()}
    by_id = {p["page_id"]: p for p in pages}
    gone = set(result["superseded_refs"])
    held_back = {a["page_id"] for a in result["ambiguous_pages"]}

    def his_words():
        """Where a [!owner] label on a mixed or ai page is checked: his chat
        turns, his vault notes, and human pages (their owner spans only, when
        labeled). Nothing whose verdict is mixed, ai or unreviewed."""
        yield from voice.chat_turns()
        for r in rows:
            if r.zone != "note" or not r.grounds or r.author != "human":
                continue
            pg = by_id.get(adopted.get(r.origin_ref, ""))
            if pg is None or (pg.get("authorship") == "human"
                              and not voice.labeled(pg.get("blocks"))):
                yield r.payload.get("body", "")
        for p in pages:
            if "body" not in p or p.get("authorship") != "human":
                continue
            if voice.labeled(p.get("blocks")):
                yield from (s["text"] for s in voice.page_spans(p, "human") if s["grounds"])
            else:
                yield p["body"]

    verify = voice.Verifier(his_words)
    span_rows: list[Row] = []

    out: list[Row] = []
    for r in rows:
        if r.origin_ref in gone:
            continue
        if r.zone != "note":
            out.append(r)
            continue
        pid = adopted.get(r.origin_ref)
        page = by_id.get(pid) if pid else None
        payload = dict(r.payload)
        payload["authorship"] = (page or {}).get("authorship", "") if page and "body" in page else ""
        # The Notion page this vault note was adopted onto, so a hit on it (or on
        # any atom cut from it) can be opened where the note now lives. Empty for
        # a vault note Notion never received.
        payload["notion_id"] = pid or ""
        if page and "body" in page and _edited_in_notion(page) \
                and _loose(page["body"]) != _loose(payload.get("body", "")):
            payload["body"] = page["body"]
        author, grounds = _envelope(payload["authorship"]) if payload["authorship"] \
            else (r.author, r.grounds)
        has_body = bool(page and "body" in page)
        cut = voice.page_spans(page, payload["authorship"], verify) if has_body else []
        if has_body and voice.spanned(page, payload["authorship"]):
            grounds = False        # the spans say what of it is his
        # The vault's date is the Apple one and stands; only an owner override
        # (keyed on the Notion page) replaces it.
        created = _KEEP
        if pid and pid in overrides:
            created, dating = _dating({"page_id": pid}, rule, overrides)
            payload.update(dating)
        new = _rebuild(r, payload, author=author, grounds=grounds, created=created)
        out.append(new)
        span_rows += _span_rows(page, cut, note_id=new.id, origin_ref=new.origin_ref,
                                title=payload.get("title", ""),
                                folder=payload.get("folder", ""), created=new.created)

    taken = set(result["map"]) | held_back
    for p in sorted(pages, key=lambda p: p["page_id"]):
        if p["page_id"] in taken or "body" not in p:
            continue
        if fnw.under(p, exclude):
            continue
        cut = voice.page_spans(p, p["authorship"], verify)
        is_spanned = voice.spanned(p, p["authorship"])
        is_archive = p.get("database") in archive
        folder = p.get("folder", "") if is_archive else ""
        created, dating = _dating(p, rule, overrides)
        whole = p.get("body_chars", len(p["body"]))
        if is_spanned and _owner_chars(cut) < min_chars:
            # Not enough of it his to ground: none of its spans does. The page
            # itself is still listed below if it is writing at all — a Mixed
            # page is findable, it just never grounds (ADR-0036, "Listed, not
            # grounding").
            for s_ in cut:
                if s_["grounds"]:
                    s_["grounds"], s_["flag"] = False, "page under min_body_chars"
        if whole < min_chars:
            # Not writing. Its spans are still kept, and none of them grounds.
            span_rows += _span_rows(p, cut, note_id="", origin_ref=f"raw/notion-writing/{p['page_id']}",
                                    title=p.get("title", ""), folder=folder, created=created)
            continue
        author, grounds = _envelope(p["authorship"])
        if is_spanned:
            grounds = False
        payload = {
            "title": p.get("title", ""),
            "note_type": "raw",
            "voice": "",
            "facet": "",
            "folder": folder,
            "uuid": p["page_id"],
            "body": p["body"],
            "authorship": p["authorship"],
            "link": p.get("chat_url", ""),
            # The Notion page id: `uuid` already is one for these rows, but
            # vault notes carry theirs in `notion_id`, so every note answers the
            # same question in the same column.
            "notion_id": p["page_id"],
            # Which Notion property dated the row ("" = page creation time).
            "dated_by": p.get("dated_by", ""),
            # What `created` rests on: native | apple | property | import |
            # override. "import" rows have no `created` (ADR-0039).
            **dating,
        }
        new = Row(tier="t1", zone="note", source=SOURCE, author=author,
                  payload=payload, created=created,
                  origin_ref=f"raw/notion-writing/{p['page_id']}",
                  grounds=grounds, id=note_id(SOURCE, payload))
        out.append(new)
        span_rows += _span_rows(p, cut, note_id=new.id, origin_ref=new.origin_ref,
                                title=payload["title"], folder=folder, created=created)
    _SPANS = span_rows
    return out


def _version(r: Row) -> dict:
    """`modified` / `version` live in the vault file's frontmatter, not the row."""
    try:
        from .t1_index import _split_frontmatter
        fm, _ = _split_frontmatter((config.VAULT / r.origin_ref).read_text(
            encoding="utf-8", errors="replace"))
    except OSError:
        return {"modified": "", "version": 1}
    v = str(fm.get("version") or "1")
    return {"modified": str(fm.get("modified") or ""), "version": int(v) if v.isdigit() else 1}
