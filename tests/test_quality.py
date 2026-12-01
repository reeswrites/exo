"""Field checks over the projection (exo/quality.py) and their place in the brief."""
import datetime as dt
import json

import duckdb

from exo import quality
from exo.scripts_impl import brief

TODAY = dt.date(2026, 12, 1)


def _table(tmp_path, name, rows):
    con = duckdb.connect()
    cols = list(rows[0])
    values = ", ".join("(" + ", ".join(repr(r[c]) for c in cols) + ")" for r in rows)
    con.sql(f"COPY (SELECT * FROM (VALUES {values}) t({', '.join(cols)})) "
            f"TO '{tmp_path / name}.parquet' (FORMAT parquet)")


def _digests(tmp_path, dated: int, undated: int, day="2026-11-29"):
    rows = ([{"link": "https://claude.ai/chat/x", "dated_by": "Started", "created": day}] * dated
            + [{"link": "https://claude.ai/chat/y", "dated_by": "", "created": day}] * undated
            + [{"link": "", "dated_by": "", "created": day}] * 5)   # not digests
    _table(tmp_path, "t1_notes", rows)


DIGEST_RULE = {"name": "digests dated", "table": "t1_notes", "where": "link <> ''",
               "ok": "dated_by <> ''", "recent_days": 7, "min_share": 0.9}


def test_share_rule_catches_the_undated_digests(tmp_path):
    _digests(tmp_path, dated=2, undated=8)
    [r] = quality.check(tmp_path, [DIGEST_RULE], today=TODAY)
    assert not r["ok"] and "2 of 10" in r["detail"]


def test_share_rule_passes_when_digests_are_dated(tmp_path):
    _digests(tmp_path, dated=10, undated=0)
    [r] = quality.check(tmp_path, [DIGEST_RULE], today=TODAY)
    assert r["ok"]


def test_recent_window_ignores_old_rows(tmp_path):
    _digests(tmp_path, dated=0, undated=10, day="2026-10-01")
    [r] = quality.check(tmp_path, [DIGEST_RULE], today=TODAY)
    assert r["ok"] and r["detail"] == "no rows in scope"


def test_column_shorthand_means_non_empty(tmp_path):
    _digests(tmp_path, dated=1, undated=1)
    [r] = quality.check(tmp_path, [{"table": "t1_notes", "column": "dated_by",
                                    "where": "link <> ''", "min_share": 0.5}], today=TODAY)
    assert r["ok"]


def test_freshness_rule(tmp_path):
    _digests(tmp_path, dated=1, undated=0, day="2026-11-20")
    rule = {"name": "notes arriving", "table": "t1_notes", "max_age_days": 3}
    [r] = quality.check(tmp_path, [rule], today=TODAY)
    assert not r["ok"] and "11 days old" in r["detail"]


def test_a_rule_that_cannot_run_fails_rather_than_skips(tmp_path):
    _digests(tmp_path, dated=1, undated=0)
    missing, bad = quality.check(tmp_path, [
        {"name": "gone", "table": "t9_nothing", "column": "x"},
        {"name": "typo", "table": "t1_notes", "ok": "no_such_column <> ''"},
    ], today=TODAY)
    assert not missing["ok"] and "not in the projection" in missing["detail"]
    assert not bad["ok"] and "could not evaluate" in bad["detail"]


def test_rules_come_from_the_instance_config(monkeypatch):
    monkeypatch.setattr(quality.config, "_CFG", {"quality": [DIGEST_RULE, "junk"]})
    assert quality.rules() == [DIGEST_RULE]
    monkeypatch.setattr(quality.config, "_CFG", {})
    assert quality.rules() == []


def test_the_brief_names_failed_checks_and_only_those(tmp_path):
    (tmp_path / "_quality.json").write_text(json.dumps({"results": [
        {"name": "digests dated", "table": "t1_notes", "ok": False, "detail": "2 of 10 rows pass"},
        {"name": "notes arriving", "table": "t1_notes", "ok": True, "detail": "fine"},
    ]}))
    text = brief.build({}, src=tmp_path)
    assert "## Data problems" in text
    assert "digests dated (`t1_notes`): 2 of 10 rows pass" in text
    assert "notes arriving" not in text


def test_the_brief_is_silent_when_every_check_passes(tmp_path):
    (tmp_path / "_quality.json").write_text(json.dumps({"results": [
        {"name": "ok one", "table": "t1_notes", "ok": True, "detail": "fine"}]}))
    assert "## Data problems" not in brief.build({}, src=tmp_path)
