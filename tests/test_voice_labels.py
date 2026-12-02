"""Block-level voice labels (ADR-0036): the grammar, the voice of every block,
the verified owner label, and the promise that an unlabeled page reads exactly
as it did before any of this existed."""
from __future__ import annotations

import json
import os

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

import _voice_harness as H
from exo import config
from exo.loaders import notion_writing as nw
from exo.loaders import voice
from exo.notes.sources.notion import blocks as B
from exo.scripts_impl import fetch_notion_writing as fnw
from exo.scripts_impl import publish

OWNER = "ada"


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    for k in ("ROOT", "VAULT", "setting", "OWNER_VOICE", "T0"):
        monkeypatch.setattr(config, k, getattr(config, k))
    for k in ("EXO_NOTION_WRITING_ADOPT", "EXO_NOTION_WRITING_EXCLUDE",
              "EXO_NOTION_WRITING_MIXED", "EXO_NOTION_WRITING_SKIP"):
        monkeypatch.setenv(k, os.environ.get(k, ""))
    H.configure(config, tmp_path, monkeypatch.setenv)
    config.T0 = tmp_path / "t0"
    return tmp_path


# ─────────────────────────────── building blocks ───────────────────────────────

_n = [0]


def blk(kind, text="", children=None):
    _n[0] += 1
    b = {"id": f"b{_n[0]:04d}", "type": kind,
         kind: {"rich_text": [{"plain_text": text, "annotations": {}}] if text else []}}
    if children:
        b["_children"] = children
    return b


LONG = "a considered paragraph of the owner's own writing on keeping records. " * 4
CLAUDE_TEXT = "Here is a structured overview of the approach you described, in three parts. " * 3


def page(pid, tree, *, path="Home", body=None, **kw):
    rendered, _ = B.render(tree)
    return {"page_id": pid, "title": pid, "body": rendered if body is None else body,
            "body_chars": len(rendered.strip()), "blocks": B.outline(tree),
            "created": "2026-03-01T10:00:00.000Z", "folder": "", "path": path,
            "database": "", "created_by": {"type": "unknown", "id": "me"},
            "last_edited_by": {"type": "unknown", "id": "me"}, "authorship_prop": "",
            "apple_notes_id": "", **kw}


def overlay(*pages, rows=()):
    out = nw.overlay(list(rows), {"pages": {p["page_id"]: p for p in pages}})
    return {r.payload["uuid"]: r for r in out}, nw.spans()


def chat(tmp_path, *turns):
    """A t0_chat parquet holding his turns (and one of the assistant's)."""
    (tmp_path / "t0").mkdir(exist_ok=True)
    rows = [("his", t, "chat-logs/a.md", i) for i, t in enumerate(turns, 1)]
    rows.append(("world", CLAUDE_TEXT, "chat-logs/a.md", 99))
    pq.write_table(pa.table({k: [r[i] for r in rows] for i, k in
                             enumerate(("channel", "text", "origin_ref", "turn"))}),
                   tmp_path / "t0" / "chat.parquet")


# ─────────────────────────────── the grammar ───────────────────────────────


@pytest.mark.parametrize("marker,voice_", [
    (f"[!{OWNER}]", OWNER), (f"[!{OWNER}-edited]", f"{OWNER}-edited"),
    ("[!claude]", "claude"), ("[!ai]", "claude"), ("[!quote]", "quote"),
    ("[!Claude]", "claude"),
])
def test_each_layer_is_read(marker, voice_):
    assert voice.parse_label(f"{marker} meta\nwords")["voice"] == voice_


def test_an_unknown_marker_parses_but_names_no_voice():
    lab = voice.parse_label("[!note] something")
    assert lab["layer"] == "note" and lab["voice"] is None


def test_not_a_label():
    assert voice.parse_label("an ordinary quote [!claude] mid-line") is None
    assert voice.parse_label("") is None


def test_claude_meta_splits_into_model_date_and_link():
    lab = voice.parse_label("[!claude] Opus 5.5 · 2026-12-01 · https://claude.ai/chat/x\nthe reply")
    assert (lab["model"], lab["date"], lab["link"]) == ("Opus 5.5", "2026-12-01",
                                                        "https://claude.ai/chat/x")
    assert lab["rest"] == "the reply"


def test_quote_meta_is_its_source():
    lab = voice.parse_label("[!quote] A Book, p. 12\nthe line")
    assert (lab["voice"], lab["quote_source"], lab["model"]) == ("quote", "A Book, p. 12", "")


def test_a_label_covers_its_children_and_never_the_next_block():
    tree = [blk("quote", "[!claude] Opus 5.5", [blk("paragraph", "child one"),
                                                 blk("bulleted_list_item", "child two")]),
            blk("paragraph", "after the quote")]
    cut = voice.page_spans(page("p", tree), "human")
    assert [(s["voice"], s["text"]) for s in cut] == [
        ("claude", "child one\n\nchild two"), (OWNER, "after the quote")]


def test_a_label_inside_a_column_still_counts():
    tree = [blk("column_list", "", [blk("column", "", [blk("quote", "[!quote] X\nquoted")]),
                                    blk("column", "", [blk("paragraph", "mine")])])]
    cut = voice.page_spans(page("p", tree), "human")
    assert [(s["voice"], s["text"], s["quote_source"]) for s in cut] == [
        ("quote", "quoted", "X"), (OWNER, "mine", "")]


def test_an_unknown_marker_is_unknown_and_recorded():
    [s] = voice.page_spans(page("p", [blk("quote", "[!draft] v2\nwords")]), "human")
    assert (s["voice"], s["grounds"], s["label"]) == ("unknown", False, "draft")
    assert "[!draft]" in s["flag"]


def test_an_unlabeled_quote_on_a_human_page_is_not_a_label():
    tree = [blk("quote", "just a quote"), blk("paragraph", LONG)]
    assert voice.page_spans(page("p", tree), "human") == []


# ─────────────────────────────── voice per page type ───────────────────────────────


def test_unlabeled_blocks_take_the_page_default():
    tree = [blk("paragraph", "plain words here"), blk("quote", "[!quote] S\nq")]
    for verdict, want in (("human", OWNER), ("unreviewed", OWNER), ("ai", "claude"),
                          ("mixed", "unknown")):
        cut = voice.page_spans(page("p", tree), verdict)
        assert cut[0]["voice"] == want, verdict
        assert cut[0]["grounds"] is (want == OWNER)


def test_a_labeled_human_page_grounds_only_through_its_spans():
    tree = [blk("paragraph", LONG), blk("quote", f"[!claude] Opus\n{CLAUDE_TEXT}")]
    by, spans = overlay(page("h", tree))
    assert by["h"].grounds is False and by["h"].author == "human"
    assert [(s.payload["voice"], s.grounds, s.author) for s in spans] == [
        (OWNER, True, "human"), ("claude", False, "machine")]
    assert all(s.payload["note_id"] == by["h"].id for s in spans)
    assert spans[1].payload["model"] == "Opus"


def test_an_unlabeled_mixed_page_never_grounds():
    p = page("m", [blk("paragraph", LONG), blk("paragraph", LONG)], path="Home/Research Log")
    by, spans = overlay(p)
    assert "m" in by and by["m"].grounds is False   # listed, never grounding
    assert {(s.payload["voice"], s.grounds) for s in spans} == {("unknown", False)}
    assert all(s.payload["flag"] == "unlabeled on a mixed page" for s in spans)


def test_an_adopted_mixed_note_keeps_its_row_but_stops_grounding():
    from exo.provenance import Row
    row = Row(tier="t1", zone="note", source="second-brain", author="human",
              created="2024-03-01", origin_ref="raw/import/a.md",
              payload={"title": "Week", "note_type": "raw", "voice": "", "facet": "",
                       "folder": "Notes", "uuid": "U", "body": LONG})
    p = page("m", [blk("paragraph", LONG)], title="Week", database=H.ARCHIVE,
             folder="Notes", apple_notes_id="x", created="2024-03-01T10:00:00.000Z")
    (config.ROOT / "notion-authorship.json").write_text(json.dumps({"m": {"author": "mixed"}}))
    out = nw.overlay([row], {"pages": {"m": p}})
    [r] = out
    assert (r.id, r.origin_ref, r.grounds) == (row.id, "raw/import/a.md", False)
    assert [s.payload["voice"] for s in nw.spans()] == ["unknown"]


# ─────────────────────────────── verified owner labels ───────────────────────────────


def test_an_owner_label_on_a_mixed_page_grounds_when_he_said_it_in_chat(env):
    said = "I think the record should outlive every tool that reads it, and that’s the point. " * 3
    chat(env, said)
    tree = [blk("quote", f"[!{OWNER}]\n" + said.replace("’", "'").replace(". ", ".  ")),
            blk("paragraph", LONG)]
    _, spans = overlay(page("m", tree, path="Home/Research Log"))
    s = spans[0].payload
    assert (s["voice"], s["verified"], spans[0].grounds) == (OWNER, True, True)


def test_a_long_turn_split_into_chunks_still_verifies(env):
    first, second = "word " * 300, "more words " * 150
    (env / "t0").mkdir()
    pq.write_table(pa.table({"channel": ["his", "his"], "text": [first.strip(), second.strip()],
                             "origin_ref": ["c.md", "c.md"], "turn": [3, 3]}),
                   env / "t0" / "chat.parquet")
    assert voice.Verifier(voice.chat_turns)(first + "\n" + second)


def test_claude_text_labeled_as_the_owner_is_held_as_unknown(env):
    chat(env, "something he really said once in a chat about records")
    tree = [blk("quote", f"[!{OWNER}]\n{CLAUDE_TEXT}")]
    _, spans = overlay(page("m", tree, path="Home/Research Log"))
    s = spans[0].payload
    assert (s["voice"], s["verified"], s["label"], spans[0].grounds) == (
        "unknown", False, OWNER, False)
    assert "not found verbatim" in s["flag"]


def test_an_owner_label_on_an_ai_page_verifies_against_a_human_page():
    mine = "the archive is mine because I can read it without the engine, " * 4
    human = page("h", [blk("paragraph", mine + ". " + LONG)])
    ai = page("a", [blk("paragraph", "Drafted with Claude"), blk("paragraph", CLAUDE_TEXT),
                    blk("quote", f"[!{OWNER}]\n{mine}")])
    by, spans = overlay(human, ai)
    assert by["a"].grounds is False
    [s] = [s for s in spans if s.payload["label"] == OWNER]
    assert (s.payload["voice"], s.payload["verified"], s.grounds) == (OWNER, True, True)


def test_a_mixed_page_does_not_verify_against_itself_or_another_mixed_page():
    words = "words that appear only on pages nobody has said are his alone"
    other = page("m2", [blk("paragraph", words + " " + LONG)], path="Home/Research Log")
    this = page("m1", [blk("quote", f"[!{OWNER}]\n{words}"), blk("paragraph", words)],
                path="Home/Research Log")
    _, spans = overlay(other, this)
    assert not any(s.grounds for s in spans)


def test_an_owner_label_on_a_human_page_is_simply_his():
    tree = [blk("quote", f"[!{OWNER}]\nnever said anywhere else"), blk("paragraph", LONG)]
    _, spans = overlay(page("h", tree))
    assert (spans[0].payload["voice"], spans[0].payload["verified"], spans[0].grounds) == (
        OWNER, False, True)


# ─────────────────────────────── min_body_chars ───────────────────────────────


def test_min_body_chars_counts_only_his_characters_toward_grounding():
    """400+ characters, under 20 of them his: nothing of it grounds. But the page
    is still writing, so it stays LISTED — a note row that never grounds."""
    short = "a short note of his"
    tree = [blk("paragraph", short), blk("quote", f"[!claude]\n{CLAUDE_TEXT * 3}")]
    by, spans = overlay(page("h", tree))
    assert "h" in by and by["h"].grounds is False
    assert not any(s.grounds for s in spans)
    assert spans[0].payload["flag"] == "page under min_body_chars"


def test_a_mixed_page_with_nothing_of_his_verified_stays_listed():
    """The 2026-12-01 live run dropped 509 Mixed pages from t1_notes outright:
    no labels, so no verified words of his, so zero characters toward the
    minimum. Listed, not grounding, is what was meant."""
    p = page("m", [blk("paragraph", LONG)], path="Home/Research Log")
    by, spans = overlay(p)
    assert "m" in by and by["m"].grounds is False
    assert by["m"].payload["authorship"] == "mixed"
    assert spans and not any(s.grounds for s in spans)


def test_a_page_too_short_to_be_writing_is_still_not_listed():
    tree = [blk("paragraph", "tiny"), blk("quote", "[!claude]\nalso tiny")]
    by, _ = overlay(page("h", tree))
    assert "h" not in by


def test_enough_of_his_words_makes_a_spanned_page_writing():
    tree = [blk("paragraph", LONG), blk("quote", f"[!claude]\n{CLAUDE_TEXT}")]
    by, _ = overlay(page("h", tree))
    assert "h" in by


# ─────────────────────────────── backward compatibility ───────────────────────────────


def test_unlabeled_human_and_ai_pages_are_byte_identical_to_before_labels(monkeypatch):
    """Golden from the engine at origin/main before this change (same harness)."""
    golden = json.loads((H.DATA / "golden.json").read_text(encoding="utf-8"))
    cache, vault = H.inputs()
    now = json.loads(json.dumps(H.snapshot(cache, vault), sort_keys=True))
    # ADR-0039 adds three dating columns to new Notion rows. They are outside
    # the id and change no date here (the harness configures no import rule),
    # so the rows are otherwise byte-identical.
    dating = {"created_basis", "created_approx", "created_note"}
    assert [{k: v for k, v in n.items() if k not in dating} for n in now["notes"]] \
        == golden["notes"]
    assert now["atoms"] == golden["atoms"]
    assert nw.spans() == []


def test_a_page_cached_in_the_old_shape_still_loads():
    old = page("h", [blk("paragraph", LONG)])
    del old["blocks"]
    by, spans = overlay(old)
    assert by["h"].grounds is True and spans == []


def test_an_old_shape_mixed_page_is_one_unknown_span():
    old = page("m", [blk("paragraph", LONG)], path="Home/Research Log")
    del old["blocks"]
    _, [s] = overlay(old)
    assert (s.payload["voice"], s.payload["block_id"], s.grounds) == ("unknown", "", False)
    assert s.payload["flag"] == "no block structure cached"


def test_the_fetch_rereads_an_old_shape_page_only_when_its_body_shows_a_label():
    assert fnw._needs_blocks({"body": "text\n\n> [!claude] Opus\nreply"})
    assert fnw._needs_blocks({"body": "    > [!quote] src"})
    assert not fnw._needs_blocks({"body": "> an ordinary quote"})
    assert not fnw._needs_blocks({"body": "> [!claude] x", "blocks": []})
    # A mixed page needs its outline even with no label in it yet; a human
    # one does not, and nothing that already has an outline is re-read.
    assert fnw._needs_blocks({"body": "plain"}, "mixed")
    assert not fnw._needs_blocks({"body": "plain"}, "human")
    assert not fnw._needs_blocks({"body": "plain", "blocks": []}, "mixed")


def test_outline_keeps_ids_types_text_and_children_but_not_child_pages():
    tree = [{"id": "aa-bb", "type": "quote", "quote": {"rich_text": [
                {"plain_text": "[!claude] M\n", "annotations": {"bold": True}},
                {"plain_text": "reply", "annotations": {}}]},
             "_children": [blk("paragraph", "kid")]},
            {"id": "cc", "type": "child_page", "child_page": {"title": "Elsewhere"}}]
    [node] = B.outline(tree)
    assert (node["id"], node["type"], node["text"]) == ("aabb", "quote", "[!claude] M\nreply")
    assert node["children"][0]["text"] == "kid"


# ─────────────────────────────── t1 → t2 ───────────────────────────────


def test_atoms_of_a_spanned_page_come_only_from_its_grounding_spans():
    tree = [blk("paragraph", LONG), blk("quote", f"[!claude] Opus\n{CLAUDE_TEXT}")]
    snap = H.snapshot({"pages": {"h": page("h", tree)}}, [])
    texts = [a["text"] for a in snap["atoms"]]
    assert texts == [LONG.strip()]
    assert snap["atoms"][0]["voice"] == OWNER


# ─────────────────────────────── serving ───────────────────────────────


def test_t1_span_is_not_served_unless_declared(tmp_path):
    import duckdb
    con = duckdb.connect()
    con.execute("CREATE TABLE t (folder VARCHAR, origin_ref VARCHAR)")
    con.execute("CREATE VIEW t1_notes AS SELECT * FROM t")
    con.execute("CREATE VIEW t1_span AS SELECT 1 AS x")
    manifest = {"zones": {"t1_notes": "serve"}, "note_folders": {}, "path_zones": {}}
    problems = publish._check_coverage(con, manifest)
    assert any("t1_span" in p for p in problems)
    manifest["zones"]["t1_span"] = "hold"
    assert not any("t1_span" in p for p in publish._check_coverage(con, manifest))


def test_the_shipped_manifests_hold_t1_span():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for rel in ("exo/templates/serve-manifest.json", "fixtures/instance/serve-manifest.json"):
        assert json.loads((root / rel).read_text())["zones"]["t1_span"] == "hold", rel


def test_a_short_owner_paragraph_cannot_verify_even_when_it_matches():
    # "That makes sense." appears in any large corpus of his words by chance;
    # a Claude line that short must not become his by matching it.
    v = voice.Verifier(lambda: ["That makes sense. I think the archive should be mine first."])
    assert not v("That makes sense.")
    assert not v("That makes sense.\n\nI think the archive should be mine first.")
    assert v("I think the archive should be mine first.")
    assert voice.verifiable("one two three four five words here at least")
    assert not voice.verifiable("too short to count")


def test_an_owner_label_on_an_unreviewed_page_is_checked_not_trusted():
    tree = [blk("quote", f"[!{OWNER}]\n{CLAUDE_TEXT}"), blk("paragraph", "plain words here")]
    cut = voice.page_spans(page("u", tree), "unreviewed", verify=lambda _t: False)
    assert (cut[0]["voice"], cut[0]["grounds"]) == ("unknown", False)
    assert "not found verbatim" in cut[0]["flag"]
    # unlabeled blocks on an unreviewed page keep today's meaning
    assert (cut[1]["voice"], cut[1]["grounds"]) == (OWNER, True)
    ok = voice.page_spans(page("u", tree), "unreviewed", verify=lambda _t: True)
    assert (ok[0]["voice"], ok[0]["verified"], ok[0]["grounds"]) == (OWNER, True, True)


# ─────────────────────────────── findable, not grounding ───────────────────────────────


def test_a_listed_mixed_note_gets_a_search_vector_from_its_whole_body(monkeypatch):
    """With nothing of his verified there is no grounding span to embed, and
    search is by vector alone, so a listed Mixed page would be unfindable. It is
    embedded from its body, read through `read` (the vector grounds nothing);
    a note with a grounding span keeps the span's vector; an ai page, still
    never findable, gets none."""
    from exo import t2
    source = {"t1_notes": [("g1", "his note")],
              "t1_span": [("s1", "his verified span")]}
    monkeypatch.setattr(t2, "_ready", lambda *a: True)
    monkeypatch.setattr(t2, "read_source", lambda sql, *a: list(
        source["t1_span"] if "t1_span" in sql else source["t1_notes"]))
    monkeypatch.setattr(t2, "_listed_notes", lambda: [
        ("m1", "Claude's words and his"), ("s1", "whole mixed body"), ("m1", "a version")])
    monkeypatch.setattr(t2.embed, "embed_texts", lambda texts: [[float(len(t))] for t in texts])
    rows = {r.id: r for r in t2.embed_notes()}
    assert set(rows) == {"g1", "s1", "m1"}
    assert rows["s1"].payload["vec"] == [float(len("his verified span"))], "spans win"
    assert all(r.grounds is False for r in rows.values())


def test_listed_notes_are_read_without_the_catalog_file(tmp_path, monkeypatch):
    """A rebuild on a fresh checkout runs T2 before the catalog file exists. The
    first CI rebuild after engine #75 died opening it."""
    import duckdb
    from exo import catalog, t2
    t1 = tmp_path / "t1"
    t1.mkdir()
    duckdb.sql(f"""COPY (SELECT * FROM (VALUES
        ('m1', 'mixed body', false, 'human'), ('g1', 'his', true, 'human'),
        ('a1', 'machine body', false, 'machine'), ('e1', '', false, 'human'))
        t(id, body, grounds, author)) TO '{t1}/notes.parquet' (FORMAT parquet)""")
    monkeypatch.setitem(catalog._TIER_DIR, "t1", t1)
    monkeypatch.setattr(t2.config, "CATALOG", tmp_path / "no-such-catalog.duckdb")
    assert t2._listed_notes() == [("m1", "mixed body")]
    monkeypatch.setitem(catalog._TIER_DIR, "t1", tmp_path / "empty")
    assert t2._listed_notes() == []
