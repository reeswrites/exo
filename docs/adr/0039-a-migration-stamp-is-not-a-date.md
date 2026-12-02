# ADR-0039 — A migration stamp is not a date

Date: 2026-12-02 · Status: accepted

## Context

A note's `created` is read as when the writing happened: it orders search
results, fills `around_the_time`, sets a window's edges, and is what any
analysis over time (which ideas came back years apart) rests on.

For a Notion page with no date property, the fetcher fell back to Notion's
`created_time`. That is the authoring date only when the page was written in
Notion. A page moved in from another workspace — by an import, a duplicate, a
move between workspaces — gets the move as its `created_time`, and so do all
the pages moved with it. Notion's `last_edited_time` is the move as well. The
system-created time records migration, not authorship.

The reference instance found 442 such pages: one afternoon's move from an older
workspace, 439 of them created by one user in one hour. Every one read as
writing from that afternoon. Nothing marked them; they were the largest single
day in the corpus and indistinguishable from a day of real writing. Searching
for another source of dates turned up a year or a bound for about 48 of them
(a folder named for its year, a blog post that quotes the note, a dated entry in
the body) and nothing for the rest.

## Decision

**A migration stamp is not a date. A page whose only date is one is indexed
undated, and says why.**

1. **The rule is the instance's.** `[notion_writing] import_windows` lists
   `[start, end)` ranges of `created_time` that were a move;
   `importer_ids` (optional) narrows them to the users the move ran as. Both
   set: inside a window AND by one of those users. Only ids: every page those
   users created — right for a dedicated importer account, wrong for the
   owner's own, who also writes. Neither: nothing is stamped, which is the
   behaviour before this ADR. No id, window or date lives in the engine.
2. **Every Notion note records `created_basis`**: `apple` (the archive's
   `Created` property), `property` (`Started` / `First seen`), `native`
   (`created_time`, written in Notion), `import` (a migration stamp), or
   `override`. The basis is decided at load time from the cache, so changing
   the rule re-dates every page on the next rebuild without a fetch. The cache
   keeps what Notion said.
3. **An `import` page has no `created`** (NULL), on its note row and on its
   spans. It stays indexed, searched and served; it is absent from the
   timeline, not filed under the day of the move.
4. **The owner can date what Notion cannot.** `notion-dates.json` at the
   instance root (path: `[notion_writing] created_overrides`, or
   `EXO_NOTION_DATES`) maps a page id to `{created: "YYYY-MM-DD"}` or
   `{created_approx: "2020"}`, plus `basis` and `note`. An exact date becomes
   `created`; an approximate one is kept in `created_approx` and leaves
   `created` NULL, because a year is not a day and `substr(created,1,10)
   BETWEEN …` would misfile it. Either way `created_basis = "override"` and
   `created_note` says what it rests on. An override wins over every other
   source, on new Notion rows and on vault notes adopted onto that page. The
   engine ships no such file; the instance writes its own.
5. `created_basis`, `created_approx` and `created_note` are outside the note id,
   like `dated_by` and `authorship`. Re-dating re-mints nothing.

## Why NULL rather than a sentinel

`created` is already nullable on `t1_notes`: vault notes without a frontmatter
date have always been NULL, so every reader was written to survive it. The
audit:

- **D1 row diff** keys `t1_notes` on `(id, origin_ref)` (`publish_cf._DIFF_KEY`
  only adds `created` for `t0_music`). Neither moves, so 442 rows change
  digest and are updated in place: no duplicate key, no new row, no lost row.
- **The nightly shrink guard** compares row counts per table; counts are
  unchanged. The new columns change `t1_notes`' shape, so that table reloads
  whole once (as any added column does), and the D1 table gains three columns.
- **`around_the_time`** filters `substr(created,1,10) BETWEEN ? AND ?`; NULL
  never matches, which is the point: the 442 stop crowding the move's week.
- **`notes_on` / `whats_relevant`** return `date: n.created || null`; an
  undated note reports no date rather than a wrong one.
- **`ORDER BY created DESC`** in SQLite puts NULL last, as DuckDB does by default (`brief`
  also says `NULLS LAST`).
- **Quality rules** (`exo/quality.py`) take `max()` and `TRY_CAST` over the
  date column, both of which skip NULL.
- **t2** atoms, vectors, links and affinity never read a note's `created`.
  `first_seen` keys on the id, which does not change.
- **Adoption matching** (`fetch_notion_writing.match`) pairs archive pages to vault notes on
  their Apple `Created` property, which is untouched.

A sentinel (`0000-00-00`, the epoch) would sort, filter and window as a real
date, and every reader would have to learn it. NULL already means "no date"
everywhere.

## Consequences

- The first rebuild after an instance sets its rule moves the stamped pages
  off the timeline. Without the rule nothing changes.
- An approximate date is visible but not usable by date filters. That is
  deliberate; an exact override is the way onto the timeline.
- The same fault can recur for any future source that stamps arrival as
  creation. The rule here is Notion's; another source needs its own.
