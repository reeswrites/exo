# 0035 — The engine checks the data it publishes

Date: 2026-12-01 · Status: accepted

## Context

The failures that cost the most were quiet ones. The chat-consolidation skill
stopped filling `Started` on Chat digests on 2026-11-26. Every new digest fell
back to the page's creation time, so it was dated the day it was written, not
the day of the chat. Nothing noticed for days, and 34 digests are now
permanently undatable. The run succeeded, the rows existed, and one field was
wrong. Freshness stamps and run status cannot see that.

## Decision

An instance declares what its data should look like as `[[quality]]` rules in
exo.toml. Each publish evaluates them over the projection it just wrote. A rule
is either:

- a share rule: of the rows in scope, at least `min_share` satisfy `ok`; or
- a freshness rule: the newest row is no older than `max_age_days`.

Results go to `_quality.json`. Failures are named in the brief's guarded tail
under "Data problems", next to Freshness. They also become GitHub Actions
warnings.

The checks run in the engine, not in an agent:

- They are deterministic.
- They spend no upstream API quota; the Notion allowance is already the
  binding constraint.
- They do not share a blind spot with the agents that write the data.

Agents read the flags and fix the cause.

A failed check never blocks the publish. One broken field is no reason to
withhold every other source's fresh rows. It is a reason to tell every caller
which answers to trust less.

A rule that cannot be evaluated (missing table, bad SQL) counts as a failure,
not a skip. A check that silently stops checking is the very failure this ADR
exists to catch.

To make the digest failure checkable, Notion rows now carry `dated_by`: the
property their date came from, or "" for the creation-time fallback. Like
`link` and `notion_id`, it is excluded from row identity.
