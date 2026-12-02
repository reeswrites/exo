"""`wh publish --cf` — reshape the serve projection into a Cloudflare bundle.

The canonical projection (`zones/_serve/*.parquet`) is the decision about what
may leave; this is only a change of shape for the host that serves it. Nothing
here re-decides policy — it reads what publish already filtered, so a held row
cannot reappear by taking a different road out.

Cloudflare has no DuckDB, so the projection splits along its two access patterns:

  tabular  -> D1 (SQLite). 53k rows, ~5MB. Everything the fixed tools filter and
              aggregate over.
  vectors  -> a flat Float32Array in R2, loaded whole into the Worker isolate.
              10,971 x 384d x 4B = 16.85MB, comfortably inside the 128MB limit,
              so brute-force dot product replaces a vector database entirely.
              This is deliberate: Vectorize's free tier is ~5M stored dimensions
              and the corpus already sits at 4.21M, so it would be outgrown
              within months of normal note-writing.

The stored vectors are already unit-norm (verified: min = max = 1.0), so cosine
similarity IS the dot product. The Worker must normalize the *query* embedding
it gets back from Workers AI, and nothing else.

Bundle layout under zones/_serve/cf/:
    schema.sql        CREATE TABLE + indexes, whole. The worker's test harnesses
                      read this; import.sh does not — applying it would DROP all
                      thirty-four tables and the load rewrites only what moved.
    ddl/<table>.sql   the same DDL, one table at a time, which is what the import
                      applies in front of that table's own data (ADR-0026)
    data/<table>.sql  batched INSERTs, one file per table
    rows/<table>.jsonl  per-row key + digest + rendered tuple, for the tables
                      whose key this run verified (no two different rows
                      share one) — what the row diff plans from (ADR-0026
                      phase 3). Never read by a reload.
    diff-tables.txt   which tables have a rows/ file, i.e. may be diffed
    d1diff.py         the row diff itself, stdlib-only, run by import.sh
    vectors.f32       row-major float32, atom vectors then note vectors
    vectors.json      index sidecar — row i of the blob is rows[i]
    exposure.json     publicity per served zone (ADR-0019), resolved by `publish`
    surface.json      the tools this instance offers (ADR-0020), likewise resolved
    MANIFEST.json     counts, dim, byte sizes
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from array import array
from pathlib import Path

import duckdb

from .. import config

# The per-row digest column. Every published table carries it, and the import
# reads its sum back to decide whether a table needs writing at all (ADR-0026).
# Costs nothing at the meter: a column is not an index, and D1 bills index
# entries, not columns.
ROW_HASH = "row_hash"

# parquet type -> SQLite affinity. The projection only ever contains these.
_TYPE_MAP = {
    "VARCHAR": "TEXT",
    "BIGINT": "INTEGER",
    "INTEGER": "INTEGER",
    "BOOLEAN": "INTEGER",   # SQLite has no bool; 0/1
    "DOUBLE": "REAL",
    "FLOAT": "REAL",
}

# Indexes matching how the fixed tool set actually queries.
_INDEXES = {
    "t1_notes": ["origin_ref", "folder"],
    # `neighbors` walks the graph one frontier at a time with `src IN (…)` and
    # `dst IN (…)`, so both ends are lookups (ADR-0032). Small tables.
    "t1_link": ["src", "dst"],
    "t2_link": ["src", "dst"],
    "t2_atom": ["origin_ref"],
    # No index, deliberately. Seven query sites read t0_music and not one can
    # do a LOOKUP through an index on `artist`: `music` wraps it in lower() and
    # matches with a leading %, `releases` and `collection` group on
    # lower(artist), `around_the_time` and the relevance window filter on
    # `created` first, and `consumption` and `medium` never name the column. At
    # most it lets a GROUP BY read in index order instead of sorting — inside a
    # scan of all 41,294 rows that those queries do anyway, and which `music`
    # then re-sorts by plays.
    #
    # It is not free. D1 bills a row written per index entry, so this one costs
    # 41,294 writes on every full import — a third of the whole daily free
    # budget, spent on a sort. See ADR-0026, which is about the rewrite itself.
    "t0_music": [],
    # The per-day rollup of t0_music (see `_emit_music_day`). Indexed, unlike the
    # stream itself, because every query against it is a range on `day` and the
    # index is what turns "a month" into thirty rows read instead of a thousand.
    # It is ~1,100 rows, so the index costs ~1,100 writes on the nights the
    # stream moves — against the 44,000 reads per call it exists to remove.
    "t0_music_day": ["day"],
    # No index here either, for the same meter. `albums` does join on equality
    # (the keys are stored pre-folded), but against a 3,782-row table SQLite
    # builds a transient automatic index for that join per query at no billed
    # cost, while a stored one is ~3,800 more writes on every import of it.
    "t0_music_tag": [],
    # `saves` resolves meaning-search hits by id (`WHERE id IN (...)`). Without
    # an index that is a 2,500-row scan per call; with it, one seek per hit.
    "t0_raindrop": ["id"],
    "t0_album_pool": [],   # same reasoning: a few thousand rows, auto-indexed per join
    "t1_open_thread": [],
    # Every project tool filters or groups by repo first, and the commit table is
    # the only one big enough for that to matter.
    "t1_project": ["slug", "status"],
    "t1_project_commit": ["repo"],
    "t1_project_doc": ["repo"],
    "t1_project_open": ["repo"],
}

# D1 rejects an overlong statement with SQLITE_TOOBIG, and row width varies by
# three orders of magnitude across these tables (a scrobble vs a note body), so
# batching by ROW COUNT overflows on the wide ones. Batch by bytes instead.
_MAX_STATEMENT_BYTES = 40_000

# Byte-batching cannot help a row that is ITSELF over D1's ~100KB statement cap:
# it goes out alone and is still too long. Notes bodies are uncapped (a Notion
# page can be any length), and the 2026-11-25 nightly died on one with
# SQLITE_TOOBIG. Such a row is inserted with each long text cell cut to its first
# chunk, and the rest of each cell is appended by UPDATEs of one chunk apiece.
# 10,000 characters is at most ~40KB rendered even if every one is a 4-byte
# character, and at most ~20KB more if every one is a doubled quote.
_CELL_CHUNK = 10_000


# Characters that make a statement unloadable rather than merely ugly. A NUL
# inside a string literal is the one that matters: D1 accepted such a batch,
# reported success, and left the table empty — the publish looked green and the
# surface served nothing. Doubling the quote handles apostrophes; nothing
# handles a NUL, so it must not get this far.
_UNLOADABLE = {"\x00"}


class BinaryValue(ValueError):
    """A value that cannot survive the trip to D1, caught before it is written."""


def _sql_literal(v) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, (int, float)):
        return repr(v)
    text = str(v)
    bad = _UNLOADABLE & set(text)
    if bad:
        # Loud, and with enough of the value to recognise. A NUL here means a
        # loader read something that is not text — an AppleDouble sidecar, a
        # binary file that matched a glob — and the honest response is to stop
        # rather than to publish a row that will vanish without a word.
        raise BinaryValue(
            f"value contains {len(bad)} unloadable byte(s) and would be dropped "
            f"by D1 in silence: {text[:80]!r}")
    return "'" + text.replace("'", "''") + "'"


def _shape_hash(ddl: str) -> str:
    """A short fingerprint of a table's SHAPE — its columns, their affinities and
    its indexes — taken from the DDL that declares all three.

    It exists because a sum over rows cannot see any of that, and phase 2 skips a
    table whose digest matches. Two changes would otherwise never reach a skipped
    table. An index added to or removed from `_INDEXES` is the first, and it is
    not hypothetical: a74d25d removed the `t0_music` artist index and bought the
    headroom this work spends, and nothing in a row digest would have carried it
    to a table that skipped. A column change on a table that happens to be empty
    is the second.

    So the fingerprint is folded into every row's hash below. A shape change
    becomes a digest change, and a digest change is already a reload. The empty
    case cannot be fixed that way — no rows, no hashes — so the import handles it
    directly: it never skips a table the bundle says has no rows, which costs
    nothing because an empty table's reload writes nothing.
    """
    return hashlib.sha1(ddl.encode()).hexdigest()[:12]


def _row_hash(shape: str, rendered: str) -> int:
    """A 31-bit digest of one row, from the literals about to be written.

    Hashing the RENDERED tuple rather than the parquet values is deliberate: it
    digests exactly what D1 will hold, so a difference in what arrives is a
    difference in the hash, and a re-publish of unchanged data produces the same
    number on any machine (Python's `hash()` is salted per process and cannot).

    31 bits, not 64, so `sum(row_hash)` stays exact in SQLite's int64 no matter
    how big a table gets: 41,294 scrobbles x 2^31 is 2^46, and ten million rows
    would still be 2^54.

    `shape` is the table's DDL fingerprint, mixed in so that the sum answers
    "are the right rows here, in the right table" and not merely "are the right
    rows here". See `_shape_hash` for why that has to be one question.
    """
    return int(hashlib.sha1(f"{shape}\x1f{rendered}".encode()).hexdigest()[:8],
               16) & 0x7FFFFFFF


def _oversized_row(table, header, names, row, h) -> list[str]:
    """One INSERT with long text cells cut to a chunk, then one UPDATE per
    further chunk. Each UPDATE is pinned to the row by its hash AND the cell's
    current length, so it lands once on the row it was meant for: identical
    duplicate rows (same hash) are each extended by every statement exactly once
    and so finish identical and whole, and an unrelated row that happens to share
    the 31-bit hash is not touched because its cell is not that length."""
    head = list(row)
    tails: list[tuple[str, str, int]] = []  # (column, rest, length after head)
    for i, v in enumerate(row):
        if isinstance(v, str) and len(v) > _CELL_CHUNK:
            head[i] = v[:_CELL_CHUNK]
            tails.append((names[i], v[_CELL_CHUNK:], _CELL_CHUNK))
    body = ", ".join(_sql_literal(v) for v in head)
    out = [header + f"({body}, {h});"]
    for col, rest, have in tails:
        for at in range(0, len(rest), _CELL_CHUNK):
            piece = rest[at:at + _CELL_CHUNK]
            out.append(
                f'UPDATE "{table}" SET "{col}" = "{col}" || {_sql_literal(piece)} '
                f'WHERE "{ROW_HASH}" = {h} AND length("{col}") = {have + at};')
    return out


# What the row diff keys a table on (ADR-0026 §1, phase 3). Every table that
# carries the envelope keys on (id, origin_ref); these two do not.
#
# `t0_music` because its id hashes the PAYLOAD — artist/album/track — so every
# repeat play of one track shares (id, origin_ref), 33,300 of 42,930 rows on the
# 2026-11-24 bundle. The play time lives in the envelope as `created`, and with
# it in the key the 42,930 rows have 42,906 distinct keys. The other 24 are
# scrobbles logged twice in the same minute: whole-row copies, which the diff
# treats as interchangeable (see the repeat check in `_emit_table`).
#
# `t0_music_day` because it is derived at publish time and has no id at all. Its
# `day` is unique by construction (`_music_day_rows` groups on it).
_DIFF_KEY = {
    "t0_music": ("id", "origin_ref", "created"),
    "t0_music_day": ("day",),
}
_DEFAULT_DIFF_KEY = ("id", "origin_ref")


def _key_value(v):
    """A key cell as D1 will hand it back in JSON: what `_sql_literal` renders,
    before it is rendered. The row diff matches the bundle's keys against D1's,
    so the two sides have to agree on what a value IS — a bool is stored as 0/1,
    a date as its text."""
    if v is None or isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    if isinstance(v, bool):
        return int(v)
    return str(v)


def _emit_table(con, parquet, table, out_dir, ddl_dir=None, *,
                source: str | None = None, rows_dir=None) -> tuple[str, dict]:
    # `source` is a DuckDB relation to read INSTEAD of the parquet — how a table
    # derived at publish time (`_emit_music_day`) goes through exactly the same
    # DDL, digest and batching as everything else rather than a second writer.
    src = source or f"read_parquet('{parquet}')"
    cols = con.execute(f"DESCRIBE SELECT * FROM {src}").fetchall()
    names = [c[0] for c in cols]
    if ROW_HASH in names:
        # Fail rather than emit two columns of one name. No loader writes this
        # today, and the envelope cannot (payload keys that collide with it are
        # renamed p_*), so reaching here means a zone invented the name and the
        # digest would silently stop being a digest of the row.
        raise SystemExit(
            f"publish-cf: {table} already has a `{ROW_HASH}` column — rename it "
            "or the load digest cannot be trusted")
    ddl_cols = ", ".join(
        f'"{n}" {_TYPE_MAP.get(t.upper(), "TEXT")}' for n, t, *_ in cols
    ) + f', "{ROW_HASH}" INTEGER'
    # DROP then CREATE, not CREATE IF NOT EXISTS. The bundle is authoritative
    # over D1 (ADR-0005), and that has to cover shape as well as rows: with IF
    # NOT EXISTS an existing table keeps its old columns forever, so adding
    # first_seen to T0 made every insert fail with "no column named first_seen"
    # against a database that reported itself healthy. Dropping costs nothing —
    # each data file re-inserts the table in full.
    ddl = [f'DROP TABLE IF EXISTS "{table}";', f'CREATE TABLE "{table}" ({ddl_cols});']
    n_indexes = 0
    for c in _INDEXES.get(table, []):
        if c in names:
            n_indexes += 1
            ddl.append(
                f'CREATE INDEX IF NOT EXISTS "idx_{table}_{c}" ON "{table}" ("{c}");'
            )

    # The shape, as one short string. Every row's hash carries it, so a column
    # or index change on this table makes its digest differ from whatever D1
    # holds — which is how a load that SKIPS matching tables still applies a
    # shape change. See `_shape_hash`.
    ddl_text = "\n".join(ddl)
    shape = _shape_hash(ddl_text)

    # The same DDL again, as its own file. `schema.sql` stays whole because the
    # worker's test harnesses load it (`worker/test/harness.mjs`) and because a
    # full reload wants one file; the import needs it PER TABLE so it can
    # re-create the three tables that changed without dropping the thirty-one
    # that did not.
    if ddl_dir is not None:
        (ddl_dir / f"{table}.sql").write_text(ddl_text + "\n", encoding="utf-8")

    rows = con.execute(f"SELECT * FROM {src}").fetchall()
    collist = ", ".join(f'"{n}"' for n in names) + f', "{ROW_HASH}"'
    header = f'INSERT INTO "{table}" ({collist}) VALUES\n'
    lines = [f'DELETE FROM "{table}";']  # re-import is idempotent

    # The key the row diff uses, checked rather than assumed (ADR-0026 §1). Since
    # phase 3 it decides something: a table whose key holds in THIS bundle ships
    # a per-row sidecar and may be diffed; any other table keeps phase 2's
    # skip-or-reload. "Holds" means no two DIFFERENT rows share a key. Two
    # identical rows may — they have one digest, so the diff's multiset match
    # (d1diff.plan) keeps as many copies as the bundle has and cannot confuse
    # them. A key shared by rows that differ is what would let a 31-bit digest
    # collision inside one key pass for a kept row, so it disqualifies the table.
    key_cols = _DIFF_KEY.get(table, _DEFAULT_DIFF_KEY)
    key_at = [names.index(c) for c in key_cols if c in names]
    first_hash: dict[tuple, int] = {}
    duplicate_keys = 0   # rows whose key another, DIFFERENT row already has
    repeated_rows = 0    # rows that are a whole copy of an earlier one
    # One record per row for the diff: its key, its digest, and the exact tuple
    # the reload would insert, so a diffed row is the reloaded row byte for byte.
    # Collected only where the full key exists; written only if it holds.
    keyed = len(key_at) == len(key_cols)
    side: list[str] = []

    def _check_key(r, h):
        nonlocal duplicate_keys, repeated_rows
        if not key_at:
            return
        k = tuple(r[i] for i in key_at)
        was = first_hash.get(k)
        if was is None:
            first_hash[k] = h
        elif was == h:
            repeated_rows += 1
        else:
            duplicate_keys += 1

    digest = 0
    batch: list[str] = []
    size = len(header)
    for r in rows:
        # The hash covers the row's own values and not itself, so it is stable
        # under re-publish. The rendered text is reused for both, never rebuilt.
        body = ", ".join(_sql_literal(v) for v in r)
        h = _row_hash(shape, body)
        digest += h
        tup = f"({body}, {h})"
        if len(tup.encode("utf-8")) > _MAX_STATEMENT_BYTES:
            # Flush what is queued so the oversized row's INSERT precedes its
            # UPDATEs, then emit the row in pieces. The hash was taken over the
            # WHOLE row above, so the digest D1 reports still matches.
            if batch:
                lines.append(header + ",\n".join(batch) + ";")
                batch, size = [], len(header)
            pieces = _oversized_row(table, header, names, r, h)
            lines.extend(pieces)
            if keyed:
                side.append(json.dumps(
                    {"k": [_key_value(r[i]) for i in key_at], "h": h,
                     "stmts": pieces}, ensure_ascii=False))
            _check_key(r, h)
            continue
        _check_key(r, h)
        if keyed:
            side.append(json.dumps(
                {"k": [_key_value(r[i]) for i in key_at], "h": h, "v": tup},
                ensure_ascii=False))
        # +2 for the ",\n" joiner; flush before crossing the limit, and never
        # emit an empty batch when a single row is itself oversized.
        if batch and size + len(tup) + 2 > _MAX_STATEMENT_BYTES:
            lines.append(header + ",\n".join(batch) + ";")
            batch, size = [], len(header)
        batch.append(tup)
        size += len(tup) + 2
    if batch:
        lines.append(header + ",\n".join(batch) + ";")

    (out_dir / f"{table}.sql").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Diff-eligible only on evidence from this run's own rows: every key column
    # present, no two different rows sharing a key, and something to diff.
    # Everything else — a table missing a key column, a key that turns out not to
    # hold, an empty table — keeps phase 2's skip-or-reload.
    diff = keyed and duplicate_keys == 0 and len(rows) > 0
    if diff and rows_dir is not None:
        rows_dir.mkdir(parents=True, exist_ok=True)
        head = json.dumps({
            "table": table,
            "key": [names[i] for i in key_at],
            "row_hash": ROW_HASH,
            "rows": len(rows),
            "digest": digest,
            "shape": shape,
            "indexes": n_indexes,
            "insert_header": header,
            "max_bytes": _MAX_STATEMENT_BYTES,
        }, ensure_ascii=False)
        (rows_dir / f"{table}.jsonl").write_text(
            head + "\n" + "\n".join(side) + "\n", encoding="utf-8")
    return ddl_text, {
        "rows": len(rows),
        "digest": digest,
        "shape": shape,
        "key": [names[i] for i in key_at],
        "duplicate_keys": duplicate_keys,
        "repeated_rows": repeated_rows,
        "diff": diff and rows_dir is not None,
    }


# The scrobble stream, rolled up per day, emitted beside it.
#
# Every aggregate the read surface takes over t0_music used to be a scan of the
# whole stream: `consumption` and `medium` for a count and a last date,
# `around_the_time` for how many artists and plays a window held, and its top
# five. 44,005 rows read per statement, and on 2026-11-24 those statements alone
# spent over a million of D1's five-million-row daily budget — with the nightly's
# guard behind them, the account hit the limit and the nightly could not publish.
#
# One row per day: `plays` is every scrobble that day, and `artists` is a JSON
# array of `[artist, plays]` pairs. A range of days then answers all three
# questions EXACTLY — distinct artists across the range via json_each, which D1
# does not bill as rows read — while reading only the days in it (`day` is
# indexed). Bucketed coarser, a month could not answer an arbitrary window
# exactly; finer, one row per (day, artist) is 27k rows, which is the write bill
# the load was rebuilt to avoid (ADR-0026).
#
# Derived, so it follows its source and nothing else: emitted exactly when
# t0_music is, from the same parquet, in the same bundle. Its exposure is the
# stream's — the worker declares `reads: t0_music` for every tool that touches
# it — and it re-decides no policy: everything in it is a count of rows the
# bundle already carries.
#
# `day` is `substr(created, 1, 10)`, the same expression the tools filtered the
# stream with, so a window on one is a window on the other. A scrobble with no
# `created` lands in the NULL day: counted in the total, in no window, and never
# the last date — exactly what the old scans did with it.
MUSIC_DAY = "t0_music_day"


def _music_day_rows(con, parquet) -> list[tuple]:
    names = {c[0] for c in con.execute(
        f"DESCRIBE SELECT * FROM read_parquet('{parquet}')").fetchall()}
    # An empty zone publishes an envelope-only parquet (see publish.run), which
    # may carry no `artist`. No scrobbles is no days, not an error.
    if not {"created", "artist"} <= names:
        return []
    # CAST so the day is the text D1 holds: `_sql_literal` renders the stream's
    # `created` with str(), and the tools take substr(…, 1, 10) of THAT.
    grouped = con.execute(f"""
        SELECT substr(CAST(created AS VARCHAR), 1, 10) AS day, artist, count(*) AS n
        FROM read_parquet('{parquet}')
        GROUP BY ALL
    """).fetchall()
    days: dict = {}
    for day, artist, n in grouped:
        days.setdefault(day, []).append((artist, int(n)))
    out = []
    # Sorted, both the days and the pairs inside them, so an unchanged stream
    # renders byte-identical JSON and the table's digest lets the load skip it.
    for day in sorted(days, key=lambda d: (d is not None, d or "")):
        pairs = sorted(days[day], key=lambda p: (p[0] is not None, p[0] or ""))
        out.append((day, sum(n for _, n in pairs),
                    json.dumps([[a, n] for a, n in pairs], ensure_ascii=False,
                               separators=(",", ":"))))
    return out


def _emit_music_day(con, parquet, out_dir, ddl_dir=None, rows_dir=None) -> tuple[str, dict]:
    con.execute("CREATE OR REPLACE TEMP TABLE _music_day "
                "(day VARCHAR, plays BIGINT, artists VARCHAR)")
    rows = _music_day_rows(con, parquet)
    if rows:
        con.executemany("INSERT INTO _music_day VALUES (?, ?, ?)", rows)
    return _emit_table(con, None, MUSIC_DAY, out_dir, ddl_dir=ddl_dir,
                       source="_music_day", rows_dir=rows_dir)


# Every vector kind the blob is made of. `vectors.f32` is ONE artifact — the
# Worker loads it whole and indexes into it — so it cannot be built a piece at a
# time, and a run that holds only some of these cannot produce a valid one.
VEC_KINDS = ("t2_atom_vec", "t2_note_vec", "t2_post_vec")


def _emit_vectors(con, out, *, partial: bool) -> dict:
    """One flat float32 blob plus a sidecar whose row i is blob row i.

    `partial` changes what a MISSING kind means, and the difference matters
    enough to be the reason this argument exists.

    On a full run, missing means "not built yet" — a zone can be added to the
    manifest and reach D1 before its vectors exist — and skipping costs recall
    on one kind while a crash costs the whole nightly.

    On a scoped run it may instead mean "this lane did not rebuild it", and
    skipping then does something far worse than cost recall: it writes a blob
    with that kind absent, which the instance uploads over a complete one. A
    notes lane would delete post search from the surface and report success.
    A scoped run therefore emits vectors only when it holds every kind, and
    says so in the manifest either way so the upload can be conditional rather
    than hopeful.
    """
    blob = array("f")
    index: list[dict] = []
    dim = None
    missing: list[str] = []

    for kind, parquet, join in (
        ("atom", config.SERVE / "t2_atom_vec.parquet", config.SERVE / "t2_atom.parquet"),
        ("note", config.SERVE / "t2_note_vec.parquet", config.SERVE / "t1_notes.parquet"),
        ("post", config.SERVE / "t2_post_vec.parquet", config.SERVE / "t1_post.parquet"),
    ):
        # A zone can be added to the manifest and reach D1 before its vectors
        # exist (t2 rebuilds on a different pass). Skip rather than die: a
        # missing vector table costs recall on one kind, a crash costs the
        # whole nightly.
        if not parquet.exists() or not join.exists():
            print(f"  R2  {kind}_vec: no parquet yet \u2014 skipping")
            missing.append(f"t2_{kind}_vec")
            continue
        # carry enough metadata to render a hit without a second round trip
        label = "text" if kind == "atom" else "title"
        # The join side must be deduped by id BEFORE joining. `t1_notes.id` is
        # not unique — the vault holds 742 versioned copies of one note and 732
        # of another, all sharing a frontmatter id — so a naive LEFT JOIN
        # amplifies 3,064 note vectors into 1,087,978 rows, each carrying 384
        # floats. any_value is safe here precisely because the colliding rows
        # are versions of the same note.
        n_in = con.execute(f"SELECT count(*) FROM read_parquet('{parquet}')").fetchone()[0]
        # A Chat digest note's `link` is the claude.ai chat it came from. It
        # rides in the sidecar so `notes_on`'s list view can hand it back with
        # no D1 read; absent on older bundles and on every other kind.
        cols = {c for (c, *_) in con.execute(
            f"DESCRIBE SELECT * FROM read_parquet('{join}')").fetchall()}
        link = "any_value(link)" if "link" in cols else "''"
        # The Notion page behind a note or an atom, so a hit can be opened where
        # the note lives. A note carries it; an atom inherits its note's, by the
        # origin_ref they share. Absent on older bundles and on posts.
        notes_pq = config.SERVE / "t1_notes.parquet"
        has_nid = kind in ("note", "atom") and notes_pq.exists() and "notion_id" in {
            c for (c, *_) in con.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{notes_pq}')").fetchall()}
        nid_join = (f"""LEFT JOIN (SELECT origin_ref, max(notion_id) AS notion_id
                                   FROM read_parquet('{notes_pq}') GROUP BY origin_ref) n
                        ON n.origin_ref = j.origin_ref""" if has_nid else "")
        nid = "n.notion_id" if has_nid else "''"
        # Whether the note behind a hit grounds. A note that does not — a Mixed
        # page, or one carrying [!claude] blocks (ADR-0036) — is listed and
        # findable, but its body is not the owner's words, so the read surface
        # must never quote it as theirs. Its verified spans (the atoms cut from
        # it) still are. Marked only where false, on notes and on the atoms of
        # such a note; absent on older bundles, where every served note grounded.
        has_g = has_nid and "grounds" in {
            c for (c, *_) in con.execute(
                f"DESCRIBE SELECT * FROM read_parquet('{notes_pq}')").fetchall()}
        g_join = (f"""LEFT JOIN (SELECT origin_ref, bool_or(grounds) AS g
                                 FROM read_parquet('{notes_pq}') GROUP BY origin_ref) g
                      ON g.origin_ref = j.origin_ref""" if has_g else "")
        g = "COALESCE(g.g, TRUE)" if has_g else "TRUE"
        rows = con.execute(f"""
            WITH j AS (
                SELECT id,
                       any_value("{label}")   AS label,
                       any_value(origin_ref)  AS origin_ref,
                       {link}                 AS link
                FROM read_parquet('{join}')
                GROUP BY id
            )
            SELECT v.id, COALESCE(j.label, ''), COALESCE(j.origin_ref, ''),
                   COALESCE(j.link, ''), COALESCE({nid}, ''), {g}, v.vec
            FROM read_parquet('{parquet}') v
            LEFT JOIN j ON j.id = v.id
            {nid_join}
            {g_join}
        """).fetchall()
        if len(rows) != n_in:
            raise SystemExit(
                f"publish-cf: {kind} join changed row count {n_in} -> {len(rows)}. "
                "A non-unique join key would corrupt the vector blob; refusing."
            )
        for vid, label_val, ref, link_val, nid_val, grounds_val, vec in rows:
            if dim is None:
                dim = len(vec)
            elif len(vec) != dim:
                raise SystemExit(f"publish-cf: ragged vector dim {len(vec)} != {dim}")
            blob.extend(vec)
            index.append({
                "kind": kind,
                "id": vid,
                "ref": ref,
                "label": (label_val or "")[:180],
                # Only when there is one: ~3,000 empty strings would be bytes
                # every cold isolate parses for nothing.
                **({"link": link_val} if link_val else {}),
                **({"notion_id": nid_val} if nid_val else {}),
                **({"note_grounds": False} if not grounds_val else {}),
            })

    if partial and missing:
        # No file, deliberately. An incomplete blob on disk is something a
        # workflow uploads; an absent one is something it has to notice.
        print(f"  R2  vectors: NOT WRITTEN — this scoped run holds no "
              f"{', '.join(missing)}, and the blob is all-or-nothing. "
              "Uploading it would delete those vectors from the surface.")
        return {"complete": False, "missing": missing, "count": 0, "dim": dim, "bytes": 0}

    if sys.byteorder != "little":
        blob.byteswap()  # the Worker reads little-endian Float32Array
    (out / "vectors.f32").write_bytes(blob.tobytes())
    (out / "vectors.json").write_text(
        json.dumps({"dim": dim, "count": len(index), "normalized": True, "rows": index}),
        encoding="utf-8",
    )
    return {"complete": True, "count": len(index), "dim": dim, "bytes": len(blob) * 4}



def _emit_save_vectors(con, out, *, partial: bool) -> dict:
    """`saves.f32` + `saves.json`: the Raindrop index, apart from `vectors.f32`.

    Apart for two reasons. These are other people's pages, and `whats_relevant`
    ranks the owner's writing from the main blob — a bookmark outranking their
    own note would answer "what have I thought" with something they only saved.
    And the main blob is all-or-nothing on scoped runs, so joining it would make
    the notes lane (which never loads Raindrop) unable to publish vectors at all.

    Written on full runs only. A scoped run did not rebuild the saves, and the
    instance uploads these files only when they exist, so the copy in R2 stands.
    """
    vec = config.SERVE / "t2_save_vec.parquet"
    join = config.SERVE / "t0_raindrop.parquet"
    if partial or not vec.exists() or not join.exists():
        return {"written": False, "count": 0}
    n_in = con.execute(f"SELECT count(*) FROM read_parquet('{vec}')").fetchone()[0]
    rows = con.execute(f"""
        WITH j AS (SELECT id, any_value(title) AS title FROM read_parquet('{join}') GROUP BY id)
        SELECT v.id, COALESCE(j.title, ''), v.vec
        FROM read_parquet('{vec}') v JOIN j ON j.id = v.id
        ORDER BY v.id
    """).fetchall()
    if not rows:
        return {"written": False, "count": 0}
    if len(rows) > n_in:
        raise SystemExit(f"publish-cf: save join changed row count {n_in} -> {len(rows)}; refusing")
    blob = array("f")
    index = []
    dim = len(rows[0][2])
    for vid, title, v in rows:
        if len(v) != dim:
            raise SystemExit(f"publish-cf: ragged save vector dim {len(v)} != {dim}")
        blob.extend(v)
        index.append({"kind": "save", "id": vid, "label": (title or "")[:180]})
    if sys.byteorder != "little":
        blob.byteswap()
    (out / "saves.f32").write_bytes(blob.tobytes())
    (out / "saves.json").write_text(
        json.dumps({"dim": dim, "count": len(index), "normalized": True, "rows": index}),
        encoding="utf-8")
    return {"written": True, "count": len(index), "dim": dim, "bytes": len(blob) * 4}


IMPORT_SH = r"""#!/bin/sh
# Load this bundle into D1, making the database MATCH it exactly.
#
# Usage: [WRANGLER="npx wrangler"] [EXO_D1_LOAD=diff|skip|full] ./import.sh <d1-database-name>
#
# It asks D1 what it already holds, leaves the tables that match alone (ADR-0026
# phase 2), and for a table that differs writes only the rows that moved where it
# can (phase 3) — rewriting the table whole where it cannot. Two rollbacks, each
# one environment variable and no deploy:
#   EXO_D1_LOAD=skip  phase 2 only: a table that differs is rewritten whole
#   EXO_D1_LOAD=full  ask nothing, rewrite everything
#
# A full bundle reconciles first: any table in D1 not in served-tables.txt is
# dropped. A partial one drops nothing — see bundle-scope.txt.
# That is what makes tightening the manifest actually tighten (ADR-0005) — a zone
# flipped to `hold` stops being emitted, and without this its table would sit in
# D1 with every row intact while the manifest claimed it held.
#
# D1 keeps its own bookkeeping in the same database; sqlite_*, _cf_*, d1_* are
# protected, as is wh_* (the worker's own audit log), or the first import would
# delete the only record of who called what.
set -eu
DB="${1:?usage: import.sh <d1-database-name>}"
HERE="$(cd "$(dirname "$0")" && pwd)"
WRANGLER="${WRANGLER:-wrangler}"

command -v ${WRANGLER%% *} >/dev/null 2>&1 || {
  echo "import.sh: '${WRANGLER%% *}' not found. Try: WRANGLER='npx wrangler' $0 $DB" >&2
  exit 127
}

# Which kind of bundle this is. Refuse on anything unrecognised: the answer
# decides whether this run may DELETE tables, and a default either way is wrong.
# Defaulting to full would let a lane's bundle wipe every zone it did not carry;
# defaulting to partial would quietly stop the manifest from being able to
# revoke a zone, which is the failure the reconcile was built for.
SCOPE="$(cat "$HERE/bundle-scope.txt" 2>/dev/null || true)"
case "$SCOPE" in
  full|partial) ;;
  *) echo "import.sh: bundle-scope.txt says '${SCOPE:-<missing>}' — refusing." >&2
     echo "  A bundle must state whether it is 'full' or 'partial'; that is what" >&2
     echo "  decides whether tables absent from it get dropped." >&2
     exit 1 ;;
esac

LIVE="$(mktemp)"
PRESENT="$(mktemp)"
PROBE="$(mktemp)"
RELOAD="$(mktemp)"
ACTUAL=""; MISMATCH=""; REPAIR="$(mktemp)"
# Per-run, never the bundle directory: a diff planned against yesterday's D1 and
# left lying in the bundle must not be found by a re-run.
DIFFDIR="$(mktemp -d)"
trap 'rm -f "$LIVE" "$PRESENT" "$PROBE" "$RELOAD" "$REPAIR" "$ACTUAL" "$MISMATCH"; rm -rf "${DIFFDIR:?}"' EXIT

# ── what D1 already matches ────────────────────────────────────────────────────
# The load's entire cost is re-inserting rows that did not move. On 2026-09-01 a
# nightly wrote 128,275 rows to change about sixty, against a free budget of
# 100,000 a day. So before writing anything, ask D1 what it holds and leave the
# tables that already agree alone (ADR-0026 phase 2).
#
# A table that matches is not touched. A table that differs is either rewritten
# exactly as it always was — DROP, CREATE, DELETE, INSERT, the same files byte for
# byte — or, since phase 3, DIFFED: d1diff.py reads its keys and digests, and
# only the rows the bundle does not carry are deleted and only the rows D1 does
# not hold are inserted. On 2026-12-01 three notes fires and the nightly wrote
# ~175,000 rows against a 100,000 budget, because `t2_atom` and `t1_notes` move on
# nearly every fire and each move cost the whole table.
#
# The revocation guarantee does not move either way. A held row changes its
# table's digest, so the table stops matching; a reload rewrites it without the
# row, and a diff deletes it because the bundle does not carry it. The read-back
# at the end is the proof in both cases, and a diffed table that fails it is
# rewritten whole.
#
# It reads BEFORE it writes, and that is not a preference. D1 reads back stale
# for seconds after a bulk load — on 2026-08-19 six tables verified as EMPTY and
# five had been full the whole time — so a read taken between two writes cannot
# be trusted to decide anything. This one is taken before the run has written a
# single byte, including before the reconcile's DROPs.
LOAD="${EXO_D1_LOAD:-diff}"
case "$LOAD" in
  diff|skip|full) ;;
  *) echo "import.sh: EXO_D1_LOAD='$LOAD' is not 'diff', 'skip' or 'full' — refusing." >&2
     exit 1 ;;
esac

echo "== asking $DB what it already matches =="
SKIPPED=0
PROBED=no
# Ask only about tables D1 actually has. A scalar subquery over a table that does
# not exist fails the WHOLE query, so probing with verify.sql as-is meant one new
# zone forced every table to reload: on 2026-09-28 the first night t0_film_offer
# was published, "no such table" rewrote 88,479 rows to add one. A table missing
# from D1 is simply one that moved — it comes back from this probe with no
# answer, and the loop below reloads it as "absent".
if [ "$LOAD" = "full" ]; then
  echo "  EXO_D1_LOAD=full — rewriting every table without asking"
elif ! $WRANGLER d1 execute "$DB" --remote --json \
       --command "SELECT name FROM sqlite_master WHERE type='table'" > "$LIVE" 2>&1; then
  # Fail closed. An unreadable base is not a matching base, so every table
  # reloads and the run costs what it always did.
  echo "  could not read the current state — rewriting every table. wrangler said:"
  sed 's/^/    /' "$LIVE"
else
  sed -n 's/.*"name" *: *"\([^"]*\)".*/\1/p' "$LIVE" > "$PRESENT"
  # probe-terms.txt is `table|<scalar subquery> AS "table"`, one per line — the
  # same terms verify.sql is built from.
  TERMS=""
  while IFS= read -r line; do
    t=${line%%|*}
    grep -qxF "$t" "$PRESENT" || continue
    TERMS="${TERMS:+$TERMS,
}${line#*|}"
  done < "$HERE/probe-terms.txt"
  if [ -z "$TERMS" ]; then
    # A brand new database. Nothing to ask; every table is absent.
    : > "$PROBE"
    PROBED=yes
  elif $WRANGLER d1 execute "$DB" --remote --json \
         --command "SELECT
$TERMS;" > "$PROBE" 2>&1; then
    PROBED=yes
  else
    # Still fail closed: a table that exists but cannot answer (an old shape
    # with no row hash, say) is not evidence that anything matches.
    echo "  could not read the current state — rewriting every table. wrangler said:"
    sed 's/^/    /' "$PROBE"
  fi
fi

: > "$RELOAD"

# The row diff needs a probe to stand on, a table list, and a Python to run it.
# Missing any of them is not an error — it is phase 2, which rewrites a changed
# table whole and costs what it always did.
PY="${EXO_D1_PYTHON:-python3}"
DIFF_OK=no
DIFFED=0; DIFF_INS=0; DIFF_DEL=0
if [ "$LOAD" = "diff" ] && [ "$PROBED" = yes ] && [ -s "$HERE/diff-tables.txt" ]; then
  if [ -f "$HERE/d1diff.py" ] && command -v "$PY" >/dev/null 2>&1; then
    DIFF_OK=yes
  else
    echo "  no $PY (or no d1diff.py) here — a table that changed is rewritten whole"
  fi
fi

# expected-counts.txt is `table|rows|digest`; the probe returns
# "<table>": "<rows>|<digest>". Same two files the verify step reads, asked
# before the load instead of after it.
while IFS="|" read -r t want_n want_h; do
  [ -n "$t" ] || continue
  note=""
  # A table the bundle says is EMPTY is never skipped. Its digest is 0 whatever
  # shape it has, so a column or index change on an empty table would otherwise
  # survive forever — the `first_seen` scar arriving from the other direction.
  # It costs nothing to be strict here: re-creating an empty table writes a
  # handful of rows (the whole 34-table DROP/CREATE pass bills 120).
  if [ "$PROBED" = yes ] && [ "$want_n" -gt 0 ]; then
    got=$(sed -n "s/.*\"$t\" *: *\"\([0-9|]*\)\".*/\1/p" "$PROBE" | head -1)
    got_n=${got%%|*}
    got_h=${got##*|}
    if [ -z "$got" ]; then
      why="absent"
    elif [ "$got_n" != "$want_n" ]; then
      why="has $got_n rows, bundle has $want_n"
    elif [ "$got_h" != "$want_h" ]; then
      # Same count, different content. The digest is the only thing that can see
      # this, and it also carries the table's SHAPE — so a changed column or a
      # changed index lands here too, and gets its DROP/CREATE.
      why="same row count, different content"
    else
      SKIPPED=$(( SKIPPED + 1 ))
      continue
    fi
    # Phase 3. Only for a table D1 has, the bundle verified keyable, and the
    # probe just measured — and the key read happens HERE, before the run has
    # written a byte, for the same stale-read reason the probe does. The helper
    # either writes a diff file or says why not; a crash is a "why not".
    if [ "$DIFF_OK" = yes ] && [ "$why" != absent ] \
       && grep -qxF "$t" "$HERE/diff-tables.txt"; then
      x="$DIFFDIR/$t.sql"
      if res=$("$PY" "$HERE/d1diff.py" "$DB" "$t" "$got_n" "$got_h" "$HERE" \
                 "$x" < /dev/null 2> "$DIFFDIR/$t.err"); then
        res=$(printf '%s\n' "$res" | tail -1)
      else
        res="full the diff helper failed"
      fi
      if [ -s "$DIFFDIR/$t.err" ]; then sed 's/^/    /' "$DIFFDIR/$t.err"; fi
      case "$res" in
        "diff "*)
          ins=$(echo "$res" | cut -d' ' -f2)
          del=$(echo "$res" | cut -d' ' -f3)
          kept=$(echo "$res" | cut -d' ' -f4)
          est=$(echo "$res" | cut -d' ' -f5)
          echo "  diff $t  ($why): +$ins -$del rows, $kept untouched (~$est D1 writes counting indexes)"
          DIFFED=$(( DIFFED + 1 ))
          DIFF_INS=$(( DIFF_INS + ins ))
          DIFF_DEL=$(( DIFF_DEL + del ))
          echo "$t" >> "$RELOAD"
          continue
          ;;
        *)
          # No diff file may survive a "full" verdict: its presence is what the
          # load and the read-back take to mean "this table was diffed".
          if [ -f "$x" ]; then mv -f "$x" "$x.discarded"; fi
          note=" — whole, not diffed: ${res#full }"
          ;;
      esac
    fi
    echo "  reload $t  ($why)$note"
  fi
  echo "$t" >> "$RELOAD"
done < "$HERE/expected-counts.txt"

# `|| true`: grep -c exits 1 on no match, and under `set -e` that ends the run.
TO_LOAD=$(grep -c . "$RELOAD" || true)
if [ "$SKIPPED" -gt 0 ]; then
  echo "  $SKIPPED table(s) already match this bundle — not writing them"
fi
if [ "$DIFFED" -gt 0 ]; then
  echo "  $DIFFED table(s) diffed row by row: +$DIFF_INS -$DIFF_DEL rows"
fi
if [ "$TO_LOAD" -eq 0 ]; then
  echo "  nothing to load: every served table already matches"
fi

if [ "$SCOPE" = "partial" ]; then
  # A scoped run recomputed some zones and knows nothing about the rest. Its
  # table list is not a claim that the others should not exist, so there is
  # nothing here to reconcile against and nothing may be dropped. Row-level
  # tightening still applies within the tables it does carry: every data file
  # opens with DELETE FROM.
  echo "== partial bundle: loading $(grep -c . "$HERE/bundle-tables.txt") table(s), dropping nothing =="
else
echo "== reconciling $DB against served-tables.txt =="
# Materialise the table list FIRST. Piping the query straight into the loop hides
# its exit status behind the pipeline, so a failing reconcile would fall through
# to loading data into a database that was never reconciled.
# Capture stdout AND stderr: wrangler reports some failures on stdout, so
# redirecting only stdout into $LIVE swallows the error message and leaves an
# exit code with no explanation.
if ! $WRANGLER d1 execute "$DB" --remote --json \
     --command "SELECT name FROM sqlite_master WHERE type='table'" > "$LIVE" 2>&1; then
  echo "import.sh: could not list tables in D1. wrangler said:" >&2
  cat "$LIVE" >&2
  exit 1
fi

sed -n 's/.*"name" *: *"\([^"]*\)".*/\1/p' "$LIVE" | while IFS= read -r t; do
  [ -n "$t" ] || continue
  case "$t" in
    sqlite_*|_cf_*|d1_*|wh_*) continue ;;
  esac
  if ! grep -qxF "$t" "$HERE/served-tables.txt"; then
    echo "  DROP $t  (not on the served list)"
    $WRANGLER d1 execute "$DB" --remote --command "DROP TABLE IF EXISTS \"$t\""
  fi
done
fi

# D1 runs a large --file import ASYNCHRONOUSLY and refuses a second one while the
# first is in flight ("Cannot start another import until that completes"). The
# first batched version submitted all of them back to back, so the early tables
# loaded and every later one was rejected — leaving production with 0 notes while
# every step reported success. Wait for the queue between batches.
#
# The wait is a shared wall-clock budget, not a per-batch retry count. A count
# punishes position: every batch waits out the import before it, so the last one
# queues behind all of them and is the first to run out of tries. t2_atom is
# always submitted last and emptied exactly that way — the load reported failure
# on the one table whose only fault was being at the back of the line.
#
# Shared rather than per-batch on purpose. Five batches each free to wait 15
# minutes can exceed the job's 30-minute timeout, and a timeout kills the runner
# with no error at all — trading a legible failure for a silent one. One budget
# for the whole load keeps the total bounded and lets a late batch spend whatever
# the earlier ones did not.
BUSY_BUDGET=${D1_BUSY_BUDGET:-1200}
DEADLINE=$(( $(date +%s) + BUSY_BUDGET ))
# Rows written by every call below, summed. Printed at the end; see apply_file.
WRITTEN=0
# One place that talks to D1, so the busy-queue handling and the budget are
# shared by the bulk load and by any repair that follows it.
apply_file() {
  waited=0
  until out=$($WRANGLER d1 execute "$DB" --remote --file "$1" 2>&1); do
    case "$out" in
      *"long-running import"*|*"Cannot start another import"*)
        now=$(date +%s)
        if [ "$now" -ge "$DEADLINE" ]; then
          echo "  FAILED: D1 still busy; the load spent its whole ${BUSY_BUDGET}s budget waiting" >&2
          echo "  Raise D1_BUSY_BUDGET, but check the job timeout covers it first." >&2
          echo "$out" | sed 's/^/      /' >&2
          exit 1
        fi
        waited=$((waited + 5))
        sleep 5
        ;;
      *)
        echo "$out" | sed 's/^/      /' >&2
        exit 1
        ;;
    esac
  done
  # Say what the queue cost. A load that succeeds after waiting 9 minutes and one
  # that succeeds instantly print the same line otherwise, so the run before the
  # one that finally fails looks exactly like a healthy one.
  # `if`, not `[ ... ] && echo`: under `set -e` a false test as the function's
  # last command makes the caller return non-zero and kills the import.
  if [ "$waited" -gt 0 ]; then
    echo "    (waited ${waited}s for the previous import to drain)"
  fi

  # The meter. D1 bills rows WRITTEN, wrangler reports them per call, and this
  # script threw that number away on success — so the cost of a load was only
  # ever knowable by arithmetic. It is a running total and never a gate: a
  # format change here must leave the import alone, hence the `|| true` and the
  # `+ 0`. `grep -o`, not `sed`, because a one-line JSON body would hide every
  # match but the last.
  n=$(printf '%s' "$out" | grep -o '"rows_written" *: *[0-9]*' 2>/dev/null \
      | grep -o '[0-9]*$' | awk '{s += $1} END {print s + 0}' || true)
  WRITTEN=$(( WRITTEN + ${n:-0} ))
}

echo "== loading $TO_LOAD table(s) =="
# Each table brings its own DDL. `schema.sql` is the whole bundle's schema in one
# file and applying it would DROP all thirty-four, which is exactly what a load
# that skips most of them must not do — so the DDL ships per table in ddl/ and
# each one is concatenated in front of its own data. schema.sql stays in the
# bundle for the worker's test harnesses (worker/test/harness.mjs) and as the
# readable record of the shape; the import no longer reads it.
#
# DDL immediately before its own INSERTs, rather than all the DDL first, and that
# is better than what it replaces: a batch that fails now leaves the tables it
# did not reach untouched, where a separate schema pass had already dropped every
# one of them.
#
# Batched, not one call per table. Each `wrangler d1 execute` spawns node and
# pays a full round trip, so 18 tables meant 18 startups against remote D1 —
# minutes of the deploy were process launches. Files are concatenated up to a
# size budget, keeping whole tables together so a failure is still attributable.
BATCH="$(mktemp)"
: > "$BATCH"
BUDGET=4000000
flush() {
  [ -s "$BATCH" ] || return 0
  echo "  applying batch ($(wc -c < "$BATCH" | tr -d ' ') bytes)"
  # `< /dev/null` because the caller's `while read` is reading $RELOAD on stdin
  # and wrangler would otherwise eat the rest of the table list.
  apply_file "$BATCH" < /dev/null
  : > "$BATCH"
}
while IFS= read -r t; do
  [ -n "$t" ] || continue
  d="$HERE/ddl/$t.sql"
  f="$HERE/data/$t.sql"
  [ -f "$d" ] && [ -f "$f" ] || {
    echo "import.sh: $t is in expected-counts.txt but its ddl/ or data/ file is" >&2
    echo "  missing from the bundle. That is a broken bundle, not a load to retry." >&2
    exit 1
  }
  # A diffed table brings its diff and NOT its DDL: the DDL opens with DROP
  # TABLE, which is the whole cost the diff exists to avoid.
  x="$DIFFDIR/$t.sql"
  if [ -f "$x" ]; then
    sz=$(wc -c < "$x" | tr -d " ")
  else
    sz=$(( $(wc -c < "$d" | tr -d " ") + $(wc -c < "$f" | tr -d " ") ))
  fi
  cur=$(wc -c < "$BATCH" | tr -d " ")
  if [ "$cur" -gt 0 ] && [ $((cur + sz)) -gt "$BUDGET" ]; then flush; fi
  if [ -f "$x" ]; then cat "$x" >> "$BATCH"; else cat "$d" "$f" >> "$BATCH"; fi
done < "$RELOAD"
flush
rm -f "$BATCH"

# == verify ==
# The load reporting success is not evidence that the rows arrived. On
# 2026-08-19 all five batches returned success, printed no error, and exited 0,
# while t0_chat_topic, t0_event and t0_film — three files that shared one batch —
# ended EMPTY in production. The next night's guard found them and repaired
# them, which means the surface served zero events for a day and every step was
# green the whole time.
#
# So the bundle ships the row count it expects for every table, and the import
# reads them back. This is deliberately a check on CONTENT rather than on exit
# status: whatever swallowed that batch, it did not announce itself, and the
# only durable defence against a silent write is to go and look.
echo "== verifying rows and digest =="
ACTUAL="$(mktemp)"
MISMATCH="$(mktemp)"
trap 'rm -f "$LIVE" "$PRESENT" "$PROBE" "$RELOAD" "$REPAIR" "$ACTUAL" "$MISMATCH"; rm -rf "${DIFFDIR:?}"' EXIT

read_counts() {
  # --command, NOT --file. `--file` is the bulk IMPORT path: it uploads the SQL
  # and returns an import summary ("Total queries executed", "Rows read"), never
  # the rows a SELECT produced. Verifying through it reads back nothing at all
  # and calls every table absent. That import path is also the one that lost a
  # batch in silence, which is the reason this check exists.
  if ! $WRANGLER d1 execute "$DB" --remote --json \
       --command "$(cat "$HERE/verify.sql")" > "$ACTUAL" 2>&1; then
    echo "import.sh: could not read row counts back. wrangler said:" >&2
    cat "$ACTUAL" >&2
    exit 1
  fi
}

find_mismatches() {
  : > "$MISMATCH"
  # expected-counts.txt is `table|rows|digest`, and verify.sql returns
  # "<table>": "<rows>|<digest>" — one subquery per table carrying both facts.
  #
  # The digest is the half that is new and the half that matters. A count proves
  # how MANY rows arrived; the sum of the per-row hashes proves WHICH. A batch
  # that loaded yesterday's rows, or half a table twice, satisfies the count
  # exactly and is the failure the count cannot see.
  while IFS="|" read -r t want_n want_h; do
    [ -n "$t" ] || continue
    got=$(sed -n "s/.*\"$t\" *: *\"\([0-9|]*\)\".*/\1/p" "$ACTUAL" | head -1)
    if [ -z "$got" ]; then
      echo "$t|$want_n rows|absent" >> "$MISMATCH"
      continue
    fi
    got_n=${got%%|*}
    got_h=${got##*|}
    if [ "$got_n" != "$want_n" ]; then
      echo "$t|$want_n rows|$got_n rows" >> "$MISMATCH"
    elif [ "$got_h" != "$want_h" ]; then
      echo "$t|digest $want_h|digest $got_h" >> "$MISMATCH"
    fi
  done < "$HERE/expected-counts.txt"
}

# Whether any table that disagrees was one this run DIFFED.
diffed_mismatch() {
  while IFS="|" read -r t _ _; do
    if [ -f "$DIFFDIR/$t.sql" ]; then return 0; fi
  done < "$MISMATCH"
  return 1
}

read_counts
find_mismatches

# A diffed table that disagrees gets one patient look before anything is
# rewritten. The repair below is a full reload, and for a diffed table that is
# the exact bill the diff was there to avoid — so it must not be spent on a read
# that merely has not caught up, which D1 does for seconds after a load.
if [ -s "$MISMATCH" ] && diffed_mismatch; then
  echo "  a diffed table does not match yet — looking again before rewriting it whole"
  sleep ${D1_REPAIR_PAUSE:-10}
  read_counts
  find_mismatches
fi

if [ -s "$MISMATCH" ]; then
  echo "  the load lied — these tables do not match the bundle:"
  while IFS="|" read -r t want got; do
    echo "    $t: expected $want, found $got"
  done < "$MISMATCH"
  # Reapply, then look again — up to three rounds, with a pause between.
  #
  # Two different failures reach this point and only one of them is a lost
  # write. D1 also reads back stale for a few seconds after a bulk load: on
  # 2026-08-19 six tables verified as EMPTY, the repair reapplied all six, the
  # immediate re-read still said empty, and a hand check minutes later found
  # five of them full the whole time. A single immediate re-read cannot tell
  # "the write vanished" from "the read has not caught up", so it must not be
  # the thing that decides. Looking again after a pause can.
  attempt=1
  while [ -s "$MISMATCH" ] && [ "$attempt" -le 3 ]; do
    echo "  reapplying them one file at a time (attempt $attempt of 3)"
    while IFS="|" read -r t want got; do
      [ -f "$HERE/data/$t.sql" ] || { echo "    $t: no data file in the bundle" >&2; exit 1; }
      # Loud, because it is the diff failing its proof. The fallback is the old
      # path and it is correct; it is also the whole table's writes again.
      if [ -f "$DIFFDIR/$t.sql" ]; then
        echo "    FALLBACK: the diff of $t did not produce the bundle — rewriting it whole"
      fi
      # DDL as well as data, and it matters more now than it used to. A table
      # that got here after being SKIPPED was never re-created this run, so its
      # shape is whatever some earlier run left — and ADR-0026 §3 is explicit
      # that drifted state is repaired by rewriting, not by patching on top of
      # something unknown. A DROP/CREATE costs a handful of writes.
      if [ -f "$HERE/ddl/$t.sql" ]; then
        echo "    reapplying ddl/$t.sql and data/$t.sql"
        cat "$HERE/ddl/$t.sql" "$HERE/data/$t.sql" > "$REPAIR"
        apply_file "$REPAIR" < /dev/null
      else
        echo "    reapplying data/$t.sql"
        apply_file "$HERE/data/$t.sql" < /dev/null
      fi
    done < "$MISMATCH"
    # Long enough to outlast the stale read, short enough that three rounds
    # still fit inside the job's timeout. Overridable ONLY so this path can be
    # tested at all: three rounds at the real pause is a minute, which is why it
    # went untested until the digest gave it something to catch.
    sleep $(( attempt * ${D1_REPAIR_PAUSE:-10} ))
    read_counts
    find_mismatches
    attempt=$(( attempt + 1 ))
  done

  if [ -s "$MISMATCH" ]; then
    echo "  STILL WRONG after three rounds — refusing to call this a load:" >&2
    while IFS="|" read -r t want got; do
      echo "    $t: expected $want, found $got" >&2
    done < "$MISMATCH"
    exit 1
  fi
  echo "  repaired; every table now matches the bundle"
else
  echo "  every table matches the bundle"
fi

# What the load cost at the meter D1 actually bills. Printed always, because a
# number nobody sees is a number nobody acts on — and now it is the number that
# says whether the skip is working: a night whose delta was sixty rows should
# report hundreds, not 87,419.
# The diff's +/- are ROWS; the written figure is wrangler's own meter, which on D1
# counts index entries too and includes any fallback reload.
echo "== done: $DB now matches this bundle — $WRITTEN rows written, $SKIPPED table(s) left alone, $DIFFED diffed (+$DIFF_INS -$DIFF_DEL rows) =="
"""


# D1 keeps its own bookkeeping in the same database. Reconciliation drops
# anything not served, so these prefixes must be protected or the first import
# destroys the database it is loading into.
# `wh_` is worker-owned state (the wh_audit call log). It is not in the
# published set, so without this the first reconcile would delete the only
# record of who called what.
_PROTECTED_PREFIXES = ("sqlite_", "_cf_", "d1_", "wh_")


def _emit_reconcile(out, tables: dict[str, dict], scope: str) -> None:
    """Make the bundle authoritative over D1, not merely additive.

    Row-level tightening already revokes: every data file opens with DELETE FROM,
    so holding a folder or a path zone removes those rows on the next import.
    Table-level tightening did not — a zone flipped to `hold` simply stopped being
    mentioned, and D1 kept the table and every row in it, quietly, while the
    manifest said held.

    So a FULL bundle ships the served list and an importer that reconciles
    against it: anything in D1 that is not on the list is dropped, including
    tables left by an older manifest or created by hand. Fail-closed applied to
    deletion.

    **Only a full bundle may drop a table.** A scoped run knows what it
    recomputed and nothing about the rest, so its table list is not a statement
    that the others should not exist — and reconciling against it would delete
    the entire record on every lane run. `served-tables.txt` is therefore the
    full bundle's artifact alone, and its absence is what stops the drop.

    Absence is not left to carry that meaning by itself, though. Three files
    ship, and the importer refuses when the first one is missing or unrecognised:

      bundle-scope.txt    `full` or `partial`. Neither mode is the absent case.
      bundle-tables.txt   what THIS bundle carries. Always written; what the
                          shrink guard reads, so a scoped run guards its own
                          tables and nothing it knows nothing about.
      served-tables.txt   the reconcile authority. Full bundles only.
    """
    served_tables = sorted(tables)
    (out / "bundle-scope.txt").write_text(scope + "\n", encoding="utf-8")
    (out / "bundle-tables.txt").write_text("\n".join(served_tables) + "\n",
                                           encoding="utf-8")
    if scope == "full":
        (out / "served-tables.txt").write_text("\n".join(served_tables) + "\n",
                                               encoding="utf-8")

    # What the import reads back after loading. Shipped as data rather than
    # derived in the shell, because the shell cannot know what the bundle meant
    # to contain — only what D1 happens to hold, which is the thing in question.
    # `table|rows|digest`. The digest is the sum of the per-row hashes this
    # bundle wrote, so the read-back checks WHICH rows arrived and not merely how
    # many. On 2026-08-19 a lost batch was caught by the count; a batch that
    # loaded the right number of wrong rows would not have been.
    (out / "expected-counts.txt").write_text(
        "".join(f"{t}|{tables[t]['rows']}|{tables[t]['digest']}\n"
                for t in served_tables), encoding="utf-8")

    # One query, one round trip: a single row whose COLUMN NAMES are the table
    # names, so the shell matches a count to its table without depending on
    # column order or on how wrangler formats its JSON.
    #
    # Scalar subqueries, not `UNION ALL`. The obvious compound SELECT is what
    # this was written as first, and D1 rejects it outright — "too many terms in
    # compound SELECT: SQLITE_ERROR" — at a limit far below SQLite's documented
    # 500. It passed against a stubbed wrangler and failed against the real one.
    #
    # Both facts come back in ONE subquery per table, joined by `|`, rather than
    # two columns per table. That keeps this query the exact shape production has
    # already proved — 34 scalar subqueries, not 68 — because the limit that bit
    # here once was a limit on how many terms D1 would take, and there is no
    # reason to go back and find the next one.
    terms = {t: f'  (SELECT count(*) || \'|\' || COALESCE(sum("{ROW_HASH}"), 0) '
                f'FROM "{t}") AS "{t}"' for t in served_tables}
    (out / "verify.sql").write_text(
        "SELECT\n" + ",\n".join(terms.values()) + ";\n", encoding="utf-8")
    # The same terms, keyed by table, for the pre-load probe. That one asks only
    # about the tables D1 already has, because a table that does not exist yet
    # fails the whole query, and a new zone is not a reason to reload the rest.
    (out / "probe-terms.txt").write_text(
        "".join(f"{t}|{terms[t]}\n" for t in served_tables), encoding="utf-8")

    # Which tables may be diffed row by row rather than reloaded (ADR-0026
    # phase 3), and the helper that does it. Shipped in the bundle rather than
    # imported from the engine because import.sh runs from the bundle directory
    # on whatever machine loads D1, with no `exo` installed beside it.
    (out / "diff-tables.txt").write_text(
        "".join(f"{t}\n" for t in served_tables if tables[t].get("diff")),
        encoding="utf-8")
    shutil.copyfile(Path(__file__).with_name("d1diff.py"), out / "d1diff.py")

    script = IMPORT_SH
    sh = out / "import.sh"
    sh.write_text(script, encoding="utf-8")
    sh.chmod(0o755)


def run() -> int:
    src = config.SERVE
    # Any parquet, not t1_notes specifically. A scoped run publishes whatever
    # zones it rebuilt, and a lane that only touches scrobbles has no notes to
    # show for it — that is the lane working, not a missing projection.
    if not any(src.glob("*.parquet")):
        print("publish-cf: no serve projection — run `exo publish` first")
        return 1

    # What `exo publish` decided this run was allowed to emit. A projection with
    # no marker predates `--only` and is a full one; anything else is a refusal,
    # because guessing the scope is guessing whether it is safe to drop tables.
    scope_file = src / "_scope.json"
    if scope_file.exists():
        meta = json.loads(scope_file.read_text(encoding="utf-8"))
        scope = meta.get("scope", "")
        rebuilt = set(meta.get("rebuilt") or [])
        if scope not in ("full", "partial"):
            print(f"publish-cf: REFUSING — _scope.json says scope={scope!r}, "
                  "which is neither 'full' nor 'partial'")
            return 1
    else:
        scope, rebuilt = "full", set()

    out = src / "cf"
    if out.exists():
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True)
    # One DDL file per table, beside the whole-bundle schema.sql. The import
    # re-creates only the tables it is about to rewrite (ADR-0026 phase 2), and
    # it cannot do that from a single file that drops all thirty-four.
    (out / "ddl").mkdir()

    con = duckdb.connect(":memory:")
    try:
        schema: list[str] = []
        tables: dict[str, dict] = {}
        for p in sorted(src.glob("*.parquet")):
            if p.stem.endswith("_vec"):
                continue  # vectors do not go to D1
            # A scoped run emits ONLY what it recomputed. The projection also
            # holds zones carried across from the last full run so the brief
            # stays whole (see publish.run), and importing those would push a
            # copy from last night over whatever a lane loaded an hour ago.
            if scope == "partial" and p.stem not in rebuilt:
                continue
            ddl, info = _emit_table(con, p, p.stem, out / "data",
                                    ddl_dir=out / "ddl", rows_dir=out / "rows")
            schema.append(ddl)
            tables[p.stem] = info
            # The duplicate count is reported, never fatal. ADR-0026 §1 keys the
            # row diff (on `_DIFF_KEY`, (id, origin_ref) by default) and CHECKS
            # rather than assumes it — this is that check, and since phase 3 its
            # answer decides whether the table ships rows/<table>.jsonl and may
            # be diffed. A table with duplicates is not wrong; it just reloads
            # whole when it moves. Whole-row copies are not duplicates of a key
            # (see `_emit_table`); they are counted so the number is visible.
            dup = info["duplicate_keys"]
            rep = info.get("repeated_rows", 0)
            print(f"  D1  {p.stem:<18}{info['rows']:>8,} rows"
                  + (f"   — {dup:,} rows share a key with a different row; "
                     "reloads whole when it moves"
                     if dup else "")
                  + (f"   ({rep:,} whole-row copies)" if rep else ""))
            if p.stem == "t0_music":
                ddl, info = _emit_music_day(con, p, out / "data",
                                            ddl_dir=out / "ddl",
                                            rows_dir=out / "rows")
                schema.append(ddl)
                tables[MUSIC_DAY] = info
                print(f"  D1  {MUSIC_DAY:<18}{info['rows']:>8,} rows   — derived from t0_music")

        if not tables:
            print("publish-cf: REFUSING — the scope names no table this "
                  "projection holds; the bundle would be empty")
            return 1

        (out / "schema.sql").write_text("\n".join(schema) + "\n", encoding="utf-8")

        # The brief rides along as an MCP resource — the one artifact a client
        # loads without being asked.
        # Full bundles only. The brief describes the WHOLE record, and a scoped
        # run builds it partly from carried counts — shipping that would let a
        # lane republish a brief whose numbers are last night's for every zone
        # it did not touch.
        src_brief = src / "brief.md"
        if scope == "full" and src_brief.exists():
            (out / "brief.md").write_text(src_brief.read_text(encoding="utf-8"), encoding="utf-8")
            print(f"  R2  brief.md        {len(src_brief.read_bytes()):>8,} bytes")
        # The publicity axis, already resolved by `publish` (ADR-0019). Copied
        # rather than recomputed: this module changes shape and re-decides no
        # policy, and a grade worked out twice is a grade that will differ once.
        src_exposure = src / "exposure.json"
        if src_exposure.exists():
            (out / "exposure.json").write_text(
                src_exposure.read_text(encoding="utf-8"), encoding="utf-8")
            n = len(json.loads(src_exposure.read_text(encoding="utf-8"))["zones"])
            print(f"  R2  exposure.json   {n:>8,} zones graded")
        else:
            # Not fatal: the worker fails closed on a missing file (every zone
            # private), so an old projection serves tight rather than open.
            print("  R2  exposure.json: absent — the surface will treat every zone as private")
        # The tool list, likewise already resolved (ADR-0020). Note the opposite
        # failure direction to exposure.json above, and it is not a slip: this
        # file cannot widen what leaves — the projection decides that by
        # omission — so an absent one means "offer everything the engine has"
        # rather than "offer nothing".
        src_surface = src / "surface.json"
        if src_surface.exists():
            (out / "surface.json").write_text(
                src_surface.read_text(encoding="utf-8"), encoding="utf-8")
            doc = json.loads(src_surface.read_text(encoding="utf-8"))
            print(f"  R2  surface.json    {len(doc['tools']):>8,} tools offered"
                  + (f", {len(doc['withheld'])} withheld" if doc.get("withheld") else ""))
        else:
            print("  R2  surface.json: absent — the surface will offer every tool it defines")
        _emit_reconcile(out, tables, scope)
        vinfo = _emit_vectors(con, out, partial=(scope == "partial"))
        sinfo = _emit_save_vectors(con, out, partial=(scope == "partial"))
        if sinfo["written"]:
            print(f"  R2  saves.f32       {sinfo['count']:>8,} x {sinfo['dim']}d "
                  f"= {sinfo['bytes'] / 1e6:.2f} MB")
        if vinfo.get("complete"):
            print(f"  R2  vectors.f32     {vinfo['count']:>8,} x {vinfo['dim']}d "
                  f"= {vinfo['bytes'] / 1e6:.2f} MB")

        (out / "MANIFEST.json").write_text(json.dumps({
            "d1_tables": {t: i["rows"] for t, i in tables.items()},
            "d1_rows_total": sum(i["rows"] for i in tables.values()),
            # What a diff would key on, and whether it could (ADR-0026 §1).
            "d1_keys": {t: {"key": i["key"], "duplicate_keys": i["duplicate_keys"],
                            "repeated_rows": i.get("repeated_rows", 0),
                            "diff": i.get("diff", False)}
                        for t, i in tables.items()},
            # The DDL fingerprint every row's hash carries. Recorded so a run that
            # reloaded a table can be told apart from one that skipped it: two
            # bundles with the same shape and the same digest describe the same
            # table, and that is the whole basis of the skip.
            "d1_shapes": {t: i["shape"] for t, i in tables.items()},
            "vectors": vinfo,
            "cosine": "vectors are unit-norm; similarity = dot product",
            "scope": scope,
            "reconciles": ("import.sh drops any D1 table not in served-tables.txt"
                           if scope == "full" else
                           "partial bundle: import.sh loads only bundle-tables.txt and drops nothing"),
        }, indent=2), encoding="utf-8")
        print(f"  bundle -> {out}")
        return 0
    finally:
        con.close()
