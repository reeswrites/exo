"""The link layer (ADR-0032): explicit edges, suggested edges, publication.

Synthetic only. The suggested-edge test injects vectors instead of embedding,
so it needs no model and no network.
"""
from __future__ import annotations

import duckdb
import numpy as np
import pyarrow as pa

from exo.loaders import links as lk
from exo.scripts_impl import publish
from exo.scripts_impl import fetch_notion_writing as fnw

A, B, C = "a" * 32, "b" * 32, "c" * 32


def _note(ref, title, body="", nid=""):
    return {"origin_ref": ref, "title": title, "body": body, "notion_id": nid}


def _edges(rows):
    return {(r.payload["src"], r.payload["dst"], r.payload["edge_type"], r.payload["via"]) for r in rows}


def test_wikilinks_resolve_by_title_or_filename_and_only_uniquely():
    notes = [_note("raw/a.md", "Alpha", "see [[Beta]] and [[gamma|the third]] and [[Nowhere]]"),
             _note("raw/b.md", "Beta"), _note("raw/gamma.md", "Something else")]
    rows, dropped = lk.explicit(notes, [], {}, [])
    a, b, g = (lk.note_node(n["origin_ref"], "") for n in notes)
    assert _edges(rows) == {(a, b, "wikilink", "Beta"), (a, g, "wikilink", "gamma")}
    assert dropped["no_node"] == 1
    assert all(r.tier == "t1" and r.grounds and r.author == "human" for r in rows)


def test_an_ambiguous_wikilink_is_dropped_not_guessed():
    notes = [_note("raw/a.md", "Alpha", "[[Twin]]"), _note("raw/x/twin.md", "Twin"),
             _note("raw/y/twin.md", "Twin")]
    rows, dropped = lk.explicit(notes, [], {}, [])
    assert rows == [] and dropped["ambiguous_title"] == 1


def test_a_node_is_its_notion_id_else_the_served_hash_of_its_ref():
    assert lk.note_node("raw/a.md", "AAAA-bbbb") == "aaaabbbb"
    assert lk.note_node("raw/a.md", "") == "ref:" + publish._hash_ref("raw/a.md")


def test_relations_and_pasted_links_between_nodes_become_edges():
    notes = [_note("n/a", "A", f"see https://www.notion.so/Some-Page-{B}", nid=A),
             _note("n/b", "B", nid=B)]
    pages = {A: {"relations": {"Related": [B, C]}}}       # C is not a node
    rows, dropped = lk.explicit(notes, [], pages, [])
    assert _edges(rows) == {(A, B, "mention", "notion link"), (A, B, "relation", "Related")}
    assert dropped["no_node"] == 1
    r = next(r for r in rows if r.payload["edge_type"] == "relation")
    assert r.payload["src_label"] == "A" and r.payload["dst_kind"] == "note"


def test_supersedes_from_either_side_is_one_edge_newer_to_older():
    mems = [{"notion_id": A, "memory": "new", "supersedes": f'["{B}"]', "superseded_by": "[]"},
            {"notion_id": B, "memory": "old", "supersedes": "[]", "superseded_by": f'["{A}"]'}]
    rows, _ = lk.explicit([], mems, {}, [])
    assert _edges(rows) == {(A, B, "supersedes", "Supersedes")}
    assert rows[0].payload["src_kind"] == "memory"


def test_an_accepted_suggestion_is_an_owner_edge():
    notes = [_note("n/a", "A", nid=A), _note("n/b", "B", nid=B)]
    rows, _ = lk.explicit(notes, [], {}, [{"a": A, "b": B, "why": "same argument"}])
    assert _edges(rows) == {(A, B, "accepted", "same argument")}


def test_the_relation_shape_is_read_off_page_properties():
    page = {"properties": {"Related": {"type": "relation", "relation": [{"id": "BB-bb"}]},
                           "Name": {"type": "title", "title": []}}}
    assert fnw.relations(page) == {"Related": ["bbbb"]}


def test_similar_is_k_nearest_above_the_floor_and_deterministic():
    nodes = ["n1", "n2", "n3", "n4"]
    v = np.array([[1, 0, 0], [0.95, 0.31, 0], [0.9, 0.0, 0.43], [0, 1, 0]], dtype=np.float32)
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    got = lk.similar(nodes, v, k=1, floor=0.8)
    assert got == lk.similar(nodes, v, k=1, floor=0.8)
    pairs = {(a, b) for a, b, _ in got}
    assert ("n1", "n2") in pairs and not any("n4" in p for p in pairs)


def test_suggested_edges_are_t2_never_grounds_and_read_only_t1():
    queries = []

    def read_source(sql):
        queries.append(sql)
        if "t1_notes" in sql:
            return [("n/a", A, "A", "alpha"), ("n/b", B, "B", "alpha too")]
        return [(C, "a confirmed memory")]

    def embed(texts):
        return [[1.0, 0.0], [1.0, 0.0], [0.0, 1.0]][:len(texts)]

    rows = lk.suggest(read_source, embed)
    assert all("t2_" not in q for q in queries), "derivation read a T2 table"
    assert _edges(rows) == {(A, B, "similar", "cosine 1.000")}
    r = rows[0]
    assert (r.tier, r.grounds, r.author, r.regenerable) == ("t2", False, "machine", True)


def _con(notes, links_rows, memories=None):
    con = duckdb.connect(":memory:")
    con.register("_n", pa.table({k: [n[k] for n in notes] for k in ("origin_ref", "folder", "notion_id", "body")}))
    con.execute("CREATE VIEW t1_notes AS SELECT * FROM _n")
    flats = [r.flat() for r in links_rows]
    cols = list(dict.fromkeys(k for f in flats for k in f))
    con.register("_l", pa.table({c: [f.get(c) for f in flats] for c in cols}))
    con.execute("CREATE VIEW t1_link AS SELECT * FROM _l")
    return con


def test_an_edge_publishes_only_when_both_ends_are_served():
    notes = [{"origin_ref": "n/a", "folder": "Open", "notion_id": A, "body": "x"},
             {"origin_ref": "n/b", "folder": "Open", "notion_id": B, "body": "x"},
             {"origin_ref": "n/c", "folder": "Journal", "notion_id": C, "body": "x"}]
    edges = [lk.edge(A, B, "relation", "R"), lk.edge(A, C, "relation", "R")]
    con = _con(notes, edges)
    sql, params = publish._link_select(con, "t1_link", {}, {"t1_notes": "serve"}, ["Open"], set())
    got = con.execute(sql, params).fetchall()
    cols = [d[0] for d in con.description]
    assert [(r[cols.index("src")], r[cols.index("dst")]) for r in got] == [(A, B)]
    # and a note held by ref (path axis, content guard) takes its edges with it
    sql, params = publish._link_select(con, "t1_link", {}, {"t1_notes": "serve"}, ["Open"], {"n/b"})
    assert con.execute(sql, params).fetchall() == []
    # and a held notes zone leaves no node at all
    sql, params = publish._link_select(con, "t1_link", {}, {"t1_notes": "hold"}, ["Open"], set())
    assert con.execute(sql, params).fetchall() == []
