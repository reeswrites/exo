# ADR-0034 — `context_for` joins what associating needs; the owner does the thinking

Status: accepted · 2026-11-30

## Context

The owner's usual flow is a few keywords or a question in an ordinary chat,
after which the assistant reads their notes, their saves and sometimes the web.
On the surface that meant a chain of calls, and in practice the chain was
`notes_on` plus `whats_relevant`, the pair that dominates usage. Saves,
`against`, `neighbors` and `open_threads` were mostly skipped, whose words were
whose got mixed up, and a full chain could spend ~80KB of context.

The first design called this *synthesis*: a tool to gather context, and a
skill that would write a note, claim or question from it. The owner turned
down both halves of the second part. On invoking a skill: "i dont thin ill ever
really want to formally iunvoke the skill but rather have it happen knd of
naturally over the course of a concveration". On the synthesis itself: "im not
really wanting it to do syntehsis for me? or only as interesting pithces i dont
want it to do the htinking for me but maybe the associating rather".

## Decision

**A tool, not a skill. `context_for(idea, depth?, seed?)` returns, in one call,
what associating an idea with the record needs. The tool description makes it
the first call for idea-ish questions and asks the agent to offer associations
("this connects to X; this cuts against Y") and at most a short pitch, never a
conclusion written for the owner.**

1. **Tool vs skill.** Retrieval is a fixed, named question whose answer depends
   on the record, which is ADR-0016's test for a tool. There is no invokable
   skill: association happens in the flow of an ordinary chat, steered by the
   tool's description, the brief and the owner's own instructions. Nothing
   depends on them calling anything.
2. **Associating, not synthesizing.** The surface never decides (ADR-0013 §2),
   and the agent does not do their thinking either. The description says so in
   plain words.
3. **Sections, each with its provenance.** `notes` (their notes and posts,
   verbatim, `authored`, T1; posts labelled `published` with their url),
   `others` (saves: other people's words, `intent`, T0; only their own note on a
   save is labelled `authored`), `tensions` (`against`'s cue ranker over the
   same retrieval pool, `derived`, T2), `linked` (`neighbors` from `seed` or the
   top note; t1 links they made, a `suggested` row came through one machine edge,
   ADR-0032) and `threads` (open questions sharing words with the idea,
   `intent`). Rows come back flat, each tagged with its section, so the cap,
   the audit count and `has_more` mean what they mean everywhere else; the
   labels ride beside them in `sections`. A held zone is `available: false`,
   distinct from an empty section.
4. **Depth.** `quick` (default) is about 6KB and the record only: 3 notes,
   2 saves, 2 tensions, 3 links (one hop, links they made), 2 threads. `full` is
   for a longer dig, under the 16KB cap: 8/6/5/8/5, two hops with at most one
   suggested edge, and the answer tells the caller to search the web for outside
   views and label them as such. The tool itself never fetches the web.
5. **One budget, enforced by the server.** Each section gets a floor (its share
   of the budget) so one long note cannot push tensions or saves out; leftover
   is lent in section order; what did not fit is counted in `held_back`. Each
   row appears once: a later section refers to a row shown above by `ref`.
   No cursor (ADR-0007); for a whole note, `notes_on(full:true)`.
6. **Facets and reads** (ADR-0015, ADR-0019, ADR-0020). `class: lens`,
   `domain: *`, `kind: mixed`, like `neighbors`. `reads` is the union of the
   zones it can return rows from; all are private, so the private caps apply.
   In `toolzones`, notes and their index are required and every other zone
   enriches: without notes the tool retires, and without a section's zone only
   that section goes quiet.

## Consequences

- `whats_relevant`'s description now points to `context_for` for ideas, and the
  brief names it first.
- Empty sections do not mean nobody disagrees; the description, the empty notes
  and the top-level note all say so, because the record holds almost no
  outside views.
- A stance in `idea` biases every section at once; ADR-0042 adds `counter` and
  a note for stance-laden ideas.
- Standing memories are not a section yet. Add one if calls show the gap.
- Whether to keep an association the owner likes, and where, is their open
  question. Nothing here writes, and any keeping would be an instance procedure
  (ADR-0016, ADR-0027), not this tool (ADR-0006).
- Thread matching is word overlap with crude stemming. It misses paraphrase;
  a threads index is the fix if that shows up in use.

## Amendment — 2026-12-04: tensions name the idea, excerpts are the best span, and the same-day gap

Calls in a chat on 2026-12-03 showed three faults.

**Tensions fired on punctuation.** A note matched the idea, and a "?" or an
"actually" anywhere in it made it a tension, though the sentence was about
something else. None of those rows disagreed with anything. `context_for` now
asks `against`'s ranker for cues **only in a sentence that names the idea's
words**, matched on their first six letters so "relationship" meets
"relationships". A Supersedes link counts only when the idea's words are in
the note or the titles it links. `against` itself is unchanged: it still
counts the other cues at half weight and says so in `why`.

**Excerpts picked weak spans.** The excerpt was whichever span of the note
happened to be in the top-48 pool, and in this embedding space short, vague
lines ("let's model scenarios and test maybe") and header lines score high
against almost anything. Now every span of each note about to be shown is
scored against the idea (from the vectors already in the isolate, with the
query embedded once). Spans that are not quotable are skipped: any `>`-quoted
or header line ("Chat date: …", "Belief · Open question · …"), a bare
heading, a "[pasted: …]" placeholder, an image, a bare link, or under two
content words. Among the quotable spans within 0.08 of the best one, the span
sharing most words with the idea wins, then the closest. A note with no
quotable span falls back to the passage sharing most words with the idea, and
that passage now skips front matter, header and quoted lines too. A Mixed
note's body is still never excerpted; only its verified spans are.

**Copies in `linked`.** A chat's digest page carries the same title as the
page of the owner's words from that chat, linked by a Digest relation, so the
top note came back again under another id. A linked row whose title matches a
note shown above is now left out as a copy, and `scope` counts it.

**Same-day chats are not here.** The record is published nightly, so
anything from today is missing, and a caller that trusts the answer as
complete misses the freshest thinking without knowing it. The owner chose to
say so rather than add a field: the description, the brief and the answer's
`note` tell the caller to search past chats (or the Notion Attention threads)
for today. No output field was added.
