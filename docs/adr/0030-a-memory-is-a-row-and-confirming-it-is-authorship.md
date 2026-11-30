# ADR-0030 — A memory is a row, and confirming it is authorship

Status: accepted · 2026-11-30

## Context

Assistants keep memories about the owner: one-line facts, preferences and
decisions ("prefers walking to driving", "decided to house-hack before buying
land"). They are kept by each vendor, in each vendor's format, and they leave
with the vendor — which is the situation Exo exists to end. They are also the
highest-value context there is per byte, and nothing in the record held them.

The owner now keeps them in a Notion database (ADR-0029: Notion is the original
for authored material), one row per memory, with its source, the owner's own
words where there are some, and a Status the owner sets. Rows arrive from
several places — an assistant's memory export, a nightly digest of chats, an
explicit "remember this" — and most of them arrive *proposed*, worded by a
model.

Two things in the engine did not fit that shape.

- **The notes loader cannot see them.** `fetch-notion-writing` decides what is
  writing by body length (`min_body_chars`, 200), and a memory is a title and
  some properties with no body. Every one would fall out as a bare row.
- **The tiers had no word for "proposed".** T1 is written by the owner, by hand;
  a model's proposal is not that. But a proposal the owner read and accepted is
  — and the same row moves from one to the other when the owner flips a select.

## Decision

**1. Memories are their own zone, `t1_memory`, fetched by their own command.**
`exo fetch-memories` queries one database (named by the instance, never by the
engine — ADR-0014) and caches its rows' properties; it never reads a body.
`loaders/memories.py` builds the zone. The notes fetcher skips that database's
bodies, so a memory cannot arrive a second time as a note.

**2. Status sets the envelope, row by row, and confirming is authorship.**

| Status | author | grounds | served | in the brief |
|---|---|---|---|---|
| Confirmed | human | yes | yes | yes, unless superseded |
| Pending | machine | no | **never** | no |
| Superseded | (as written) | no | no | no |

A Confirmed row is T1 in the full sense: the owner read the line and said yes,
and that act is authorship whoever drafted the words — the same reasoning that
lets an owner's decision file mark a page human. The row keeps `authorship`
(ai / mixed / human) as provenance, and `quote` holds the owner's verbatim words
where there are any, so a reader can still tell the line he confirmed from the
words he said.

A Pending row is a proposal. It is held — never grounds, never served, never in
the brief. It lives in the record so the owner's own tools can count and review
it; nothing remote can reach it.

A Superseded row is history. It is kept, because what changed is itself worth
knowing on the machine that holds it, and it is never presented as current. A
row is superseded when its Status says so *or* a `Superseded by` relation is
set, since the relation is the one the owner is most likely to fill in and the
Status the one most likely to be left behind.

**Any other Status — blank, a typo, a value added later — reads as Pending.**
Promotion is the owner's word and nothing else, so an unrecognised word cannot
promote.

**3. Publication is fail-closed twice.** The zone must be declared in
`serve-manifest.json` like every other. Declaring it `serve` publishes Confirmed
rows *only*, and that filter is in the engine, not in the manifest: there is no
setting that serves proposals, because "serve what a model proposed and nobody
accepted" is not a decision the manifest should be able to express. An instance
may also name `memories.hold_subjects` — subjects whose Confirmed rows still
never leave, matched whole, not by pattern (ADR-0009). That is a second lock;
the first is that material which must never leave is kept out of the database by
where it is kept.

**4. The brief carries a "Standing memories" section** — Confirmed,
not-superseded rows, newest synced first, capped at a dozen one-liners, and
yielding before the index like every other prose section. It says that
confirming is authorship and that the wording may have been drafted, so the
brief's own claim ("quoted lines are their words verbatim") stays true: memories
are listed, not quoted.

**5. The surface gets a read-only `memories` tool** (`class: authored`,
`domain: mind`, `kind: text`, ADR-0015), filtering by subject, type and text,
returning each row's status, source and source link. Ordered by when the row
was synced (`recent` / `oldest`), a measured fact (ADR-0013 §1). It re-checks
`status = 'Confirmed'` itself — a second lock behind publication, not a
substitute for it.

**6. Writes never come through Exo.** A new memory is saved by writing a row to
the database, as Pending. ADR-0006 is not amended: the surface has no door for
this and gets none.

## Consequences

- An empty or absent cache still writes an empty zone, so **every instance's
  manifest must declare `t1_memory`** before its next publish, or the publish
  refuses. The template and the fixture declare it. That refusal is the
  fail-closed rule working, and it lands on whoever bumps the engine.
- `t1_memory` keys on the Notion page id, not the wording: a row reworded or
  promoted is the same memory, and `first_seen` does not re-mint.
- The brief grows by up to ~1.5KB. The section yields whole before the index,
  so the capability index is unaffected (`tests/test_brief.py`).
- A memory's wording can be a model's even when Confirmed. The tool and the
  brief both say so; a caller that quotes `memory` as the owner's own sentence
  has misread a field that is labelled.

## Alternatives rejected

- **Lower `min_body_chars` so memories ride in as notes.** They would be notes
  with no folder, no status, and atoms cut from one-line bodies, and the
  Pending/Confirmed distinction would have nowhere to live.
- **T0 with `author = machine`, like attention threads.** Right for a Pending row
  and wrong for a Confirmed one, which is the owner's own record. A tier is who
  may write; the owner confirming is the owner writing.
- **Serve Pending rows marked as proposals.** A proposal served is a proposal
  quoted, and the whole point of the Status column is that it has not been
  accepted yet.
- **A write tool that saves a memory as Pending.** ADR-0006's quarantine-zone
  door, built before the loss has been felt. The database already takes a row
  from any agent that can reach Notion.
