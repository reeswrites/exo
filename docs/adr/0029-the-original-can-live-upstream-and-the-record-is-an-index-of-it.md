# ADR-0029 — The original can live upstream, and the record is an index of it

Status: accepted · 2026-11-30 · supersedes part of [ADR-0018](0018-the-notes-tree-is-the-original-and-the-bucket-is-a-mirror.md) (Context, last two paragraphs; Decision §1 as it applies to notes from an upstream declared original) and the "T1 — authored" and "the note file" entries in `CONTEXT.md`

## Context

`CONTEXT.md` says two things about authored writing that were true when they
were written:

> Your markdown remains the source of truth; what sits in T1 is a rebuilt
> projection of it, never a second original. *(T1 — authored)*

> The landed markdown … It is the original, not a cache of one. *(the note file)*

ADR-0018 made the second one policy. A landed note sits somewhere between a
mirror and an original, which end is "a property of a silo, and it changes
without notice", so the tree was treated as an original throughout: treating an
original as a mirror loses writing, and the reverse only costs disk.

That reasoning was about a tree that writing landed *in*. The writing has moved.
The owner now writes in Notion, through the API, every day, and the engine
already stopped landing it as files: `fetch-notion-writing` reads every page into
`raw/notion-writing/pages.json`, and `loaders/notion_writing.py` folds that cache
into `t1_notes` as an overlay — no file under `notes/` is written for a Notion
page at all. The fetcher's own docstring already says it: "Notion is the source
of truth for the owner's writing; Exo's copy is an index." The code moved and
the glossary did not.

Leaving the old sentences in place is not harmless. A reader of `CONTEXT.md`
would conclude that an edit to the record is an edit to the writing, that the
landed tree is where to restore from, and that Exo is a place writing should be
done. All three are now wrong, and the third one is exactly the pressure
ADR-0006 exists to refuse.

## Decision

**1. An instance may declare an upstream the original for its authored
writing.** Where it does, that upstream is the thing itself and Exo's copy is a
rebuildable index over it — searchable by meaning, joinable to the rest of the
record, published by decision — and never a second original. For this instance's
owner that upstream is Notion, for everything under the root page the
integration is connected to.

**2. Writes happen upstream, never through Exo.** To change a note, change the
page. Nothing in the engine writes back to a declared original, and the read
surface stays read-only by construction (ADR-0006) — this ADR gives it no new
door, because the place to author already exists and is not this one.

**3. What ADR-0018 still governs.** Notes from a source with no live upstream
(`apple`, a `files` directory that was the thing lost, a Notion *export* zip) are
still landed under `notes/`, still committed, and the tree is still the original
for them, because for them nothing else is. The vault's imported Apple Notes
archive under `raw/import/` stays on disk as the historical original of the
import; where a page adopted one of those notes and was edited in Notion
afterwards, the page wins, which is what the overlay already does.

**4. What does not change, and is not up for change here:**

- **The tiers and the wall.** T1 is still the authored tier; derivation still
  reads T0 and T1 and never T2. "Authored" was always a claim about *who* wrote
  a row, not about *where* its bytes are kept, so moving the original upstream
  changes nothing about which rows ground.
- **Grounds and authorship.** A page marked AI-drafted still lands
  `author = "machine"`, `grounds = False`.
- **Fail-closed publication.** Every zone, folder and path zone still needs an
  explicit serve or hold, and held material is absent from the projection rather
  than filtered from it. An upstream being the original says nothing about what
  may leave this machine.
- **The read-only surface** (ADR-0006, ADR-0013).
- **The mirror is one-directional** (ADR-0018 §2), and corpus embedding stays on
  the ingest leg (ADR-0018 §5).

## Consequences

- `CONTEXT.md`'s "T1 — authored" and "the note file" entries are reworded to say
  this, with a pointer here.
- The restore path for Notion writing is Notion. The record's own copy —
  `pages.json`, and the zones built from it — rebuilds from a fetch. What
  ADR-0018 warned about is now an accepted risk rather than a hidden one: a
  Notion page is a mirror while the account exists and the only copy the morning
  it does not. The cache in `raw/` is the fallback, and it is a read of the
  pages, not a backup of the workspace. An instance that wants more than that
  should take a periodic Notion export and land it with the `notion` export
  road, which ADR-0018 still treats as an original.
- A fetch that would shrink the cache by more than a tenth still refuses
  (`fetch_notion_writing.MAX_DROP`). With the upstream as the original, that
  guard is the only thing between a revoked integration and an index that has
  quietly forgotten most of the writing.
- New zones that read a database of the same upstream — the memories zone
  (ADR-0030) is the first — are indexes of it on the same terms.

## Alternatives rejected

- **Keep the tree as the original and land Notion pages as files.** This was the
  `ingest-notes notion` road. It would make the claim in `CONTEXT.md` true again
  at the cost of two originals that disagree whenever a page is edited, and it
  re-mints the archive's ids. The overlay was built to avoid exactly that.
- **Leave `CONTEXT.md` as it was and note the exception in the fetcher.** The
  glossary is what a reader trusts first. A rule that is false in the glossary
  and true only in a docstring is a rule nobody follows.
