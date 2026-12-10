# ADR-0042 — `context_for` searches a topic, not the caller's guess, and takes a counter

Status: accepted · 2026-12-10

## Context

Dan Shapiro's "Search Smuggling" (December 2026,
https://www.danshapiro.com/blog/2026/12/search-smuggling/) showed agents writing
their guessed answer into the search query: asked about therapist fees, the
agent searches "Seattle therapists charging $300", the results confirm the
guess, and every citation still checks out. The bias does not show in the
sources. It is in the query that picked them.

`context_for` (ADR-0034) has the same opening. Its `idea` is what retrieval
searches around, and the tensions section re-ranks that same pool, so a guess
in `idea` shapes the notes, the saves and the pushback together. Calls showed
it: an agent passed stance-laden ideas such as "strong convictions resist being
misled" where a topic ("conviction and being misled") was wanted. The answer
then held the owner's notes nearest to the agent's framing, and the tensions
section could only find pushback within that framing.

`against` (ADR-0033) already takes an optional `counter`: the caller's own
phrasing of the opposite claim, retrieved around as well. `context_for` had
nothing like it.

The server has no model to write a counter or a neutral topic itself, and
adding one is out of scope: the surface stores nothing and decides nothing
(ADR-0013 §2), and a model call per query would be new cost and new text in the
answer that nobody wrote.

## Decision

**`context_for` takes an optional `counter` and retrieves tensions around it
as well. When `counter` is absent and `idea` looks like a stance, the answer's
`note` says so and asks for a neutral topic and a counter. The description
tells every caller the same thing before the first call.**

1. **`counter`, for tensions only.** The counter is searched with its own pool
   (24 rows, beside the idea's 48, inside one D1 bind list as in `against`). A
   row is `via: "counter"` when it sits closer to the counter than to the idea.
   Those rows join the tension candidates: a cue counts in a sentence naming the
   idea's or the counter's words, and a row near the counter with no cue at all
   is still offered after the cued rows, with `why` saying it was retrieved for
   the counter-phrasing. The best counter row always keeps a slot, so a counter
   the caller passed is never crowded out of a two-row `quick` section.
   `notes` is unchanged. It stays what sits near the idea, so the owner's
   writing on the opposite view is never presented as their writing on the idea.
2. **A stance check, not a rewrite.** A cheap, deterministic check flags an
   `idea` carrying a number (a price, a percentage, a count; a bare year is a
   topic), an assertive word ("should", "proves", "resists", "always",
   "better than") or, outside a question, a copula ("is", "are", "does"). The
   answer's `note` names the cues that fired and asks for a neutral topic and a
   `counter`. It does not refuse: the rows still come back, because a quote the
   owner gave is a legitimate stance and the check cannot tell it from a guess.
   Passing `counter` turns the note off; balanced retrieval is the fix.
3. **The description says it first.** "Pass a neutral topic, not your stance"
   and "pass `counter` for the opposite view", with the two examples, so a
   caller is told before the call rather than corrected after it. The brief
   says it in one line too.

## Consequences

- The check errs both ways. A stance worded as a bare topic slips past, and a
  number in a pasted quote is flagged. The note says what to do in either case,
  and nothing is withheld on its strength.
- No output field was added beyond echoing `counter` and the per-row
  `via: "counter"`, which `against` already uses.
- `against` is unchanged. Its claim is a stance by design.
- If calls show agents still smuggling with no number or assertive word, the
  next step is to look at the counter's absence itself: a full-depth call with
  no `counter` could ask for one. Not done now.
