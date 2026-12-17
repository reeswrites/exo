# ADR-0043 — A dropped film is a film with a status

Status: accepted · 2026-12-17

## Context

`t0_film` held only what Letterboxd recorded as watched: the ratings export and
the diary feed. A film the owner started and abandoned is in neither. Letterboxd
has no "did not finish" status, so members who track it keep a plain list, and
nothing in Exo read lists.

The cost showed up where it matters most. `ratings(title:)` is the "have I seen
X?" check every recommender is told to run before suggesting something
(ADR-0007's lookup shape), and for an abandoned film it answered "no title
matching ... Not in the record". An assistant then recommended the film back.
A drop is also a taste signal in its own right, and the strongest negative one
the record could carry, since the owner rarely rates low.

The list is titles only: no date, no rating, no note.

## Decision

**The owner's didn't-finish list is a source, and each film on it is a row in
`t0_film` with `status = 'dropped'`. Every other film row gets
`status = 'watched'`.**

1. **Fetched, not exported.** `exo fetch-letterboxd-dropped` reads the public
   list page(s) (`LETTERBOXD_USER`, `LETTERBOXD_DROPPED_LIST` = the list's slug)
   into `raw/exports/letterboxd-dropped-cache.json`, stdlib only, as
   `fetch-letterboxd-avg` already reads film pages. The list is a format anyone
   on Letterboxd can hold, so it ships in the engine (ADR-0014).
2. **A list is a state, not a window.** The page shows every film on the list,
   so the cache is rewritten whole each run, like the Goodreads shelves, and a
   film taken off the list (finished after all) leaves it. The grow-only guard
   that protects the diary feed does not apply. Two guards do: a parse to zero
   films is a markup change and writes nothing, and a page that fails to load
   writes nothing, because the pages that did load would un-drop every film on
   the one that did not.
3. **One table, one column, like books.** `t0_book` already keeps the whole
   library in one table and says which shelf each row is on; `t0_anime` does
   the same with its list status. A separate dropped-films table would make
   every "have I seen X?" a two-table question that callers would forget half
   of. The loader joins on the same title+year identity the film merge uses, so
   a dropped film cannot appear twice. **Watched wins:** a film already logged
   as watched and also on the list stays `watched`, its date and rating
   untouched (the owner's call, 2026-12-17: a logged watch is the stronger
   record, and a drop may have been finished later). Only a film never logged
   becomes a `dropped` row, undated and unrated.
4. **Status is not identity.** Like `director`, `status` stays out of the row
   id, so adding the column re-mints nothing and a film moving on or off the
   list stays the same film.
5. **What the surface does with it.**
   - `ratings(title:)` returns `status` on film rows, and its note says a
     dropped film was tried and abandoned, not unseen.
   - `ratings(dropped:true)` lists every dropped film, by title.
   - Ranked `ratings` is unchanged: a drop has no rating, so it never enters a
     ranking.
   - `consumption` and `medium` count watched films only and report `dropped`
     beside them, the way books report the to-read shelf.
   - `streaming` already excludes every `t0_film` title, so a dropped film is
     never offered back. No change was needed.
   - Date-windowed tools (`around_the_time`) never see a drop, which carries
     no date.
   - `fetch-letterboxd-avg` includes the list, so dropped films gain a
     director and a community average like any other.

## Consequences

- `t0_film` gains a column the worker selects. The usual order applies and
  has teeth: pin, `fetch-letterboxd-dropped`, ingest, publish, import, THEN
  deploy. A worker deployed ahead of the column answers `no such column:
  status` on every film lookup.
- The drop says nothing about why. The `dropped:true` note says so, so a caller
  does not read bad timing as dislike.
- If the owner logs a partial watch in the diary as well, the film reads as
  watched and the drop is invisible. That is the chosen trade; telling the two
  apart would need the diary entry id as its own field, as
  `csv_sources.letterboxd` already notes for rewatches.
- Not done: books have the same gap (a `did-not-finish` Goodreads or Notion
  shelf would map onto `shelf` without a new column), and TV drops already come
  from `watching`.
