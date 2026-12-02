# ADR-0038 — The embedder reads the words, not the markup

Date: 2026-12-02 · Status: accepted

## Context

The owner wants to find **unnoticed threads**: two notes, written months apart,
that say nearly the same thing. That is a note-to-note similarity question, and
a measurement on the live record found three things wrong with what the model
was given to answer it.

1. **The vector encoded URLs, not prose.** Many Notion bodies open with
   `![image](https://prod-files-secure.s3…amazonaws.com/…?X-Amz-…)`: a signed
   link several hundred characters long. With a 2,000-character cap, a note
   that opens with two or three images was embedded mostly as URL. Links and
   bare URLs did the same in smaller doses, and heading marks, emphasis and
   table pipes added noise throughout.
2. **The cache missed on every fetch.** Notion re-signs those S3 URLs every
   time a page is fetched. The embedding cache is keyed on the text, so every
   such note — and every atom holding an image line, which counts as an atom
   because a URL is full of words — was a new string, and was embedded again,
   every night, in GitHub Actions minutes.
3. **Long notes were compared by their opening.** About a quarter of notes
   exceed the cap, so their one vector covers only the start. Atoms (paragraph
   spans) cover the rest, but an atom cut out of its note no longer says what
   it is about, and note-to-note similarity (`t2_link`, ADR-0032) never used
   them.

## Decision

**1. Normalize before embedding; store verbatim.** `exo.embed.normalize` is the
one function that shapes text for the model, and every corpus embed goes
through it (`embed_input` = normalize, then cap): atoms, notes, posts and
saves, and the chunks `t2_link` scores. Images become their alt text, or
`[image]` when the alt says nothing (empty, "image", a filename); links become
`text (domain)`; bare URLs become their domain; heading marks, emphasis, code
backticks, table pipes and separator rows, fences, quote markers, task boxes,
backslash escapes and a short list of Notion export tags (`<aside>`,
`<details>`, `{color=…}`, …) go. Paragraph and list breaks stay; whitespace
collapses. HTML in prose (`<canvas>`) is left alone — it is a word there.

The cap applies **after** normalizing, so the budget is spent on words.

Normalizing changes only the string the model reads. Stored bodies, atom text
and every published row stay exactly as the owner wrote them: the record holds
his words, and a derivation may read them through a lens, never rewrite them.

Two bodies that differ only in an S3 signature now produce the same embedding
input, so the cache holds across fetches.

**2. Contextual atoms.** An atom is embedded as `<note title>\n\n<atom text>`
(normalized, capped; `embed.atom_input`). The stored atom is unchanged.

**3. Note-to-note similarity scores best-matching chunks.** `t2_link` is the
one place the engine compares notes to each other (`exo/loaders/links.py`,
`suggest`; the `neighbors` tool walks it). It now gives each note a set of
chunks — its whole-note input plus each of its contextual atoms — and scores
two notes by the **max** cosine between any chunk of one and any chunk of the
other (`similar_chunks`). A memory is one chunk. The k-nearest and floor rules
are unchanged.

Max, not the mean of the top few: the thread being looked for is often one
paragraph in each of two notes otherwise about different things, and a mean
dilutes that back toward the whole-note average this replaces. The floor and
the per-node k hold the noise a max lets in. Two guards keep the max honest: a
chunk whose normalized words fail the atomizer's `_meaningful` test (an image
line reads as `Title\n\n[image]`) is not a chunk, and a note left with nothing
but placeholders is not a node — otherwise every pair of image-only notes, or
of alike-titled notes with an image, would score 1.0.

The chunk inputs are the ones the atom and note passes already embed, so the
content-addressed cache serves them; `suggest` still reads T1 only.

Query → note and query → atom search are unchanged: they still rank the one
note vector, and the atom vectors (now contextual).

**4. BGE's query instruction is for short query → passage search only.**
`Represent this sentence for searching relevant passages: ` goes on a short
query and never on corpus text, and never on either side of a passage ↔ passage
comparison (note ↔ note, atom ↔ atom). Audited: the engine never applies it —
`embed_query` embeds the raw query, `ask.nearest` compares stored atom vectors,
`t2_link` compares stored-style inputs — and the read surface applies it only to
the `saves` query, where it was measured (worker `SAVES_QUERY_PREFIX`). Adding
it to note and atom search is a separate, measured change: their floors were
set without it, and it lowers every score. The string is recorded as
`embed.QUERY_INSTRUCTION` so the rule has one name.

**5. The model is unchanged.** `BAAI/bge-small-en-v1.5` stays until there is an
eval built from the owner's own thread judgments — pairs he says are, or are
not, the same thought. Without that, a model swap is a guess scored by another
guess. The same goes for re-tuning `[links] similar_floor`.

## Consequences

- **One full re-embed, once.** Nearly every embedding input changes (2,498 of
  2,550 local note bodies normalize differently; every atom gains its title).
  The first nightly after this lands embeds roughly the whole corpus — on the
  2026-12-02 run, ~20.9k atoms, ~3.3k notes, ~330 posts, ~2.5k saves, plus a
  few chunks only `t2_link` uses (atoms the atomizer deduped across notes).
  The workflow's measured cold rate (7m02s for ~9.6k texts, 2026-08-18) puts
  that at **~20 minutes of extra embedding**, once, on a job that runs ~15–22
  minutes warm under a 45-minute timeout. The embed cache checkpoints every
  2,000 texts, so a run killed partway keeps its progress for the next. After
  that, nights should be cheaper than before: signed URLs no longer miss.
- The embed cache never evicts, so the old keys stay beside the new ones and
  the cache file roughly doubles until it is pruned or rebuilt.
- **`t2_link` will shift.** Scores read higher under a max over chunks than
  under one whole-note cosine, so more pairs clear the 0.80 floor (each node
  still keeps at most k); every edge's `via` carries its new score, so edge
  ids change; image-only notes drop out as nodes. The instance's nightly
  shrink guard (`scripts/guard-publication.sh`, `SHRINK_THRESHOLD`, default
  20%) compares per-zone counts to yesterday; if `t2_link` (or a vector zone)
  moves enough to trip it, run the nightly once by hand with a higher
  `shrink_threshold` after reading the per-zone diff. Floors still hold.
- Query → atom search ranks contextual atom vectors, so an exact atom's text
  scores a little lower against its own vector than before (the title is in
  the vector). The read surface's embedding-space check (worker
  `test/verify-embedding-space.mjs`) is on rank, not score, and should still
  pass; re-run it after the first publish.
- Chat turn-chunks (`t0_chat`, ADR-0029) are not normalized: they are a
  separate loader with their own vectors, and changing them is its own re-embed.
