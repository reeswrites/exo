"""loaders/notion_writing.overlay — Notion pages folded into t1_notes."""
from __future__ import annotations

import pytest

from exo.loaders import notion_writing as nw
from exo.provenance import Row

ARCHIVE = "a" * 32
BOT = {"type": "unknown", "id": "bot"}
ME = {"type": "unknown", "id": "me"}


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(nw.config, "ROOT", tmp_path)
    monkeypatch.setattr(nw.config, "VAULT", tmp_path / "vault")
    monkeypatch.setattr(nw.config, "setting", lambda s, k, d=None: d)
    monkeypatch.setenv("EXO_NOTION_WRITING_ADOPT", ARCHIVE)
    monkeypatch.setenv("EXO_NOTION_WRITING_EXCLUDE", "Private")
    monkeypatch.setenv("EXO_NOTION_WRITING_MIXED", "Research Log")
    monkeypatch.delenv("EXO_NOTION_WRITING_SKIP", raising=False)
    return tmp_path


def _vault_row(ref, title="On caching", body="hello world", uuid="U", created="2024-03-01",
               folder="Notes", modified="", version=1, root=None):
    if root is not None:
        f = root / "vault" / ref
        f.parent.mkdir(parents=True, exist_ok=True)
        extra = f"modified: {modified}\nversion: {version}\n" if modified else ""
        f.write_text(f"---\ntitle: {title}\nuuid: {uuid}\n{extra}---\n\n{body}\n")
    return Row(tier="t1", zone="note", source="second-brain", author="human",
               created=created, origin_ref=ref,
               payload={"title": title, "note_type": "raw", "voice": "", "facet": "",
                        "folder": folder, "uuid": uuid, "body": body})


def _page(pid, title="On caching", body="hello world", created="2024-03-01T10:00:00.000Z",
          folder="", path="Home", database="", created_by=BOT, last_edited_by=BOT, **kw):
    return {"page_id": pid, "title": title, "body": body, "body_chars": len(body),
            "created": created, "folder": folder, "path": path, "database": database,
            "created_by": created_by, "last_edited_by": last_edited_by,
            "authorship_prop": "", "apple_notes_id": "x" if database else "", **kw}


def _cache(*pages):
    return {"pages": {p["page_id"]: p for p in pages}}


LONG = "a considered paragraph of his own writing. " * 10


def test_no_cache_changes_nothing():
    rows = [_vault_row("raw/import/a.md")]
    assert nw.overlay(rows, cache=None) is rows or nw.overlay(rows) == rows


def test_an_adopted_note_keeps_its_id_source_ref_and_vault_folder():
    row = _vault_row("raw/import/a.md", folder="Notes")
    [out] = nw.overlay([row], _cache(_page("p1", database=ARCHIVE, folder="Drafts")))
    assert (out.id, out.source, out.origin_ref) == (row.id, "second-brain", "raw/import/a.md")
    assert out.payload["folder"] == "Notes"
    assert out.payload["authorship"] == "human"


def test_an_unadopted_vault_note_keeps_its_id_and_gets_no_verdict():
    row = _vault_row("raw/import/a.md")
    [out] = nw.overlay([row], _cache())
    assert out.id == row.id and out.payload["authorship"] == ""


def test_older_edit_versions_leave_the_index(env):
    a = _vault_row("raw/import/a.md", modified="2026-08-17T23:00", root=env)
    b = _vault_row("raw/import/a-v2.md", modified="2026-08-18T00:26", version=2, root=env)
    out = nw.overlay([a, b], _cache(_page("p1", database=ARCHIVE)))
    assert [r.origin_ref for r in out] == ["raw/import/a-v2.md"]
    assert out[0].payload["authorship"] == "human"


def test_a_notion_edit_replaces_the_body_but_a_spelling_difference_does_not():
    row = _vault_row("raw/import/a.md", body="I _really_ mean it\n1. one")
    same = _page("p1", database=ARCHIVE, body="I *really* mean it\n- one", last_edited_by=ME)
    [out] = nw.overlay([row], _cache(same))
    assert out.payload["body"] == row.payload["body"] and out.id == row.id

    edited = _page("p1", database=ARCHIVE, body="I mean it, and more", last_edited_by=ME)
    [out] = nw.overlay([row], _cache(edited))
    assert out.payload["body"] == "I mean it, and more"

    by_importer = _page("p1", database=ARCHIVE, body="I mean it, and more")
    [out] = nw.overlay([row], _cache(by_importer))
    assert out.payload["body"] == row.payload["body"]


def test_new_pages_become_their_own_rows():
    out = nw.overlay([], _cache(
        _page("p1", title="Essay", body=LONG, path="Home/Writing", created_by=ME),
        _page("p2", title="Travel Plans", body=LONG, database=ARCHIVE, folder="Notes",
              created="2022-09-19T16:39:00.000Z")))
    by = {r.payload["uuid"]: r for r in out}
    assert by["p1"].source == "notion-writing"
    assert by["p1"].origin_ref == "raw/notion-writing/p1"
    assert by["p1"].payload["folder"] == ""          # unfiled -> held
    assert by["p2"].payload["folder"] == "Notes"     # archive keeps its folder
    assert by["p2"].created == "2022-09-19"


def test_private_short_and_ambiguous_pages_are_not_indexed():
    rows = [_vault_row("raw/import/a.md", uuid="A"), _vault_row("raw/import/b.md", uuid="B")]
    out = nw.overlay(rows, _cache(
        _page("p1", title="Shopping", body=LONG, database=ARCHIVE, folder="Private/Shopping"),
        _page("p2", title="People", body=LONG, path="Home/Private/People"),
        _page("p3", title="Stub", body="short"),
        _page("p4", database=ARCHIVE, body=LONG)))       # ties a.md and b.md
    assert {r.origin_ref for r in out} == {"raw/import/a.md", "raw/import/b.md"}


def test_ai_pages_are_machine_and_not_grounds_and_unlabeled_mixed_is_listed_not_grounding():
    out = nw.overlay([], _cache(
        _page("p1", title="Draft", body="🤖 Drafted with Claude\n\n" + LONG, path="Home"),
        _page("p2", title="Week 12", body=LONG, path="Home/Research Log")))
    by = {r.payload["uuid"]: r for r in out}
    assert (by["p1"].author, by["p1"].grounds, by["p1"].payload["authorship"]) == ("machine", False, "ai")
    # ADR-0036, "Listed, not grounding": an unlabeled mixed page has no
    # characters of his, so nothing of it grounds — but it is writing, so it
    # stays a note row. Its text is one unknown span that never grounds.
    assert (by["p2"].author, by["p2"].grounds, by["p2"].payload["authorship"]) == ("human", False, "mixed")
    [span] = nw.spans()
    assert (span.payload["page_id"], span.payload["voice"], span.grounds) == ("p2", "unknown", False)


def test_authorship_is_left_out_of_the_id():
    row = _vault_row("raw/import/a.md")
    payload = dict(row.payload, authorship="mixed")
    assert nw.note_id("second-brain", payload) == row.id


def test_a_chat_digest_carries_its_chat_link_without_changing_any_note_id():
    url = "https://claude.ai/chat/77bee321-20eb-4c39-a124-493e5a68edb5"
    [plain] = nw.overlay([], _cache(_page("p1", title="Digest", body=LONG, created_by=ME)))
    [linked] = nw.overlay([], _cache(_page("p1", title="Digest", body=LONG, created_by=ME,
                                           chat_url=url)))
    assert linked.payload["link"] == url
    assert plain.payload["link"] == ""
    # A pointer about the note, not its content: the id (and first_seen with it)
    # must be the one the note had before links existed.
    assert linked.id == plain.id
    before = {k: v for k, v in plain.payload.items() if k != "link"}
    assert nw.note_id(plain.source, before) == plain.id


def test_every_note_carries_its_notion_page_without_changing_any_id():
    # A Notion-native note: its own page.
    [new] = nw.overlay([], _cache(_page("p9", title="Essay", body=LONG, created_by=ME)))
    assert new.payload["notion_id"] == "p9"
    before = {k: v for k, v in new.payload.items() if k != "notion_id"}
    assert nw.note_id(new.source, before) == new.id
    # A vault note adopted onto a Notion page: that page.
    row = _vault_row("raw/import/a.md", folder="Notes")
    [out] = nw.overlay([row], _cache(_page("p1", database=ARCHIVE, folder="Drafts")))
    assert out.payload["notion_id"] == "p1" and out.id == row.id
    # A vault note Notion never received: none.
    [lone] = nw.overlay([_vault_row("raw/import/b.md")], _cache())
    assert lone.payload["notion_id"] == ""


# ─────────── dates: a migration stamp is not a date (ADR-0039) ───────────

IMPORTER = {"type": "unknown", "id": "importer-0000"}
MOVE = "2030-01-15T13:02:00.000Z"          # the day pages were moved in
RULE = {"import_windows": [["2030-01-15T00:00:00Z", "2030-01-16T00:00:00Z"]],
        "importer_ids": ["importer-0000"]}


@pytest.fixture
def dated(env, monkeypatch):
    monkeypatch.setattr(nw.config, "setting",
                        lambda s, k, d=None: RULE.get(k, d) if s == "notion_writing" else d)
    return env


def _moved(pid, **kw):
    """A page moved in from another workspace: no date property, and its
    created_time is the move."""
    return _page(pid, body=LONG, created=MOVE, created_time=MOVE, dated_by="",
                 created_by=IMPORTER, **kw)


def test_an_imported_page_is_undated_and_says_so(dated):
    [r] = nw.overlay([], _cache(_moved("p1")))
    assert r.created is None                     # never the day of the move
    assert r.payload["created_basis"] == "import"
    [plain] = nw.overlay([], _cache(_page("p1", body=LONG, created=MOVE, created_by=IMPORTER)))
    assert r.id == plain.id                      # re-dating re-mints nothing


def test_the_rule_needs_both_window_and_importer_when_both_are_set(dated):
    # The owner's own page made the same day is his writing that day.
    [mine] = nw.overlay([], _cache(_page("p2", body=LONG, created=MOVE, created_time=MOVE,
                                         dated_by="", created_by=ME)))
    assert (mine.created, mine.payload["created_basis"]) == ("2030-01-15", "native")
    # The importer's page on another day was not part of the move.
    later = "2030-03-01T09:00:00.000Z"
    [other] = nw.overlay([], _cache(_page("p3", body=LONG, created=later, created_time=later,
                                          dated_by="", created_by=IMPORTER)))
    assert (other.created, other.payload["created_basis"]) == ("2030-03-01", "native")


def test_no_rule_configured_stamps_nothing(env):
    [r] = nw.overlay([], _cache(_moved("p1")))
    assert (r.created, r.payload["created_basis"]) == ("2030-01-15", "native")


def test_an_apple_dated_page_keeps_its_date(dated):
    [r] = nw.overlay([], _cache(_page("p1", body=LONG, created="2019-04-02T08:00:00.000Z",
                                      created_time=MOVE, dated_by="Created",
                                      created_by=IMPORTER)))
    assert (r.created, r.payload["created_basis"]) == ("2019-04-02", "apple")


def test_a_native_page_keeps_its_created_time(dated):
    t = "2030-06-01T10:00:00.000Z"
    [r] = nw.overlay([], _cache(_page("p1", body=LONG, created=t, created_time=t,
                                      dated_by="", created_by=ME)))
    assert (r.created, r.payload["created_basis"]) == ("2030-06-01", "native")


def test_an_owner_override_wins_and_is_labeled(dated):
    import json
    (dated / "notion-dates.json").write_text(json.dumps({
        "p1": {"created": "2020-06-01", "basis": "path", "note": "2020 applications"},
        "p2": {"created_approx": "by 2021-03-04", "basis": "blog post"},
        "p3": {"basis": "nothing to go on"},          # no date: ignored
    }))
    out = nw.overlay([], _cache(_moved("p1"), _moved("p2"), _moved("p3")))
    by = {r.payload["uuid"]: r for r in out}
    assert by["p1"].created == "2020-06-01"
    assert by["p1"].payload["created_basis"] == "override"
    assert by["p1"].payload["created_note"] == "path: 2020 applications"
    assert by["p2"].created is None
    assert by["p2"].payload["created_approx"] == "by 2021-03-04"
    assert by["p2"].payload["created_basis"] == "override"
    assert (by["p3"].created, by["p3"].payload["created_basis"]) == (None, "import")
    # An override on an adopted page replaces the vault's date too.
    (dated / "notion-dates.json").write_text(json.dumps({"p9": {"created": "2018-01-01"}}))
    row = _vault_row("raw/import/a.md")
    [a] = nw.overlay([row], _cache(_page("p9", database=ARCHIVE)))
    assert (a.created, a.payload["created_basis"], a.id) == ("2018-01-01", "override", row.id)


def test_spans_of_an_imported_page_are_undated_too(dated):
    nw.overlay([], _cache(_moved("p1", path="Home/Research Log")))
    assert nw.spans() and all(s.created is None for s in nw.spans())
