"""Field checks over the published projection: is the data RIGHT, not just there.

A nightly that ran is not a nightly that wrote what it should. The failures that
cost the most were quiet ones — a skill that stopped filling `Started` on chat
digests, so for days every new digest was dated the day it was written rather
than the day of the chat, and nothing anywhere noticed. A row existed, a column
was blank, and every downstream reader treated the fallback date as the truth.

So an instance declares, in exo.toml, what its data should look like, and every
publish checks it:

    [[quality]]
    name = "Chat digests carry their chat's date"
    table = "t1_notes"
    where = "link <> ''"          # which rows the rule is about (SQL, optional)
    ok = "dated_by <> ''"         # what a good row satisfies (SQL)
    recent_days = 7               # only rows whose date is this recent
    min_share = 0.9               # fail when fewer than this share pass

    [[quality]]
    name = "Notion writing is arriving"
    table = "t1_notes"
    max_age_days = 3              # fail when the newest row is older than this

Checked here, by the engine, rather than by an agent reading the data: the
answer is deterministic, it costs no upstream API quota, and it does not share
a blind spot with the agents that WRITE the data it checks.

A failed check never blocks the publish. One broken field is not a reason to
hold back every other source's fresh rows; it is a reason to say, in the brief
every caller reads, that answers drawing on that field may be wrong. The
results land in `_quality.json` beside the projection for anything that wants
them whole.

The rules are the instance's own configuration, so `where` and `ok` are SQL
fragments run against local parquet by the owner's own pipeline — there is no
caller in the loop to inject anything.
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path

import duckdb

from . import config

DEFAULT_MIN_SHARE = 0.9


def rules() -> list[dict]:
    """The instance's `[[quality]]` tables, as written."""
    raw = config._CFG.get("quality", [])
    return [r for r in raw if isinstance(r, dict)] if isinstance(raw, list) else []


def _today() -> _dt.date:
    return _dt.datetime.now(_dt.timezone.utc).date()


def check(src: Path, rule_list: list[dict] | None = None,
          today: _dt.date | None = None) -> list[dict]:
    """Run every rule against the parquet tables in `src`.

    Each result is {name, table, ok, detail}. A rule that cannot be evaluated
    (missing table, bad SQL) is a failure with the reason, not a skip: a check
    that silently stops checking is the failure this module exists to catch.
    """
    rule_list = rules() if rule_list is None else rule_list
    today = today or _today()
    con = duckdb.connect(":memory:")
    out = []
    for r in rule_list:
        name = str(r.get("name") or r.get("table") or "unnamed check")
        table = str(r.get("table") or "")
        res = {"name": name, "table": table, "ok": False, "detail": ""}
        path = src / f"{table}.parquet"
        if not table or not path.exists():
            res["detail"] = f"table {table or '(none)'} is not in the projection"
            out.append(res)
            continue
        try:
            res.update(_one(con, f"read_parquet('{path}')", r, today))
        except duckdb.Error as e:
            res["detail"] = f"could not evaluate: {str(e).splitlines()[0][:200]}"
        out.append(res)
    con.close()
    return out


def _one(con, rel: str, r: dict, today: _dt.date) -> dict:
    date_col = str(r.get("date_column") or "created")
    where = [f"({r['where']})"] if r.get("where") else []
    if r.get("recent_days") is not None:
        since = today - _dt.timedelta(days=int(r["recent_days"]))
        where.append(f"TRY_CAST(left(CAST(\"{date_col}\" AS VARCHAR), 10) AS DATE) "
                     f">= DATE '{since.isoformat()}'")
    cond = " AND ".join(where) or "TRUE"

    if r.get("max_age_days") is not None:
        newest = con.sql(
            f"SELECT max(TRY_CAST(left(CAST(\"{date_col}\" AS VARCHAR), 10) AS DATE)) "
            f"FROM {rel} WHERE {cond}").fetchone()[0]
        limit = int(r["max_age_days"])
        if newest is None:
            return {"ok": False, "detail": "no dated rows"}
        age = (today - newest).days
        return {"ok": age <= limit,
                "detail": f"newest row {newest.isoformat()} ({age} days old, limit {limit})"}

    ok_sql = r.get("ok")
    if not ok_sql:
        col = r.get("column")
        if not col:
            return {"ok": False, "detail": "rule has neither `ok`, `column` nor `max_age_days`"}
        ok_sql = f"coalesce(CAST(\"{col}\" AS VARCHAR), '') <> ''"
    n, good = con.sql(
        f"SELECT count(*), count(*) FILTER (WHERE coalesce(({ok_sql}), FALSE)) "
        f"FROM {rel} WHERE {cond}").fetchone()
    if n == 0:
        # Nothing to judge is not a failure of THIS rule; pair it with a
        # max_age_days rule when absence itself is the problem.
        return {"ok": True, "detail": "no rows in scope"}
    share = good / n
    floor = float(r.get("min_share", DEFAULT_MIN_SHARE))
    return {"ok": share >= floor,
            "detail": f"{good} of {n} rows pass ({share:.0%}, needs {floor:.0%})"}


def failures(results: list[dict]) -> list[dict]:
    return [r for r in results if not r["ok"]]
