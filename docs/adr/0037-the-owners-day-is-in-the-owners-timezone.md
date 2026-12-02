# ADR-0037 — The owner's day is in the owner's timezone; timestamps stay UTC

Date: 2026-12-02 · Status: accepted

## Context

The item spine (ADR-0002) writes two kinds of time. An **event timestamp** is
an instant — when a status changed, when a habit was ticked off. A **day** is a
calendar date — which day a completion counts for, which day a streak is "as
of", which day a glance was built for, the `created` date on a noun.

Most of the spine took the day by cutting the date off the UTC timestamp. For
an owner in US-Eastern, UTC rolls over at 7 or 8 pm, so a habit ticked off at
9 pm was logged under tomorrow, a streak read as of tomorrow showed today as a
miss, and Kairos — a local day planner — read glances stamped with a day the
owner had not reached. Engine PR #74 fixed one site with the machine's local
date, which is only half the answer: the nightly rebuild runs on a GitHub
Actions runner whose local zone is UTC.

The instance already declares its clock: `[owner] timezone` (or `EXO_TZ`)
decides which zone the fetchers render instants in.

## Decision

**A day is the owner's day, in the owner's zone. A timestamp is an instant, in
UTC.**

1. `exo.item.owner_day(iso_now=None)` is the one place a day is computed: the
   instant (now, or the one given) converted into `config.owner_tz()`, then
   its date. Every default date in the spine goes through it — `complete_habit`,
   `fill_slot`, `list_habits`' as-of, the three glances' `generatedAt`, the
   habit glance's window, the `created` date on new items, and the streak the
   `t1_item` loader folds.
2. The zone is the existing `[owner] timezone` / `EXO_TZ`, read at call time.
   Unset means this machine's zone — the behaviour that existed before — so a
   laptop-only instance needs nothing. An instance that rebuilds in the cloud
   must set it.
3. An unknown zone name raises. A typo that fell back to UTC would move every
   evening into tomorrow with no error anywhere.
4. Event timestamps are unchanged: UTC ISO, and the month shard of the event
   log is still taken from the UTC timestamp. An explicit `date` argument is
   still taken as given.

## Consequences

- A completion's `date` and its `ts` can now name different calendar dates
  (`date: 2026-12-01`, `ts: 2026-12-02T04:30:00+00:00`). That is correct: one
  is the owner's day, the other is the instant.
- Existing events logged under the UTC day are not rewritten; the log is
  append-only. A streak may show a past evening's completion on the following
  day.
- Other engine code that takes "today" from UTC or the machine (`quality`'s
  freshness clock, `publish`'s surface log, `brief`'s 30-day cutoff, the album
  and music-tag fetchers) is not about the owner's calendar day and is left
  alone.
