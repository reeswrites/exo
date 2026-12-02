"""The row-level half of the D1 load (ADR-0026 phase 3).

`import.sh` skips a table whose count and digest already match D1, and used to
rewrite any table that did not — all of it, for however few rows had moved. On
2026-12-01 three notes-lane fires and the nightly wrote ~175,000 rows against a
free budget of 100,000 a day, because `t2_atom` (~20,000 rows) and `t1_notes`
(~3,000) change on nearly every fire and each change cost the whole table. This
is the part that writes only the rows that moved.

It ships INSIDE the bundle, beside `import.sh`, and runs on whatever machine runs
the import. So it is the standard library and nothing else: no `exo` import, no
duckdb, no third-party JSON. `python3` is on every runner that loads D1 today;
where it is not, `import.sh` notices and every changed table reloads in full,
which is the phase 2 behaviour and costs what it always did.

What it does, for one table that `import.sh` has already found to differ:

  1. Read what D1 holds, ONCE, before the run writes anything: `rowid`, the key
     columns and the row digest, paged by rowid. Rows read are the cheap meter
     (5,000,000 a day) and a rowid range is a seek, so a page costs its own rows.
  2. Check that read against the count and digest the probe just reported. A
     table that moved between the two is not a base to patch on top of.
  3. Plan: a bundle row whose (key, digest) D1 does not hold is INSERTed; a D1
     row whose (key, digest) the bundle does not carry is DELETEd by rowid.
     Everything else is left alone. A changed row is therefore one delete and
     one insert, which is what D1 bills for an UPDATE anyway.
  4. Refuse — print `full …` — whenever the diff would not be cheaper than a
     reload. `import.sh` then takes the old path for that table.

It writes nothing to D1 itself. It writes a SQL file, and `import.sh` applies it
through the same busy-queue handler, the same batching and the same read-back as
every other write. The read-back is what proves the diff was complete, and a
table that fails it is rewritten in full.

The bundle side comes from `rows/<table>.jsonl`, written by `publish_cf` for
tables whose key it verified at publish time: no two different rows share one.
The first line describes the table; every other line is one row: its key, its
digest and the exact rendered tuple the full reload would insert, so a row
inserted by a diff is byte-for-byte the row a reload would have written and
hashes the same.

Usage (from import.sh):
    python3 d1diff.py <db> <table> <live_rows> <live_digest> <bundle_dir> <out.sql>
The last line on stdout is the verdict, one of:
    diff <inserted> <deleted> <kept> <estimated_rows_written>
    full <reason>
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys

# Rows per key-read page. Big enough that t2_atom is a handful of calls, small
# enough that no single response is large; how many rows wrangler will return
# from one `--command` has never been measured against D1, so this does not lean
# on the answer. Overridable so the tests can make a small table page.
PAGE = int(os.environ.get("EXO_D1_PAGE", "5000"))

# rowids per DELETE. Each id is a few bytes, so this keeps the statement far
# below D1's ~100KB cap however large the ids get.
DELETE_BATCH = 500


# ───────────────────────── the bundle side ─────────────────────────


def load_bundle(path: str) -> tuple[dict, list[dict]]:
    """`rows/<table>.jsonl`: a header line, then one record per row."""
    with open(path, encoding="utf-8") as fh:
        meta = json.loads(fh.readline())
        rows = [json.loads(line) for line in fh if line.strip()]
    return meta, rows


def _key(values) -> tuple:
    # JSON lists are unhashable. A float that is integral compares and hashes
    # equal to its int, so a REAL key reads back from D1 as the same key.
    return tuple(values)


# ───────────────────────── the plan ─────────────────────────


def plan(bundle: list[tuple[tuple, int]],
         live: list[tuple[int, tuple, int]]) -> tuple[list[int], list[int], int]:
    """What to insert, what to delete, and how many rows stay put.

    `bundle` is [(key, digest)] in bundle order; `live` is [(rowid, key, digest)]
    as D1 holds it. Returns (indexes into `bundle` to insert, rowids to delete,
    rows kept).

    Matching is on the MULTISET of (key, digest), not the set, and both sides
    can repeat. The bundle can: an eligible table's key is never shared by two
    DIFFERENT rows, but a whole-row copy is allowed (t0_music holds scrobbles
    logged twice in one minute), and the bundle wants exactly as many copies as
    it has. D1 can too: half a table loaded twice is a failure this load has had,
    and every surplus copy of a row must go or the read-back will rightly refuse
    it.
    """
    want: dict[tuple, list[int]] = {}
    for i, (k, h) in enumerate(bundle):
        want.setdefault((k, h), []).append(i)
    deletes: list[int] = []
    kept = 0
    for rowid, k, h in live:
        slot = want.get((k, h))
        if slot:
            slot.pop()
            kept += 1
        else:
            deletes.append(rowid)
    inserts = sorted(i for slot in want.values() for i in slot)
    return inserts, deletes, kept


def decide(meta: dict, live: list[tuple[int, tuple, int]], probe_rows: int,
           probe_digest: int, inserts: list[int], deletes: list[int],
           kept: int) -> str | None:
    """None when the diff should be applied; otherwise why it should not."""
    if any(h is None for _, _, h in live):
        # A row with no digest predates the digest column; nothing about it can
        # be matched, so there is nothing for a diff to stand on.
        return "D1 holds rows with no digest"
    if len(live) != probe_rows or sum(h for _, _, h in live) != probe_digest:
        # ADR-0026 §3: drifted state is repaired by rewriting, not by patching on
        # top of an unknown. The probe and this read disagree, so one of them is
        # not what D1 holds.
        return (f"the key read ({len(live)} rows) disagrees with the probe "
                f"({probe_rows} rows)")
    if kept == 0:
        # Every row's digest carries the table's SHAPE (publish_cf._shape_hash),
        # so a kept row is the proof that the live table was created from this
        # bundle's DDL. No kept row, no proof — and a changed column or index
        # lands exactly here, because it changes every row's digest at once.
        return "no row survives (a shape change, or a table rewritten wholesale)"
    if len(inserts) + len(deletes) >= meta["rows"]:
        # A reload writes `rows` inserts and its DROP is free; a diff writes one
        # per insert and one per delete. Past this point the old path is cheaper.
        return (f"+{len(inserts)} -{len(deletes)} would write as much as "
                f"reloading {meta['rows']}")
    return None


def render(meta: dict, rows: list[dict], inserts: list[int],
           deletes: list[int]) -> str:
    """The SQL for one table's diff. Deletes first, so a changed row's old
    version is gone before its new one arrives — which also keeps an oversized
    row's pinned UPDATEs (see publish_cf._oversized_row) from finding it."""
    t = meta["table"]
    out: list[str] = []
    for at in range(0, len(deletes), DELETE_BATCH):
        ids = ", ".join(str(r) for r in deletes[at:at + DELETE_BATCH])
        out.append(f'DELETE FROM "{t}" WHERE rowid IN ({ids});')
    header = meta["insert_header"]
    cap = meta["max_bytes"]
    batch: list[str] = []
    size = len(header)
    for i in inserts:
        rec = rows[i]
        if "stmts" in rec:
            # Already split by the emitter; flush first so its INSERT precedes
            # its UPDATEs, exactly as in data/<table>.sql.
            if batch:
                out.append(header + ",\n".join(batch) + ";")
                batch, size = [], len(header)
            out.extend(rec["stmts"])
            continue
        tup = rec["v"]
        if batch and size + len(tup) + 2 > cap:
            out.append(header + ",\n".join(batch) + ";")
            batch, size = [], len(header)
        batch.append(tup)
        size += len(tup) + 2
    if batch:
        out.append(header + ",\n".join(batch) + ";")
    return "\n".join(out) + ("\n" if out else "")


# ───────────────────────── the D1 side ─────────────────────────


def _results(text: str) -> list[dict]:
    """The rows of a `wrangler d1 execute --json` answer.

    Parsed rather than pattern-matched, because these rows carry arbitrary key
    text. Scans for the JSON array instead of trusting stdout to be nothing else,
    because wrangler has printed banners and warnings there before."""
    dec = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "[" or (i and text[i - 1] != "\n"):
            continue
        try:
            doc, _ = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(doc, list) and doc and isinstance(doc[0], dict) \
                and "results" in doc[0]:
            return doc[0]["results"]
    raise RuntimeError(f"no result in wrangler's answer: {text[:300]!r}")


def read_live(db: str, meta: dict) -> list[tuple[int, tuple, int]]:
    """Every (rowid, key, digest) the live table holds, paged by rowid."""
    wrangler = shlex.split(os.environ.get("WRANGLER", "wrangler"))
    t = meta["table"]
    cols = ", ".join(f'"{c}" AS "k{i}"' for i, c in enumerate(meta["key"]))
    n_key = len(meta["key"])
    live: list[tuple[int, tuple, int]] = []
    last = None
    while True:
        where = f"WHERE rowid > {last} " if last is not None else ""
        sql = (f'SELECT rowid AS "r", {cols}, "{meta["row_hash"]}" AS "h" '
               f'FROM "{t}" {where}ORDER BY rowid LIMIT {PAGE}')
        proc = subprocess.run(
            [*wrangler, "d1", "execute", db, "--remote", "--json", "--command", sql],
            capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if proc.returncode != 0:
            raise RuntimeError(f"wrangler said: {(proc.stdout + proc.stderr).strip()[-500:]}")
        page = _results(proc.stdout)
        for r in page:
            live.append((int(r["r"]), _key(r[f"k{i}"] for i in range(n_key)), r["h"]))
        if len(page) < PAGE:
            return live
        last = int(page[-1]["r"])


# ───────────────────────── the command ─────────────────────────


def main(argv: list[str]) -> int:
    db, table, probe_rows, probe_digest, bundle_dir, out_sql = argv
    path = os.path.join(bundle_dir, "rows", f"{table}.jsonl")
    if not os.path.exists(path):
        print(f"full the bundle carries no rows/{table}.jsonl")
        return 0
    meta, rows = load_bundle(path)
    try:
        live = read_live(db, meta)
    except Exception as e:  # fail closed: an unreadable base is not a base
        print(f"  could not read {table}'s keys: {e}", file=sys.stderr)
        print("full could not read the live keys")
        return 0
    bundle = [(_key(r["k"]), r["h"]) for r in rows]
    inserts, deletes, kept = plan(bundle, live)
    why = decide(meta, live, int(probe_rows), int(probe_digest),
                 inserts, deletes, kept)
    if why:
        print(f"full {why}")
        return 0
    with open(out_sql, "w", encoding="utf-8") as fh:
        fh.write(render(meta, rows, inserts, deletes))
    # D1 bills one row written per row and one per index entry, for deletes as
    # well as inserts. An estimate, labelled as one: the meter line at the end of
    # the import is wrangler's own count.
    est = (len(inserts) + len(deletes)) * (1 + meta.get("indexes", 0))
    print(f"diff {len(inserts)} {len(deletes)} {kept} {est}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
