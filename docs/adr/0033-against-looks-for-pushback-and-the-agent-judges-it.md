# ADR-0033 — `against` looks for pushback in the record, and the agent judges it

Status: accepted · 2026-11-30

## Context

`whats_relevant` returns what *resembles* a topic, and resemblance is mostly
agreement. An assistant asked about a claim the owner holds gets the owner's
own supporting notes back, then tends to agree with them. Personal context
removes the pull toward the model's average, but it can replace that pull with
a mirror: a record that only ever confirms the owner.

The record already holds some of the evidence against that. Notes revise
earlier notes ("I used to think", "no longer"), questions stay open, and later
notes or published posts restate a position differently. Nothing on the
surface was set up to find those.

## Decision

**A new tool, `against(claim, counter?, limit?)`, returns rows from the owner's
own record that might cut against a claim. Each row carries a verbatim
`excerpt`, its title, date and link, and `why`: the cue that surfaced it. The
calling agent decides whether a row actually disagrees (ADR-0013 §2). The
surface never says that it does.**

Phase 1 stores nothing new. It retrieves what `whats_relevant` retrieves for the
claim, plus what it retrieves for `counter` when the caller phrases the opposite
claim. It then re-ranks those rows on deterministic text cues: revision
("I was wrong", "no longer", "used to think"), correction ("actually"), open
questions, contrast ("but", "however"), a row written well after an earlier
match, and a note written after a published post on the same topic. A row with
no text cue is dropped. Timing alone does not qualify a row, because padding
the answer with agreeing rows is the failure this tool exists to avoid. The
answer is read-only, capped like every tool (ADR-0006, ADR-0007), and declares
its facets and `reads` (ADR-0015). Its `reads` are the zones `whats_relevant`
reads, so its grade and availability match that tool's (ADR-0019, ADR-0020).

Four choices, made by the owner:

1. **The tool is `derived` (T2).** The excerpts are the owner's verbatim words,
   but which rows surface, their order and their `why` are machine-computed. So
   the tool is classed by the selection (`class: "derived"`). Each row labels its
   excerpt `excerpt_class: "authored"`, so a caller quotes the words as the
   owner's and does not treat the ranking as the owner's view.
2. **It is called `against`.** It reads naturally in a call:
   `against("defaults beat nothing for starting")`.
3. **An empty answer is not agreement, and the description says so.** The
   record holds almost no outside views (only `criticism`, the music press).
   The tool description and every answer tell the caller to search the web
   for outside dissent.
4. **It is a separate tool, not a flag on `whats_relevant`.** A flag would keep
   the surface smaller but hide the request. As a named tool, an assistant
   or a procedure can be told to "check `against` before endorsing a claim".

## Consequences

- The cues match wording, not stance. Many rows will be a "but" that agrees on
  the whole, and the tool's value depends on the agent reading the excerpts
  instead of counting them. The description says this plainly.
- The cue weights are ordinal guesses (revision > correction > open question >
  contrast), not calibrated values. A cue in a sentence that shares a word with
  the claim counts in full, and one elsewhere in a long note counts for half.
  Tune the weights against real calls in the audit log, not in advance.
- The draft-versus-published cue uses published posts against private notes,
  because `t1_draft` is held on some instances. Reading drafts would make the
  tool unavailable wherever drafts are held.
- **Phase 2 is deferred.** It would be a regenerable T2 index of note pairs
  that likely conflict, built by a stance classifier over near neighbours and
  read by `against` and by thread-tending as tensions to work through, not
  as errors. It gets built only if phase 1 earns it in use.
- Out of scope, permanently: any write path, resolving tensions automatically,
  judging who is right, and pulling outside sources into the record.

## Amendment — 2026-12-04: one row per cue sentence

The first real calls showed one sentence filling most of a small answer. A
revision the owner wrote once and then carried into a lineage note, a digest
and an essay draft came back as four rows out of five, each a different note
with the same words. "One row per source" did not catch it, because each copy
is a different source.

**`against` now returns one row per cue sentence.** Two rows whose cue
sentence is the same, compared on letters and digits only, collapse to the
best-ranked one. That row carries `also_in`: up to three of the other notes
holding the sentence, each with its title, date and link, so the copies stay
findable and nothing is hidden. Sentences shorter than 30 characters are never
merged, because two notes asking "But why?" are two questions. `context_for`'s
tensions use the same ranker and get the same behaviour.

This is ranking, not judgement: it changes which rows fill the slots, never
what a row says or whether it disagrees.
