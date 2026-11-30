# ADR-0032 — A link the owner made is not a link a machine suggests

Status: accepted · 2026-11-30

## Context

The record has nodes and no edges. A note knows its folder and its title; a
standing memory (ADR-0030) knows its subject. Nothing says that this note was
written in reply to that one, that a memory replaced an older one, or that two
pages the owner related in Notion are related. Those links exist — the owner
makes them on purpose, as Notion relations, `[[wiki]]` links, pasted page links,
a memory's Supersedes — and the record dropped every one at ingest.

There is a second kind of link, and it is the dangerous one: the machine can
find notes that *read* alike. That is useful (it is half of what `whats_relevant`
is for), and it is a conclusion, not a fact about the owner. A graph that mixes
the two lets a chain of "similar to" hops pass for a line of thought the owner
drew, which is the "quote a derived row as authored" failure ADR-0015 named,
told as a path instead of as a sentence.

## Decision

**1. Two edge zones, split by who made the edge — the same seam as the tiers.**

- **`t1_link` — links the owner made.** Notion relation properties between
  pages, `[[title]]` links and pasted Notion page links in a note's body, a
  memory's Supersedes relation, and suggestions the owner accepted
  (`links-accepted.json` at the instance root, `{a, b, why}`). Authored,
  grounds, `source = "links"`.
- **`t2_link` — links a machine suggests.** For each note and confirmed memory,
  its *k* nearest neighbours at or above a cosine floor (defaults 5 and 0.80,
  `[links] similar_k` / `similar_floor`). Regenerable, never grounds,
  `source = "links.similar"`.

`t2_link` is computed **behind the wall**: from T1 text, through the `source`
profile, by embedding the same text the note vectors embed. The embedding cache
is content-addressed, so this reuses every vector already computed and costs no
new embedding for a note — but it never *reads* `t2_note_vec`, because
derivation reading a T2 table is exactly what the wall forbids. Only grounds
rows are nodes there: a suggestion off a Pending memory would be a machine
proposal about a machine proposal.

**2. A node is a note or a standing memory, and its id is the one a caller
already holds** — the Notion page id (`notion_id`) where the node has one, else
`ref:` and the 16-hex hash publication gives its origin_ref. `notes_on`,
`whats_relevant` and `memories` already return `notion_id`, so their answers
are starting points without a lookup. An edge only exists between two nodes: a
relation to a page that is neither (a reading-log row, an excluded subtree) is
dropped at load and counted. A `[[title]]` resolves only to a unique note;
an ambiguous one is dropped, never guessed.

Each edge carries the kind and a short label of both ends, so walking the graph
does not need a scan of the node tables per hop. The labels are not identity:
an edge's id is its ends, its type and its reason.

**3. An edge publishes only when both of its ends do.** Whatever the manifest
says about `t1_link` and `t2_link`, publication keeps an edge only if both
endpoints are rows the projection serves — notes that pass both axes and the
content guard, Confirmed memories that pass `hold_subjects`. An edge into held
material is a pointer at it, and its label is a title. Publishing either link
zone therefore runs the note machinery even in a scoped run.

**4. A read-only `neighbors(id | title, hops, edge_types)` tool walks it**
(`class: lens`, `domain: *`, `kind: mixed` — it owns no answer of its own; it
says how the rows the other tools own connect). Up to three hops, both
directions. **t1 edges are followed freely; a path may cross at most one t2
edge.** Every node comes back with its whole path, and every hop says why it
exists — edge type, the Notion property or `[[title]]` or score it came from,
its tier, and a plain sentence: *a link the owner made*, or *suggested: similar
text, not a link the owner made*. Owner-only paths sort before suggested ones,
and a node reachable both ways is reported by the owner's path.

**5. Accepting a suggestion is authorship, and it happens upstream.** The owner
links the two pages in Notion (a relation, which then arrives as a t1 edge on
the next fetch) or adds the pair to `links-accepted.json`. Nothing on the
surface writes an edge (ADR-0006).

## Consequences

- `fetch-notion-writing` now records every page's relation properties
  (`relations`) — metadata, recomputed each run without a body read.
- Two new zones every instance must declare before its next publish; the
  template and the fixture declare both as `serve`.
- `t2_link` is regenerated on every derive and is deterministic (ties break on
  node id), so `exo verify` covers it.
- D1 indexes both link tables on `src` and `dst`; `neighbors` reads at most two
  bounded `IN` lookups per hop and never touches the note tables.
- A path of owner links can still be long and loose. The surface does not
  judge whether a connection is meaningful — that is the agent's (ADR-0013).

## What this does NOT build

- **`path(a, b)`.** The same walk with a target; worth adding when a question
  needs it, with the same one-suggestion rule.
- **Shared-concept edges** (two notes naming the same extracted concept). It
  would be a second `t2_link` edge type over atoms, under the same rules; it
  waits until there is a concept extraction worth trusting.
- **Edges to posts, saves or repos.** Nodes are notes and memories for now;
  the id scheme admits others when there is an owner-made link to carry.
