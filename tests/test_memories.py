"""The memories zone (ADR-0030): fetch shape, envelope by Status, publication.

Synthetic rows only — no Notion, no instance. The properties below are the
shapes the Notion API returns for a database row, written by hand.
"""
from __future__ import annotations

import json

import duckdb
import pytest

from exo.loaders import memories as lm
from exo.scripts_impl import brief, publish
from exo.scripts_impl import fetch_memories as fm
from exo import io


def _rt(text):
    return {"type": "rich_text", "rich_text": [{"plain_text": text, "text": {"content": text}}]}


def _sel(name):
    return {"type": "select", "select": {"name": name} if name else None}


def _page(pid="aaaa-bbbb", memory="Prefers walking to driving", status="Confirmed", **kw):
    props = {
        "Memory": {"type": "title", "title": [{"plain_text": memory}]},
        "Subject": _rt(kw.get("subject", "the owner")),
        "Quote": _rt(kw.get("quote", "")),
        "Source": _sel(kw.get("source", "In-chat save")),
        "Source link": {"type": "url", "url": kw.get("link")},
        "Status": _sel(status),
        "Type": _sel(kw.get("type", "Preference")),
        "Authorship": _sel(kw.get("authorship", "Mixed")),
        "Synced at": {"type": "date", "date": {"start": kw.get("synced", "2026-11-30")}},
        "Superseded by": {"type": "relation", "relation": [{"id": i} for i in kw.get("by", [])]},
        "Supersedes": {"type": "relation", "relation": []},
    }
    return {"id": pid, "properties": props, "created_time": "2026-11-30T00:00:00.000Z",
            "last_edited_time": "2026-11-30T01:00:00.000Z", "url": "https://notion.example/x"}


# ─────────────────────────────── fetch ───────────────────────────────


def test_a_row_is_read_from_properties_alone():
    m = fm.parse(_page(quote="I'd rather walk", link="https://chat.example/1"))
    assert m["memory"] == "Prefers walking to driving"
    assert m["quote"] == "I'd rather walk" and m["source_link"] == "https://chat.example/1"
    assert m["status"] == "Confirmed" and m["page_id"] == "aaaabbbb"
    assert "body" not in m


def test_status_is_case_folded_onto_the_three_and_otherwise_kept():
    assert fm.parse(_page(status="confirmed"))["status"] == "Confirmed"
    assert fm.parse(_page(status="Maybe"))["status"] == "Maybe"


def test_an_untitled_row_is_not_a_memory():
    assert fm.parse(_page(memory="")) is None


def test_the_database_id_accepts_a_pasted_collection_uri(monkeypatch):
    monkeypatch.setenv("EXO_MEMORIES_DATABASE", "collection://1234-abcd")
    assert fm.database_id() == "1234abcd"


def test_no_database_configured_is_a_refusal_not_a_crash(monkeypatch):
    monkeypatch.delenv("EXO_MEMORIES_DATABASE", raising=False)
    monkeypatch.setattr(fm.config, "setting", lambda s, k, d=None: d)
    assert fm.run() == 1


# ─────────────────────────────── load ───────────────────────────────


def _m(status, **kw):
    base = {"page_id": kw.pop("pid", status.lower() or "blank"), "memory": f"a {status} line",
            "status": status, "authorship": "Mixed", "subject": "the owner"}
    return {**base, **kw}


def test_only_confirmed_grounds():
    c, p, s = lm.row(_m("Confirmed")), lm.row(_m("Pending")), lm.row(_m("Superseded"))
    assert (c.tier, c.author, c.grounds) == ("t1", "human", True)
    assert (p.author, p.grounds) == ("machine", False)
    assert s.grounds is False and s.payload["superseded"] is True


@pytest.mark.parametrize("raw", ["", "Maybe", "confirmed?"])
def test_an_unrecognised_status_is_pending_and_never_grounds(raw):
    r = lm.row(_m(raw, pid="x"))
    assert r.payload["status"] == "Pending" and r.grounds is False
    assert r.payload["status_raw"] == raw


def test_a_superseded_by_relation_marks_a_confirmed_row_superseded():
    r = lm.row(_m("Confirmed", superseded_by=["newer"]))
    assert r.grounds is True and r.payload["superseded"] is True


def test_identity_is_the_page_not_the_wording():
    a = lm.row(_m("Pending", pid="p1"))
    b = lm.row({**_m("Confirmed", pid="p1"), "memory": "reworded"})
    assert a.id == b.id


def test_authorship_folds_the_owners_name_to_human():
    assert lm.authorship("Ada") == "human"
    assert lm.authorship("AI") == "ai" and lm.authorship("mixed") == "mixed"
    assert lm.authorship("") == ""


def test_no_cache_is_an_empty_zone(tmp_path, monkeypatch):
    monkeypatch.setattr(lm.config, "EXPORTS", tmp_path)
    assert lm.load() == []
    (tmp_path / lm.CACHE).write_text(json.dumps({"memories": [_m("Confirmed")]}))
    assert len(lm.load()) == 1


# ─────────────────────────────── publish ───────────────────────────────


def _zone(tmp_path, rows):
    con = duckdb.connect(":memory:")
    if rows:
        flats = [r.flat() for r in rows]
        cols = list(dict.fromkeys(k for f in flats for k in f))
        import pyarrow as pa
        con.register("_t", pa.table({c: [f.get(c) for f in flats] for c in cols}))
        con.execute("CREATE VIEW t1_memory AS SELECT * FROM _t")
    else:
        con.execute("CREATE VIEW t1_memory AS SELECT 'x' AS id, 'x' AS grounds WHERE false")
    return con


def _served(con, manifest):
    sql, params = publish._memory_select(con, manifest)
    return con.execute(sql, params).fetchall(), [d[0] for d in con.description]


def test_publication_serves_confirmed_rows_only(tmp_path):
    rows = [lm.row(_m("Confirmed")), lm.row(_m("Pending")), lm.row(_m("Superseded")),
            lm.row(_m("Maybe", pid="m"))]
    got, cols = _served(_zone(tmp_path, rows), {})
    assert [r[cols.index("status")] for r in got] == ["Confirmed"]


def test_a_memory_with_no_subject_is_not_held_by_an_empty_hold_list(tmp_path):
    con = _zone(tmp_path, [lm.row(_m("Confirmed", subject=""))])
    assert len(_served(con, {"memories": {"hold_subjects": []}})[0]) == 1


def test_a_held_subject_never_leaves_even_confirmed(tmp_path):
    rows = [lm.row(_m("Confirmed", pid="a", subject="Sleep")),
            lm.row(_m("Confirmed", pid="b", subject="Food"))]
    got, cols = _served(_zone(tmp_path, rows), {"memories": {"hold_subjects": ["sleep"]}})
    assert [r[cols.index("subject")] for r in got] == ["Food"]


def test_an_empty_zone_still_publishes_the_columns_the_tool_reads(tmp_path):
    got, cols = _served(_zone(tmp_path, []), {})
    assert got == [] and {"memory", "status", "superseded", "source_link"} <= set(cols)


def test_both_shipped_manifests_declare_the_zone():
    import pathlib
    root = pathlib.Path(publish.__file__).parents[2]
    for p in ("exo/templates/serve-manifest.json", "fixtures/instance/serve-manifest.json"):
        assert "t1_memory" in json.loads((root / p).read_text())["zones"], p


# ─────────────────────────────── brief ───────────────────────────────


def test_the_brief_lists_standing_memories_and_not_superseded_ones(tmp_path):
    rows = [lm.row(_m("Confirmed", pid=f"c{i}", memory=f"standing line {i:02d}",
                      synced_at=f"2026-11-{i + 1:02d}")) for i in range(15)]
    rows.append(lm.row(_m("Confirmed", pid="old", memory="an old line", superseded_by=["c1"])))
    con = _zone(tmp_path, rows)
    sql, params = publish._memory_select(con, {})
    con.execute(f"COPY ({sql}) TO '{tmp_path / 't1_memory.parquet'}' (FORMAT parquet)", params)
    text = brief.build({"t1_memory": 16}, src=tmp_path)
    section = text.split("## Standing memories", 1)[1].split("\n## ", 1)[0]
    assert "an old line" not in section
    assert section.count("\n- ") == brief.MEMORY_LINES
    assert "standing line 14" in section and "standing line 00" not in section
    assert "`memories` for the rest" in section
    assert "`memories`" in text.split("## What you can ask this surface for", 1)[1]
