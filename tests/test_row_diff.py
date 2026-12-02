"""A changed table writes only the rows that moved (ADR-0026 phase 3).

Phase 2 skips a table that matches and rewrites, whole, any table that does not.
On 2026-12-01 that cost the notes lane ~50,000 rows written per fire, because
`t2_atom` and `t1_notes` move on nearly every fire, and three fires plus the
nightly spent ~175,000 against a free budget of 100,000. Phase 3 diffs those
tables instead: insert what D1 lacks, delete by rowid what the bundle no longer
carries, leave the rest alone — and still prove the result with the read-back.

The end-to-end tests run the real `import.sh` and the real `d1diff.py` against a
real SQLite file, through the same fake wrangler as the phase 2 tests.
"""
from __future__ import annotations

import shutil
import sqlite3

import duckdb
import pytest

from exo.scripts_impl import d1diff, publish_cf

# The phase 2 harness: a wrangler that executes SQL against SQLite, and the meter.
from test_load_is_a_diff import _import, _written, d1  # noqa: F401  (d1 is a fixture)


# ───────────────────────── a bundle, with the diff sidecars ─────────────────────────


def _atoms(n, *, body="line"):
    return [(f"a{i}", f"notes/{i % 5}.md", f"{body} {i}") for i in range(n)]


BASE = {
    # Named for the real tables so they carry the real indexes (_INDEXES).
    "t2_atom": _atoms(40),
    "t1_notes": [(f"n{i}", f"notes/{i}.md", f"note {i}") for i in range(8)],
}


def _bundle(tmp_path, zones, scope="full", name="cf"):
    out = tmp_path / name
    if out.exists():
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True)
    (out / "ddl").mkdir()
    con = duckdb.connect(":memory:")
    schema, tables = [], {}
    try:
        for table, rows in zones.items():
            # A four-cell row is a scrobble: the play time is its `created`,
            # which is part of t0_music's diff key (publish_cf._DIFF_KEY).
            if rows and len(rows[0]) == 4:
                con.execute("CREATE OR REPLACE TABLE z (id VARCHAR, origin_ref VARCHAR, "
                            "body VARCHAR, created VARCHAR)")
                con.executemany("INSERT INTO z VALUES (?, ?, ?, ?)", rows)
            else:
                con.execute("CREATE OR REPLACE TABLE z (id VARCHAR, origin_ref VARCHAR, body VARCHAR)")
                if rows:
                    con.executemany("INSERT INTO z VALUES (?, ?, ?)", rows)
            pq = tmp_path / f"{name}-{table}.parquet"
            con.execute(f"COPY z TO '{pq}' (FORMAT PARQUET)")
            ddl, info = publish_cf._emit_table(con, pq, table, out / "data",
                                               ddl_dir=out / "ddl",
                                               rows_dir=out / "rows")
            schema.append(ddl)
            tables[table] = info
    finally:
        con.close()
    (out / "schema.sql").write_text("\n".join(schema) + "\n", encoding="utf-8")
    publish_cf._emit_reconcile(out, tables, scope)
    return out, tables


def _rows(db, table):
    """A table's content as a multiset, row_hash included, rowid not."""
    con = sqlite3.connect(db)
    try:
        return sorted(con.execute(f'SELECT * FROM "{table}"').fetchall())
    finally:
        con.close()


def _reference(tmp_path, d1, bundle, table):
    """What a full reload of `bundle` leaves in `table`, in a fresh database."""
    ref = dict(d1, db=tmp_path / "reference.sqlite")
    proc = _import(bundle, ref, EXO_D1_LOAD="full")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return _rows(ref["db"], table)


# ───────────────────────── eligibility: checked, never assumed ─────────────────────────


def test_a_table_with_a_unique_key_ships_its_rows_and_may_be_diffed(tmp_path):
    bundle, tables = _bundle(tmp_path, BASE)
    assert tables["t2_atom"]["diff"] is True
    assert (bundle / "rows" / "t2_atom.jsonl").exists()
    assert (bundle / "diff-tables.txt").read_text().split() == ["t1_notes", "t2_atom"]
    assert (bundle / "d1diff.py").exists(), "the helper ships in the bundle"
    meta, recs = d1diff.load_bundle(str(bundle / "rows" / "t2_atom.jsonl"))
    assert meta["key"] == ["id", "origin_ref"] and meta["rows"] == 40
    assert meta["indexes"] == 1, "t2_atom carries its origin_ref index"
    assert sum(r["h"] for r in recs) == tables["t2_atom"]["digest"]


def test_a_table_whose_key_repeats_is_not_diffed(tmp_path):
    """Two DIFFERENT rows on one key: a digest collision inside that key could
    pass for a kept row, so the table keeps phase 2's skip-or-reload."""
    zones = {"t2_thing": [("t1", "a.md", "one"), ("t1", "a.md", "two")]}
    bundle, tables = _bundle(tmp_path, zones)
    assert tables["t2_thing"]["duplicate_keys"] == 1
    assert tables["t2_thing"]["diff"] is False
    assert not (bundle / "rows" / "t2_thing.jsonl").exists()
    assert (bundle / "diff-tables.txt").read_text() == ""


def _plays(n, *, track="Heroes"):
    """n plays of one track: one id (the payload hash), one export file, n times."""
    return [("t1", "lastfm.csv", track, f"2026-01-{d:02}T10:00:00")
            for d in range(1, n + 1)]


def test_scrobbles_are_keyed_on_their_play_time(tmp_path):
    """t0_music's id hashes artist/album/track, so every repeat play of one track
    shares (id, origin_ref). With `created` in the key they do not."""
    bundle, tables = _bundle(tmp_path, {"t0_music": _plays(5)})
    info = tables["t0_music"]
    assert info["key"] == ["id", "origin_ref", "created"]
    assert info["duplicate_keys"] == 0 and info["diff"] is True
    assert (bundle / "diff-tables.txt").read_text().split() == ["t0_music"]


def test_a_whole_row_copy_does_not_disqualify_a_table(tmp_path):
    """A scrobble logged twice in one minute is the same row twice. One digest,
    so the multiset match keeps both copies and cannot confuse them."""
    plays = _plays(3) + [_plays(3)[1]]
    bundle, tables = _bundle(tmp_path, {"t0_music": plays})
    info = tables["t0_music"]
    assert info["duplicate_keys"] == 0 and info["repeated_rows"] == 1
    assert info["diff"] is True
    recs = (bundle / "rows" / "t0_music.jsonl").read_text().splitlines()[1:]
    assert len(recs) == 4, "every copy ships, so the diff wants every copy"


def test_the_music_day_rollup_is_keyed_on_its_day(tmp_path):
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE d AS SELECT * FROM (VALUES "
                "('2026-01-01', 3, 'Bowie'), ('2026-01-02', 1, 'Eno')) v(day, plays, artists)")
    (tmp_path / "data").mkdir()
    _, info = publish_cf._emit_table(con, None, "t0_music_day", tmp_path / "data",
                                     source="d", rows_dir=tmp_path / "rows")
    assert info["key"] == ["day"] and info["diff"] is True


def test_a_table_missing_its_key_or_with_no_rows_is_not_diffed(tmp_path):
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE d AS SELECT '2026-01-01' AS day, 3 AS plays")
    (tmp_path / "data").mkdir()
    _, info = publish_cf._emit_table(con, None, "t2_dayless", tmp_path / "data",
                                     source="d", rows_dir=tmp_path / "rows")
    assert info["key"] == [] and info["diff"] is False
    # t0_music without a `created` column cannot form its key.
    _, tables = _bundle(tmp_path, {"t0_music": [("t1", "lastfm.csv", "x")]})
    assert tables["t0_music"]["diff"] is False
    _, tables = _bundle(tmp_path, {"t2_empty": []})
    assert tables["t2_empty"]["diff"] is False


# ───────────────────────── the planner ─────────────────────────


def test_the_plan_inserts_the_new_deletes_the_gone_and_leaves_the_rest():
    bundle = [(("a", "r"), 1), (("b", "r"), 2), (("c", "r"), 30)]
    live = [(10, ("a", "r"), 1), (11, ("b", "r"), 2), (12, ("c", "r"), 3),
            (13, ("x", "r"), 9)]
    inserts, deletes, kept = d1diff.plan(bundle, live)
    # c changed: its old version (rowid 12) goes and its new one arrives.
    # x left the bundle: it goes. a and b are untouched.
    assert inserts == [2]
    assert sorted(deletes) == [12, 13]
    assert kept == 2


def test_the_plan_removes_surplus_copies_that_d1_holds():
    """Half a table loaded twice: every surplus copy has to go."""
    bundle = [(("a", "r"), 1)]
    live = [(1, ("a", "r"), 1), (2, ("a", "r"), 1), (3, ("a", "r"), 1)]
    inserts, deletes, kept = d1diff.plan(bundle, live)
    assert inserts == [] and kept == 1 and len(deletes) == 2


def test_the_plan_keys_on_digest_as_well_as_key():
    """Same key, different content: a changed row, not an untouched one."""
    inserts, deletes, kept = d1diff.plan([(("a", "r"), 2)], [(5, ("a", "r"), 1)])
    assert (inserts, deletes, kept) == ([0], [5], 0)


META = {"table": "t", "rows": 10, "indexes": 1,
        "insert_header": 'INSERT INTO "t" ("id", "row_hash") VALUES\n',
        "max_bytes": 40_000}


def test_decide_refuses_a_base_that_moved_since_the_probe():
    live = [(i, (str(i), "r"), 1) for i in range(10)]
    assert d1diff.decide(META, live, 10, 10, [0], [1], 9) is None
    assert "disagrees with the probe" in d1diff.decide(META, live, 11, 10, [0], [1], 9)
    assert "disagrees with the probe" in d1diff.decide(META, live, 10, 999, [0], [1], 9)


def test_decide_refuses_when_nothing_survives_or_a_reload_is_cheaper():
    live = [(i, (str(i), "r"), 1) for i in range(10)]
    # A shape change rehashes every row, so nothing is kept.
    assert "no row survives" in d1diff.decide(META, live, 10, 10,
                                             list(range(10)), list(range(10)), 0)
    assert "as much as reloading" in d1diff.decide(META, live, 10, 10,
                                                  list(range(6)), list(range(4)), 6)


def test_decide_refuses_rows_without_a_digest():
    live = [(1, ("a", "r"), None)]
    assert "no digest" in d1diff.decide(META, live, 1, 0, [], [], 1)


def test_render_deletes_before_it_inserts_and_batches_both():
    recs = [{"k": [str(i), "r"], "h": i, "v": f"('{i}', {i})"} for i in range(3)]
    sql = d1diff.render(META, recs, [0, 2], list(range(1, 1201)))
    lines = sql.splitlines()
    assert lines[0].startswith('DELETE FROM "t" WHERE rowid IN (1, 2,')
    assert sum(1 for x in lines if x.startswith("DELETE")) == 3  # 1,200 by 500
    assert sql.index("DELETE") < sql.index("INSERT")
    assert "('0', 0),\n('2', 2);" in sql


def test_the_wrangler_answer_is_found_past_a_banner():
    text = '▲ [WARNING] something\n[\n  {"results": [{"r": 1}], "success": true}\n]\n'
    assert d1diff._results(text) == [{"r": 1}]


# ───────────────────────── end to end, against SQLite ─────────────────────────


def _second(base=BASE):
    """Two rows changed, three added, two removed — in t2_atom only."""
    atoms = list(base["t2_atom"])
    atoms[3] = ("a3", "notes/3.md", "line 3, edited")
    atoms[7] = ("a7", "notes/2.md", "line 7, edited")
    atoms = [a for a in atoms if a[0] not in ("a10", "a11")]
    atoms += [("new1", "notes/9.md", "fresh"), ("new2", "notes/9.md", "fresh too"),
              ("new3", "notes/1.md", "and another")]
    return {**base, "t2_atom": atoms}


def test_a_second_publish_writes_only_the_rows_that_moved(tmp_path, d1):
    bundle, _ = _bundle(tmp_path, BASE)
    assert _import(bundle, d1).returncode == 0
    d1["sql"].unlink()

    bundle, tables = _bundle(tmp_path, _second())
    # A small page, so the key read has to page to see the whole table.
    proc = _import(bundle, d1, EXO_D1_PAGE="7")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "diff t2_atom  (has 40 rows, bundle has 41): +5 -4 rows, 36 untouched" \
        in proc.stdout, proc.stdout
    assert "1 table(s) already match this bundle" in proc.stdout  # t1_notes
    # 2 changed rows (a delete and an insert each), 3 added, 2 removed.
    assert _written(proc) == 9, proc.stdout
    assert "1 diffed (+5 -4 rows)" in proc.stdout
    assert "every table matches the bundle" in proc.stdout

    applied = d1["sql"].read_text()
    assert 'DROP TABLE IF EXISTS "t2_atom"' not in applied, (
        "a diffed table must not be dropped — the re-insert is the bill")
    assert applied.count("rowid IN") == 1

    # The table equals what a full reload would have left, row_hash included.
    assert _rows(d1["db"], "t2_atom") == _reference(tmp_path, d1, bundle, "t2_atom")
    # Revocation: the removed rows are gone, the old versions of edited ones too.
    ids = {r[0] for r in _rows(d1["db"], "t2_atom")}
    assert not ids & {"a10", "a11"}
    bodies = {r[2] for r in _rows(d1["db"], "t2_atom")}
    assert "line 3" not in bodies and "line 3, edited" in bodies

    # And the result is a fixed point: the same bundle again writes nothing.
    again = _import(bundle, d1)
    assert again.returncode == 0
    assert "2 table(s) already match this bundle" in again.stdout
    assert _written(again) == 0


def test_the_notes_lane_diffs_its_partial_bundle_and_drops_nothing(tmp_path, d1):
    full = {**BASE, "t0_music": [("t", "lastfm.csv", "x")]}
    bundle, _ = _bundle(tmp_path, full)
    assert _import(bundle, d1).returncode == 0

    lane = {"t1_notes": BASE["t1_notes"] + [("n99", "notes/99.md", "new note")],
            "t2_atom": _second()["t2_atom"]}
    bundle, _ = _bundle(tmp_path, lane, scope="partial", name="lane")
    proc = _import(bundle, d1)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "dropping nothing" in proc.stdout
    assert "diff t1_notes" in proc.stdout and "diff t2_atom" in proc.stdout
    assert _written(proc) == 10, proc.stdout
    assert _rows(d1["db"], "t0_music"), "a partial bundle drops nothing"


def test_an_oversized_row_arrives_whole_through_a_diff(tmp_path, d1):
    """Notes bodies are uncapped. A long one added by a diff takes the same
    INSERT-then-UPDATE pieces a reload would, and lands whole."""
    bundle, _ = _bundle(tmp_path, BASE)
    assert _import(bundle, d1).returncode == 0

    long_body = "word " * 30_000
    grown = {**BASE, "t1_notes": BASE["t1_notes"] + [("big", "notes/big.md", long_body)]}
    bundle, _ = _bundle(tmp_path, grown)
    proc = _import(bundle, d1)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "diff t1_notes" in proc.stdout, proc.stdout
    con = sqlite3.connect(d1["db"])
    assert con.execute('SELECT body FROM t1_notes WHERE id = ?', ("big",)
                       ).fetchone()[0] == long_body


def test_a_diff_that_does_not_land_falls_back_to_a_full_reload(tmp_path, d1):
    """The read-back is the proof. Arranged as 2026-08-19 was: the write goes
    in, reports success, and a row quietly is not there — after the diff."""
    bundle, _ = _bundle(tmp_path, BASE)
    assert _import(bundle, d1).returncode == 0

    bundle, _ = _bundle(tmp_path, _second())
    d1["sabotage"].write_text('DELETE FROM "t2_atom" WHERE "id" = \'a20\';\n',
                              encoding="utf-8")
    proc = _import(bundle, d1)
    assert "diff t2_atom" in proc.stdout, proc.stdout
    assert "a diffed table does not match yet" in proc.stdout
    assert "FALLBACK: the diff of t2_atom did not produce the bundle" in proc.stdout
    assert "reapplying ddl/t2_atom.sql" in proc.stdout
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _rows(d1["db"], "t2_atom") == _reference(tmp_path, d1, bundle, "t2_atom")


def test_a_wholesale_change_reloads_rather_than_diffs(tmp_path, d1):
    """An atomiser change rewrites every atom; a diff would cost double."""
    bundle, _ = _bundle(tmp_path, BASE)
    assert _import(bundle, d1).returncode == 0
    d1["sql"].unlink()

    bundle, _ = _bundle(tmp_path, {**BASE, "t2_atom": _atoms(40, body="split")})
    proc = _import(bundle, d1)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "reload t2_atom  (same row count, different content) — whole, not diffed" \
        in proc.stdout, proc.stdout
    assert 'DROP TABLE IF EXISTS "t2_atom"' in d1["sql"].read_text()
    assert _written(proc) == 40


def test_a_shape_change_reloads_rather_than_diffs(tmp_path, d1, monkeypatch):
    """Every row's digest carries the DDL, so an index change keeps no row and
    the table goes the DROP/CREATE way that applies it."""
    bundle, _ = _bundle(tmp_path, BASE)
    assert _import(bundle, d1).returncode == 0
    monkeypatch.setitem(publish_cf._INDEXES, "t2_atom", ["origin_ref", "body"])
    bundle, _ = _bundle(tmp_path, _second())
    proc = _import(bundle, d1)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "no row survives" in proc.stdout, proc.stdout
    con = sqlite3.connect(d1["db"])
    assert con.execute("SELECT count(*) FROM sqlite_master WHERE name = "
                       "'idx_t2_atom_body'").fetchone()[0] == 1


def test_a_table_whose_key_repeats_still_reloads_whole(tmp_path, d1):
    rows = {"t2_thing": [("t1", "a.md", f"v{d}") for d in range(1, 9)]}
    bundle, _ = _bundle(tmp_path, rows)
    assert _import(bundle, d1).returncode == 0
    rows["t2_thing"].append(("t1", "a.md", "v9"))
    bundle, _ = _bundle(tmp_path, rows)
    proc = _import(bundle, d1)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "reload t2_thing  (has 8 rows, bundle has 9)" in proc.stdout
    assert "diff t2_thing" not in proc.stdout
    assert _written(proc) == 9


def test_a_new_scrobble_writes_one_row_not_the_stream(tmp_path, d1):
    """The case phase 3 was first for: a night with new plays used to reload all
    ~43,000 rows of t0_music. Now it writes the new plays — and a double-logged
    scrobble survives the diff as two rows, exactly as a reload leaves it."""
    plays = _plays(8) + [_plays(8)[2]]
    bundle, _ = _bundle(tmp_path, {"t0_music": plays})
    assert _import(bundle, d1).returncode == 0
    plays.append(("t1", "lastfm.csv", "Heroes", "2026-01-09T10:00:00"))
    bundle, _ = _bundle(tmp_path, {"t0_music": plays})
    proc = _import(bundle, d1)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "diff t0_music" in proc.stdout, proc.stdout
    assert _written(proc) == 1, "t0_music has no index, so one play is one row"
    assert _rows(d1["db"], "t0_music") == _reference(tmp_path, d1, bundle, "t0_music")
    assert len(_rows(d1["db"], "t0_music")) == 10


@pytest.mark.parametrize("env,expect", [
    ({"EXO_D1_LOAD": "skip"}, "reload t2_atom  (has 40 rows, bundle has 41)\n"),
    ({"EXO_D1_PYTHON": "no-such-python"}, "no no-such-python"),
])
def test_the_diff_can_be_turned_off_without_turning_off_the_skip(
        tmp_path, d1, env, expect):
    bundle, _ = _bundle(tmp_path, BASE)
    assert _import(bundle, d1).returncode == 0
    bundle, _ = _bundle(tmp_path, _second())
    proc = _import(bundle, d1, **env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert expect in proc.stdout, proc.stdout
    assert "diff t2_atom" not in proc.stdout
    assert "1 table(s) already match this bundle" in proc.stdout
    assert _written(proc) == 41


def test_exo_d1_load_full_still_rewrites_everything(tmp_path, d1):
    bundle, _ = _bundle(tmp_path, BASE)
    assert _import(bundle, d1).returncode == 0
    bundle, _ = _bundle(tmp_path, _second())
    proc = _import(bundle, d1, EXO_D1_LOAD="full")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "diff " not in proc.stdout.replace("0 diffed", "")
    assert _written(proc) == 41 + 8


def test_an_unreadable_key_read_reloads_that_table(tmp_path, d1):
    """Fail closed: a key read D1 refuses is not a base to diff against."""
    bundle, _ = _bundle(tmp_path, BASE)
    assert _import(bundle, d1).returncode == 0
    bundle, _ = _bundle(tmp_path, _second())
    flaky = tmp_path / "flaky-wrangler"
    flaky.write_text(
        '#!/bin/sh\n'
        'case "$*" in *"ORDER BY rowid"*) echo "D1_ERROR: refused" >&2; exit 1 ;; esac\n'
        f'exec "{d1["wrangler"]}" "$@"\n', encoding="utf-8")
    flaky.chmod(0o755)
    proc = _import(bundle, d1, WRANGLER=str(flaky))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "whole, not diffed: could not read the live keys" in proc.stdout, proc.stdout
    assert "D1_ERROR: refused" in proc.stdout
    assert _rows(d1["db"], "t2_atom") == _reference(tmp_path, d1, bundle, "t2_atom")
