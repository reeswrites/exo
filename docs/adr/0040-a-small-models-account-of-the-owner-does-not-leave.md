# ADR-0040 — A small model's account of the owner does not leave

Date: 2026-12-02 · Status: accepted

## Context

`exo summarize-threads` wrote a distillation of every long conversation — any
thread over 1,000 characters of the owner's turns — into
`cache/thread_summary.parquet`, using an 8B instruct model
(`@cf/meta/llama-3.1-8b-instruct`). The reference instance holds 96 of them,
written in August. `publish` LEFT JOINed that cache onto `t0_chat_topic`, so
each served topic row carried `summary` and `summary_by`, and the `thread` tool
returned the summary beside the owner's closing words, labelled
"machine-written … not the owner's words". The brief told every caller the
distillations existed.

The label was honest; the text was still the wrong kind of thing. The surface
promises that what it hands an assistant is "verbatim or counted, never written
about" the owner. A summary of the owner's side of a chat is exactly prose
written about him, in a model's voice, in the third person — "They decided to
…", "They concluded that …". Attribution does not undo that: an assistant
reading "they decided to rent" will carry it forward as a fact about the owner,
in words the owner never used and a small model chose. The vault's authorship
rule forbids that inbound; serving it outbound was permitted only on the
argument that it was labelled and never grounded (the module's own docstring).
In use it was also simply poor — long lists restated as sentences, conclusions
the conversation did not reach — so it did not earn the exception.

Better-written chat digests now live upstream, in the owner's own notes, where
the owner can read, correct or discard them and where the record indexes them
like any other page (ADR-0029, ADR-0036 for their voice).

A second cache, `cache/thread_candidates.parquet` (proposed links between open
questions and the material that might bear on them), was written by a tool
outside the engine and has been held since it appeared. Nothing in the engine
or the worker reads it. The work it fed is now done by a scheduled
thread-tending skill that reads the surface directly.

## Decision

**Small-model summaries of the owner's chats are retired from the served
surface. Nothing a model wrote about the owner rides along with a chat topic.**

1. `publish` no longer reads `cache/thread_summary.parquet`. `t0_chat_topic` is
   published exactly as before — same window, same held titles, same rows —
   with `summary` and `summary_by` emitted as typed NULLs. The cache is not
   consulted even when present, so restoring it from the mirror cannot put the
   prose back.
2. The columns stay, null, for one reason: the table's shape does not move.
   A worker deployed before this change still selects `summary`; with the
   column present and null it returns no summary and keeps working, whichever
   of the D1 load and the worker deploy lands first. Dropping a column instead
   would turn the old worker's `thread` into "no such column" for however long
   the deploy trailed the nightly. The columns can be removed later, once no
   deployed worker names them — a worker-first change.
3. The `thread` tool neither selects nor searches `summary`. It matches a topic
   by title or by the owner's own closing words (`landed`), and returns
   `landed` verbatim with nothing written about him beside it. The brief no
   longer advertises a distillation.
4. `exo summarize-threads` is a no-op that says it is retired. It stays a
   command so an instance pipeline that still calls it does not fail; the
   module stays as the record of what was tried. Cache files on disk and in the
   mirror are left alone — they are disposable (ADR-0002) and no longer read.
5. `cache_thread_candidates` is retired in the same sense: held, unread,
   superseded. Its manifest line stays, because the catalog views every cache
   file and the manifest must classify every view; it was never served.

## Consequences

- **D1.** The DDL of `t0_chat_topic` is unchanged, so its shape hash is
  unchanged and no reload is forced by shape. Rows that carried a summary
  change content, so their digests change: the row-level diff (ADR-0026)
  deletes and re-inserts those rows, or — when they are half the table or
  more, so the diff would write as much as a reload — reloads it in full. Either way the cost is bounded
  by the size of one 90-day window of topics. Row counts do not change, so the
  publication shrink guard has nothing to see.
- **The first nightly after the pin moves** publishes every topic with a null
  summary and stops the model calls. An instance step that still runs
  `summarize-threads` and copies its cache to the mirror becomes a no-op and
  can be removed at leisure.
- A thread whose title does not name its subject can no longer be found by a
  word only the summary carried. The owner's closing words still are searched,
  and `recent_topics` covers the threads of thinking across chats.
- `recent_topics` is untouched. Its summaries are written by a stronger model
  into a database the owner reviews, and it already says they are
  machine-written and never his words. Whether those should leave is a
  separate question this ADR does not answer.

## Alternatives

- **Keep them, better labelled.** They were labelled. The objection is to the
  object, not the label: prose about the owner in a model's voice.
- **Regenerate with a stronger model.** That is what the upstream digests are,
  and they live where the owner can correct them. A second, unreviewed copy on
  the served surface would be two accounts of one conversation.
- **Drop the columns now.** Cleaner schema, and a window in which the live
  worker's `thread` fails on every call. Not worth one column for one release.
