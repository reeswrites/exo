# ADR-0036 — A page can hold several voices; the block span is the unit of authorship

Date: 2026-12-01 · Status: accepted · amended 2026-12-01 ("Listed, not grounding")

## Context

`notes_on` and every derivation answer "what has the owner thought", so prose a
model drafted must not come back in the owner's voice. Until now authorship was
one verdict per page, decided by `fetch-notion-writing`: an `Authorship`
property, a decision in `notion-authorship.json`, a marker line at the top of
the body ("Drafted with Claude"), a subtree declared co-written
(`mixed_paths`), or a heuristic that only ever says `unreviewed`. The loader
then made `ai` pages `author = machine, grounds = false` and let every other
verdict — `mixed` included — ground in full.

That is the wrong granularity for the pages that matter most. A page of the
owner's notes around one pasted model reply is either all his (the reply leaks
into his voice) or all not (his notes vanish). A `mixed` page — a skill drafts,
he edits — grounded in full, so a model's sentences were cut into atoms and
served as his.

The block structure that could say who wrote what was already fetched — the API
returns the block tree — and then thrown away: `blocks.render` flattens it into
one markdown body, a quote keeps `> ` on its first line only, and block ids are
gone.

The owner's site already has a grammar for voices inside one page: a quote
whose first line is `[!layer] meta`.

## Decision

**The span — one block of a page, with everything nested under it — is the
unit of authorship.** A page may hold several voices, and each block says which
one it is in.

1. **The grammar is the site's, exactly.** A labeled block is a Notion quote
   block whose first line is `[!<owner>]` (his words, stated outright),
   `[!<owner>-edited]`, `[!claude] model · date · link` (`[!ai]` is an alias),
   or `[!quote] <source>`. `<owner>` is the instance's `owner.voice`, the label
   atoms already carry, so the engine names no one (ADR-0014). A label covers
   its quote block and its children, never the blocks after it. A marker that
   is none of these is `unknown`, and the marker is kept on the row.

2. **The page verdict is the default for unlabeled blocks.** human (and
   `unreviewed`, and no verdict) → the owner, as before; ai → claude; **mixed →
   `unknown`**: stored, never grounds, never quoted as his. This holds for a
   mixed page with no labels at all. That is a deliberate change: mixed pages
   stop grounding, except for verified owner spans, until someone labels them.
   Page-level markers keep setting the verdict exactly as they did.

3. **Only owner spans ground.** `<owner>-edited`, claude, quote and unknown
   spans never do. On a mixed, ai or unreviewed page an owner label grounds
   only if every paragraph is long enough to mean something (at least 30
   characters and 5 words: "That makes sense." matches any large corpus by
   chance) and is found **verbatim** (whitespace and quote marks normalised,
   nothing else) in his own chat turns (`t0_chat`, channel `his`), his vault notes, or a
   human page. A label is text anyone can type, a model included; this check is
   the hard guard behind "a machine's text never becomes his". A label that
   fails it is held as `unknown`, with the claimed label and the reason on the
   row.

4. **Storage.** The fetch keeps each page's block outline (`blocks`: id, type,
   plain text, children) in `raw/notion-writing/pages.json` beside the body,
   which is unchanged byte for byte. A new T1 zone, `t1_span`, holds one row per
   block of every *spanned* page (a page with any label, and every mixed page):
   `note_id`, `page_id`, `block_id`, `ordinal`, `voice`, `text`, the label
   metadata (`label`, `meta`, `model`, `date`, `link`, `quote_source`),
   `verified`, `flag`, and `grounds` in the envelope. The span's envelope
   `author` follows its voice (claude and unknown → machine, quote →
   external).

5. **A spanned page grounds only through its spans.** Its `t1_notes` row is
   still written with the same payload and the same id, but `grounds = false`,
   so the wall hides it. The atomizer cuts atoms from grounding spans instead,
   and the page's note vector is embedded from them alone. `min_body_chars`
   counts the owner's grounding characters only, so a long reply cannot make a
   page count as his writing.

6. **Unlabeled human and ai pages do not change.** No spans, byte-identical
   note rows and ids, byte-identical atoms and atom ids. A page cached before
   `blocks` existed loads as it always did; a mixed one is a single `unknown`
   span. The fetch re-reads an unchanged old-shape page only when its body shows
   a label line or (since 2026-12-02, below) its verdict is mixed; every other
   page gains its outline the next time it is edited.

7. **`t1_span` is held by default.** The shipped manifests declare it `hold`.
   An instance whose manifest does not mention it fails its publish (fail
   closed, ADR-0005's serve projection), which is the intended way to make the
   owner decide.

The owner also decided that Claude's turns are searchable **only when asked
for**, always labeled, never grounding. This ADR only stores the voice that
makes that possible; the tools that filter by it are later work, as are the
transcripts database and its nightly writer.

## Consequences

- The verification reads `zones/t0/chat.parquet` directly. `t0_chat` is
  grounds=false, so `read_source` cannot see it, by design; this is a loader
  asking "did he say this", not a derivation reading chat as source. T1 runs
  after `exo chatindex` wrote the zone. Where the zone is absent, nothing
  verifies against chat, and the label stays `unknown`: fail safe.
- Mixed pages leave the grounding corpus, but stay listed: every mixed page
  keeps its `t1_notes` row, with `grounds = false`. *(As first shipped, a
  mixed page new to the record left `t1_notes` too — see "Listed, not
  grounding" below.)*
- A block moved out of its labeled quote in Notion loses its label and, on a
  mixed page, turns `unknown`. That fails safe, and quietly; counting unknown
  spans per page is a cheap follow-up check.
- `unreviewed` pages keep grounding in full when unlabeled. Whether they
  should is open, and deliberately not changed here.
- `notes_on full:true` reads `t1_notes` without an author or grounds filter.
  Since "Listed, not grounding" it labels a non-grounding note `voice: mixed`
  and says never to quote it as his; filtering by voice is still later work.
- The cache roughly doubles: every block's plain text sits beside the body.

## Listed, not grounding — 2026-12-01

The first live run after this shipped took the served `t1_notes` from 3,234 to
2,741 and `t2_atom` from 20,160 to 18,103. Every one of the 493 was a page whose
verdict is mixed: 386 Kairos Chat digests marked Mixed in Notion, 120 Research
Log pages (`mixed_paths`), 3 others. None carries a label, so none has a
character of his verified, so each counted zero toward `min_body_chars` and
left `t1_notes` outright. No unlabeled human, ai or unreviewed page moved.

That was harsher than meant. The owner's call (2026-12-01): **a mixed page stays
listed but never grounds.**

- **Listed.** Whether a page is a note at all is decided on its whole body
  against `min_body_chars`, as for any page. Whether its spans ground is still
  decided on his verified characters alone.
- **Findable.** Search is by vector only, and a mixed page with nothing of his
  verified has no grounding span to embed. So `embed_notes` embeds such a note
  (`grounds = false`, `author = human`) from its whole body. It reads that row
  through `read`, not `read_source`: the one place a non-grounding row feeds a
  t2 producer, and only to be FOUND. The vector grounds nothing, and atoms are
  still cut from verified spans alone. An ai page stays unembedded, as before.
- **Never quoted as his.** The vector sidecar marks a hit `note_grounds: false`
  on such a note and on its atoms. The worker labels it `voice: mixed` in
  `notes_on` (list and `full`) and `whats_relevant`, and keeps its body out of
  `context_for`'s `notes` and `against`'s excerpts, both of which are quoted as
  his. An atom of it is a verified span and still is.

The same mark covers a human page carrying `[!claude]` blocks: its row did not
ground either, and its body holds Claude's words.

## Mixed pages backfill their outline — 2026-12-02

On the live cache only 37 of 5,002 pages carried `blocks`, and 496 of the 509
mixed pages had none: they were fetched before outlines were kept, and the
fetch reused any unchanged page whose body showed no label line (decision 6).
Each stayed one `unknown` span, so a `[!rees]` label the owner then added in
Notion could never count until he also edited that page some other way.

The fetch now also re-reads an unchanged page with no `blocks` when its verdict
is `mixed` (`_needs_blocks`), the verdict computed from this run's properties,
decisions and `mixed_paths` over the cached body, so no request is spent
deciding. Re-reading writes `blocks`, so the next run reuses it: a one-time
backfill that converges in one run. The first run costs one block-tree read per
such page, about 500 pages at ~2.7 requests each on the Research Log's shape,
roughly 1,300 requests or 7–8 minutes at Notion's ~3 req/s. Later runs cost
nothing extra. Unlabeled human, ai and unreviewed pages are not re-read and
read exactly as before; on a mixed page an unlabeled block stays `unknown`.

## Alternatives

- **Split mixed pages into separate pages per voice.** That is what "My chat
  words" and Chat digests did by hand. It doubles the writing work and loses
  the conversation's order. Rejected.
- **Parse labels from the rendered markdown body.** `render` drops a quote's
  `> ` after its first line and indents children, so the body cannot say where
  a label ends. Rejected in favour of keeping the tree.
- **Treat unlabeled blocks on mixed pages as his until marked otherwise.** The
  failure mode is a model's text served as his, silently. The owner decided the
  safe default.
- **Trust an owner label as written.** Labels are text a model can type.
  Rejected; the verbatim check stays.
- **Extend `t2_atom` instead of a T1 zone.** Atoms are derived and never
  ground; the voice of a block is a fact about the record, owned by T1
  (ADR-0001), and atoms are still cut from it.
