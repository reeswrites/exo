# ADR-0044 — Heard is not only what scrobbled

Status: accepted · 2026-12-18

## Context

`unheard` (the `t0_album_pool` zone) drops a record when the scrobble stream
names it, on a loose title match, and the worker drops what is on the vinyl
shelf. A record heard where nothing scrobbles — a friend's speaker, a show, a
phone without the app — has no trace in either, so it came back as unheard and
got recommended to someone who had already decided about it. Nothing in the
record could say otherwise.

The pool also listed singles and EPs as records, because `artist.getTopAlbums`
and `tag.getTopAlbums` do not tell them apart.

## Decision

1. **A small Notion database is the store.** Album (title), Artist (text),
   Marked (date), Source (select: chat, or the owner). An assistant with the
   Notion connector can add a row from a chat with no commit and no code,
   which a file in the instance repo could not offer. Delete or archive a row
   to undo the mark.
2. **Fetched into a cache, subtracted at load.** `exo fetch-heard` reads it
   into `heard-cache.json` (`EXO_HEARD_DATABASE`, else `[heard] database`).
   `loaders.album_pool` adds those records to the heard set and drops them on
   the same loose key as scrobbles. **No new table**: the rows only ever
   subtract, and the cache is the whole store. The cache is a state, rewritten
   whole each run; the shrink guard only refuses a store of ten or more rows
   losing over half at once, so a single undo always goes through.
3. **Albums only, decided at load.** The fetcher asks `album.getInfo` per
   candidate (track count, summed duration — 0 when any track lacks one) within
   the existing budget, and `album_pool.is_short` drops a release titled
   "- Single"/"- EP", tagged `single`/`ep`, under five tracks, or under twenty
   minutes with fewer than eight tracks. No track list means kept: unknown is
   not short. Thresholds live in the loader so a change needs no re-ask.

## Consequences

- A mark lands on the next nightly load; nothing changes in the worker, so no
  deploy.
- A misspelt row subtracts nothing (loose matching forgives editions and
  punctuation, not a different title). The row stays visible in Notion to fix.
- The store says "heard", not "liked": it is not a rating and nothing reads it
  as one.
