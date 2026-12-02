"""The link layer (ADR-0032): `t1_link`, the links the owner made, and the
similarity edges `t2_link` suggests.

One graph, two kinds of node — a note and a standing memory — and two tiers of
edge, which are never confused:

  t1_link   a link the OWNER made. Notion relations between pages, `[[wiki]]`
            links and pasted Notion page links in a note's body, a memory's
            Supersedes relation, and suggestions the owner accepted
            (`links-accepted.json` at the instance root). Authored, grounds.
  t2_link   a link a MACHINE suggests: two nodes whose text sits close in the
            embedding space. Regenerable, behind the wall, never grounds, and
            computed from T1 text only (`suggest`), never from a T2 table.

A node's id is the id a caller already holds for it: the Notion page id
(`notion_id`, dashless) where the node has one, else `ref:` + the 16-hex hash
publish gives its origin_ref — the same value the served `t1_notes.origin_ref`
carries. So an id that came back from `notes_on`, `whats_relevant` or
`memories` is an id `neighbors` takes.

An edge only exists between two nodes. A relation that points at a page which
is not a note or a memory in this record (a reading-log row, a page under an
excluded subtree) is dropped here, and publication drops every edge with an
endpoint that is not served — an edge into held material is a pointer at it.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path

from .. import config
from ..provenance import Row, stable_id

SOURCE = "links"
SUGGEST_SOURCE = "links.similar"

# Similarity edges: the k nearest per node, and only at or above the floor.
# Scored on best-matching chunks since ADR-0038, which reads higher than the
# old whole-note cosine for the same pair; the floor is unchanged until it is
# re-tuned against the owner's own judgments.
# bge-small cosines between unrelated notes sit around 0.6-0.7; 0.80 is where
# "about the same thing" starts. Both are instance-tunable under [links].
SIMILAR_K = 5
SIMILAR_FLOOR = 0.80

_WIKILINK = re.compile(r"\[\[([^\]|#\n]+)(?:#[^\]|\n]*)?(?:\|[^\]\n]*)?\]\]")
_NOTION_LINK = re.compile(r"notion\.(?:so|site)/[^\s)\]>\"']*?([0-9a-f]{32})(?![0-9a-f])", re.I)
_WS = re.compile(r"\s+")
_PLACEHOLDER = re.compile(r"\[(?:image|embed)\]")


def _hash_ref(ref: str) -> str:
    """Same surrogate as publish._hash_ref — the served origin_ref."""
    return hashlib.sha256(ref.encode("utf-8")).hexdigest()[:16]


def note_node(origin_ref: str, notion_id: str | None) -> str:
    nid = (notion_id or "").replace("-", "").lower()
    return nid if nid else f"ref:{_hash_ref(origin_ref)}"


def _label(text: str) -> str:
    text = _WS.sub(" ", text or "").strip()
    return text if len(text) <= 160 else text[:159].rstrip() + "…"


def _norm(title: str) -> str:
    s = unicodedata.normalize("NFKC", title or "").casefold()
    return _WS.sub(" ", s).strip()


def edge(src: str, dst: str, edge_type: str, via: str, *, tier: str = "t1",
         score: float | None = None, created: str | None = None,
         info: dict[str, tuple[str, str]] | None = None) -> Row:
    """One edge. `info` maps node -> (kind, label) so the edge carries what
    each end IS — a caller walking the graph needs a title per hop, and a
    lookup per hop into the node tables is a scan per hop on the surface.
    Labels are not identity: the id hashes the ends, type and reason only."""
    t1 = tier == "t1"
    sk, sl = (info or {}).get(src, ("", ""))
    dk, dl = (info or {}).get(dst, ("", ""))
    payload = {"src": src, "dst": dst, "edge_type": edge_type, "via": via,
               "src_kind": sk, "src_label": sl, "dst_kind": dk, "dst_label": dl}
    if not t1:
        payload["score"] = score
    return Row(tier=tier, zone="link", source=SOURCE if t1 else SUGGEST_SOURCE,
               author="human" if t1 else "machine", grounds=t1, regenerable=not t1,
               created=created, origin_ref=src,
               id=stable_id("link" if t1 else "link.similar", src, dst, edge_type, via),
               payload=payload)


# ─────────────────────────────── T1 ───────────────────────────────


def _read(name: str, cols: str) -> list[tuple]:
    path = config.T1 / f"{name}.parquet"
    if not path.exists():
        return []
    import duckdb
    con = duckdb.connect(":memory:")
    try:
        have = {r[0] for r in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{path}')").fetchall()}
        want = [c.strip() for c in cols.split(",")]
        sel = ", ".join(c if c in have else f"NULL AS {c}" for c in want)
        return con.execute(f"SELECT {sel} FROM read_parquet('{path}')").fetchall()
    finally:
        con.close()


def explicit(notes: list[dict], memories: list[dict], pages: dict[str, dict],
             accepted: list[dict]) -> tuple[list[Row], dict[str, int]]:
    """Every link the owner made, between two nodes of the record.

    `notes`: {origin_ref, notion_id, title, body}. `memories`: {notion_id,
    supersedes, superseded_by} (JSON lists or lists). `pages`: the
    notion-writing cache's pages by id, for their `relations`. `accepted`:
    [{a, b, why}] the owner accepted from a suggestion.
    """
    nodes: set[str] = set()
    info: dict[str, tuple[str, str]] = {}
    by_title: dict[str, set[str]] = {}
    out: dict[tuple, Row] = {}
    dropped = {"no_node": 0, "ambiguous_title": 0}

    for n in notes:
        node = note_node(n["origin_ref"], n.get("notion_id"))
        n["_node"] = node
        nodes.add(node)
        info.setdefault(node, ("note", _label(n.get("title") or Path(n["origin_ref"]).stem)))
        for key in {_norm(n.get("title") or ""), _norm(Path(n["origin_ref"]).stem)}:
            if key:
                by_title.setdefault(key, set()).add(node)
    for m in memories:
        if m.get("notion_id"):
            nodes.add(m["notion_id"])
            info.setdefault(m["notion_id"], ("memory", _label(m.get("memory") or "")))

    def add(src, dst, kind, via):
        if src == dst:
            return
        if src not in nodes or dst not in nodes:
            dropped["no_node"] += 1
            return
        out.setdefault((src, dst, kind, via), edge(src, dst, kind, via, info=info))

    for n in notes:
        body = n.get("body") or ""
        for target in _WIKILINK.findall(body):
            hits = by_title.get(_norm(target), set())
            if len(hits) == 1:
                add(n["_node"], next(iter(hits)), "wikilink", target.strip())
            elif hits:
                dropped["ambiguous_title"] += 1
            else:
                dropped["no_node"] += 1
        for pid in _NOTION_LINK.findall(body):
            add(n["_node"], pid.lower(), "mention", "notion link")

    for pid, page in pages.items():
        for prop, ids in (page.get("relations") or {}).items():
            for other in ids:
                add(pid, other, "relation", prop)

    def _ids(v):
        if isinstance(v, str):
            try:
                v = json.loads(v or "[]")
            except json.JSONDecodeError:
                v = []
        return [x for x in (v or []) if x]

    for m in memories:
        me = m.get("notion_id")
        if not me:
            continue
        for older in _ids(m.get("supersedes")):
            add(me, older, "supersedes", "Supersedes")
        for newer in _ids(m.get("superseded_by")):
            add(newer, me, "supersedes", "Supersedes")

    def _node_id(x) -> str:
        x = str(x).strip()
        return x if x.startswith("ref:") else x.replace("-", "").lower()

    for a in accepted:
        if a.get("a") and a.get("b"):
            add(_node_id(a["a"]), _node_id(a["b"]), "accepted",
                str(a.get("why") or "accepted suggestion")[:200])

    return sorted(out.values(), key=lambda r: r.id), dropped


def load() -> list[Row]:
    """t1_link, from the note and memory zones this run just wrote."""
    notes = [dict(zip(("origin_ref", "notion_id", "title", "body"), r))
             for r in _read("notes", "origin_ref, notion_id, title, body")]
    memories = [dict(zip(("notion_id", "memory", "supersedes", "superseded_by"), r))
                for r in _read("memory", "notion_id, memory, supersedes, superseded_by")]
    pages: dict[str, dict] = {}
    cache = config.ROOT / "raw" / "notion-writing" / "pages.json"
    if cache.exists():
        try:
            pages = json.loads(cache.read_text(encoding="utf-8")).get("pages", {}) or {}
        except (json.JSONDecodeError, OSError):
            print("  link: pages.json unreadable — no relation edges this run")
    accepted: list[dict] = []
    acc = config.ROOT / "links-accepted.json"
    if acc.exists():
        try:
            accepted = [a for a in json.loads(acc.read_text(encoding="utf-8")) if isinstance(a, dict)]
        except (json.JSONDecodeError, OSError, TypeError):
            print("  link: links-accepted.json unreadable — no accepted edges this run")
    rows, dropped = explicit(notes, memories, pages, accepted)
    kinds: dict[str, int] = {}
    for r in rows:
        kinds[r.payload["edge_type"]] = kinds.get(r.payload["edge_type"], 0) + 1
    print(f"  link: {len(rows):,} edges ("
          + (", ".join(f"{n:,} {k}" for k, n in sorted(kinds.items())) or "none")
          + f"); dropped {dropped['no_node']:,} with an endpoint that is not a node, "
            f"{dropped['ambiguous_title']:,} ambiguous [[titles]]")
    return rows


# ─────────────────────────────── T2 ───────────────────────────────


def _rank(nodes: list[str], rows, *, k: int, floor: float) -> list[tuple[str, str, float]]:
    """Each node's k best partners at or above `floor`, as (a, b, score), a < b.

    `rows` yields (i, scores) — node i's score against every node. Ties break
    on node id, so the output is a function of the input and `exo verify`
    regenerates it exactly."""
    import numpy as np

    pairs: dict[tuple[str, str], float] = {}
    for gi, row in rows:
        row[gi] = -1.0
        # Stable on the id order so equal scores resolve the same way.
        cand = sorted((j for j in np.flatnonzero(row >= floor)),
                      key=lambda j: (-round(float(row[j]), 6), nodes[j]))[:k]
        for j in cand:
            a, b = sorted((nodes[gi], nodes[j]))
            pairs[(a, b)] = max(pairs.get((a, b), 0.0), round(float(row[j]), 4))
    return sorted(((a, b, s) for (a, b), s in pairs.items()), key=lambda t: (t[0], t[1]))


def similar(nodes: list[str], vecs, *, k: int = SIMILAR_K,
            floor: float = SIMILAR_FLOOR) -> list[tuple[str, str, float]]:
    """(a, b, cosine) for each node's k nearest at or above `floor`, a < b —
    ONE vector per node.

    `vecs` are unit vectors, row i for nodes[i]. Blocked so ten thousand nodes
    never hold a ten-thousand-square matrix.
    """
    import numpy as np

    if len(nodes) < 2:
        return []
    m = np.asarray(vecs, dtype=np.float32)

    def rows():
        for start in range(0, len(nodes), 1024):
            for i, row in enumerate(m[start:start + 1024] @ m.T):
                yield start + i, row
    return _rank(nodes, rows(), k=k, floor=floor)


def similar_chunks(nodes: list[str], owner: list[int], vecs, *, k: int = SIMILAR_K,
                   floor: float = SIMILAR_FLOOR,
                   block: int = 512) -> list[tuple[str, str, float]]:
    """Best-matching chunks (ADR-0038): two nodes score the MAX cosine between
    any chunk of one and any chunk of the other.

    `vecs` are unit vectors, one per chunk; `owner[c]` is the index in `nodes`
    of chunk c's node. Every node needs at least one chunk. Why max and not a
    mean of the top few: the thing being looked for is two notes that say
    nearly the same thing SOMEWHERE — one paragraph each, often in notes
    otherwise about different things. A mean over several pairs dilutes exactly
    that case back into the whole-note average this replaces. The floor and
    the per-node k hold the noise a max lets in.

    Blocked by node, so memory is `block` chunks × all chunks at a time.
    """
    import numpy as np

    if len(nodes) < 2:
        return []
    own = np.asarray(owner, dtype=np.int64)
    order = np.argsort(own, kind="stable")
    own = own[order]
    m = np.asarray(vecs, dtype=np.float32)[order]
    if len(np.unique(own)) != len(nodes):
        raise ValueError("every node needs at least one chunk")
    starts = np.flatnonzero(np.r_[True, own[1:] != own[:-1]])      # first chunk of node i
    ends = np.r_[starts[1:], len(own)]

    def rows():
        i = 0
        while i < len(nodes):
            j = i + 1                       # take whole nodes until the block is full
            while j < len(nodes) and ends[j] - starts[i] <= block:
                j += 1
            lo, hi = starts[i], ends[j - 1]
            per_chunk = np.maximum.reduceat(m[lo:hi] @ m.T, starts, axis=1)   # chunk × node
            per_node = np.maximum.reduceat(per_chunk, starts[i:j] - lo, axis=0)  # node × node
            for off, row in enumerate(per_node):
                yield i + off, row
            i = j
    return _rank(nodes, rows(), k=k, floor=floor)


def suggest(read_source, embed_texts) -> list[Row]:
    """t2_link: similarity edges between notes and confirmed memories.

    Reads T1 only, through the wall (`read_source`), and embeds the same
    inputs the vector zones do — the whole note (embed.embed_input) and each
    contextual atom (embed.atom_input) — so the content-addressed cache already
    holds nearly all of them, rather than reading `t2_note_vec`/`t2_atom_vec`,
    which would be derivation reading T2. Two nodes score by their
    best-matching chunks (`similar_chunks`, ADR-0038): a note's chunks are its
    whole-note input plus its atoms, a memory's is its text. Only grounds rows
    are nodes here: a suggestion off a Pending memory is a machine proposal
    about a machine proposal.
    """
    from .. import embed
    from ..t2 import _cut_blocks, _meaningful

    k = int(config.setting("links", "similar_k", SIMILAR_K))
    floor = float(config.setting("links", "similar_floor", SIMILAR_FLOOR))
    try:
        notes = read_source("SELECT origin_ref, notion_id, title, body FROM t1_notes "
                            "WHERE body <> '' AND grounds ORDER BY origin_ref")
    except Exception:
        # No Notion overlay on this instance, so no notion_id column at all.
        notes = read_source("SELECT origin_ref, '' AS notion_id, title, body FROM t1_notes "
                            "WHERE body <> '' AND grounds ORDER BY origin_ref")
    try:
        mems = read_source("SELECT notion_id, memory FROM t1_memory "
                           "WHERE grounds AND status = 'Confirmed' AND NOT superseded "
                           "ORDER BY notion_id")
    except Exception:
        mems = []
    chunks: dict[str, list[str]] = {}
    info: dict[str, tuple[str, str]] = {}
    for ref, nid, title, body in notes:
        node = note_node(ref, nid)
        if node in chunks:
            continue
        body = body or ""
        title_s = (title or "").strip()
        # The atomizer's own cut and filters, so each chunk input is one the
        # atom pass already embedded — and then the filter again on the
        # NORMALIZED words. An image-only span is an atom (its URL is full of
        # words) but reads as "Title\n\n[image]": as a chunk it would pair
        # every two notes with alike titles. A whole note that is only images
        # or embeds reads as "[image]" and would pair with every other such
        # note at 1.0. A note with nothing left is not a node.
        spans = [s for s in _cut_blocks(body)
                 if s != title_s and _meaningful(s) and _meaningful(embed.normalize(s))]
        whole = embed.embed_input(body)
        got = ([whole] if _PLACEHOLDER.sub("", whole).strip() else [])
        got += [embed.atom_input(title, s) for s in spans]
        if not got:
            continue
        chunks[node] = list(dict.fromkeys(got))
        info.setdefault(node, ("note", _label(title or Path(ref).stem)))
    for nid, memory in mems:
        if nid and nid not in chunks:
            chunks[nid] = [embed.embed_input(memory or "")]
            info.setdefault(nid, ("memory", _label(memory or "")))
    nodes = sorted(chunks)
    if len(nodes) < 2:
        return []
    owner = [i for i, n in enumerate(nodes) for _ in chunks[n]]
    texts = [t for n in nodes for t in chunks[n]]
    vecs = embed_texts(texts)
    import numpy as np
    m = np.asarray(vecs, dtype=np.float32)
    m /= (np.linalg.norm(m, axis=1, keepdims=True) + 1e-12)
    return [edge(a, b, "similar", f"cosine {s:.3f}", tier="t2", score=s, info=info)
            for a, b, s in similar_chunks(nodes, owner, m, k=k, floor=floor)]
