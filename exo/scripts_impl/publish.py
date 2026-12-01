"""`wh publish` — build the serve projection: the only bytes allowed to leave.

The remote read surface (ADR-0005) runs somewhere on the public internet. What
it can expose is decided HERE, by physical omission, not by a WHERE clause in a
tool. A filter applied at query time is a promise; a filter applied at publish
time means the held rows are simply not on the box, so no injected prompt and no
tool bug can reach them.

Two properties do the work:

  fail-closed   Every zone and every note folder must appear in serve-manifest.json.
                An unlisted one FAILS the build. A new `Therapy Notes/` folder can
                therefore never be published by forgetting about it.

  propagation   Holding a note folder is meaningless on its own: `t2_atom` carries
                note text VERBATIM (1,629 atoms trace to the held folders today),
                and the vector tables resolve back to titles. So holding a folder
                removes its notes, its atoms, and both vector tables' rows.

`origin_ref` is the join key throughout, because `t1_notes.id` is NOT unique
(3,444 rows, 1,984 distinct ids — two ids cover 1,462 rows between them).
`t2_note_vec` has no origin_ref and can only be keyed by that non-unique id, so
publish ASSERTS that no id spans both a held and a served note before trusting it.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil

from .. import catalog, config, surface, toolzones

# Zones filtered by note provenance rather than copied wholesale.
_NOTE_DERIVED = {"t1_notes", "t2_atom", "t2_atom_vec", "t2_note_vec"}

# Edges between nodes (ADR-0032). Filtered by BOTH endpoints being served, so
# they need the held-note set too: an edge into a held note is a pointer at it.
_LINK_ZONES = {"t1_link", "t2_link"}

# The publicity axis (ADR-0019). Independent of serve/hold: this says nothing
# about whether a row may leave, only about whether a stranger holding ALL of
# them costs anything. Closed vocabulary, ordered least public first, because
# "least public wins" is the rule at every level.
EXPOSURE_GRADES = ("private", "profile", "published")
DEFAULT_EXPOSURE = "private"


def _load_manifest() -> dict:
    with open(config.SERVE_MANIFEST, encoding="utf-8") as f:
        return json.load(f)


def _hash_ref(ref: str) -> str:
    """Stable surrogate for origin_ref.

    Filenames leak on their own — `2022-04-15-relationship-standards.md` states
    its subject with no body attached. Hashing keeps notes/atoms/vectors joinable
    downstream while publishing no paths.
    """
    return hashlib.sha256(ref.encode("utf-8")).hexdigest()[:16]


def _check_coverage(con, manifest: dict) -> list[str]:
    """Fail-closed: every live zone and folder must carry an explicit decision."""
    problems: list[str] = []

    live_zones = {
        v for (v,) in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_type='VIEW'"
        ).fetchall()
    }
    undeclared = sorted(live_zones - set(manifest["zones"]))
    if undeclared:
        problems.append(
            "zones present in the catalog but absent from serve-manifest.json: "
            + ", ".join(undeclared)
        )

    live_folders = {
        f for (f,) in con.execute("SELECT DISTINCT folder FROM t1_notes").fetchall()
    }
    undeclared_f = sorted(live_folders - set(manifest["note_folders"]))
    if undeclared_f:
        problems.append(
            "note folders with no decision in serve-manifest.json: "
            + ", ".join(repr(x) for x in undeclared_f)
        )

    # Second axis: every note must sit under a declared gradient zone.
    zones = manifest["path_zones"]
    orphan = sorted({
        r for (r,) in con.execute("SELECT DISTINCT origin_ref FROM t1_notes").fetchall()
        if _zone_of(r, zones) is None
    })
    if orphan:
        sample = ", ".join(orphan[:3]) + (f" (+{len(orphan) - 3} more)" if len(orphan) > 3 else "")
        problems.append(
            f"{len(orphan)} note(s) under no declared path_zone: {sample}"
        )
    return problems


def _procedure_problems(rows: list[dict], manifest: dict) -> list[str]:
    """A served procedure may not read a held zone (ADR-0016).

    Every other zone is checked one row at a time against its own decision. A
    procedure's decision is not its own: it is the AND of its `serve:` flag and
    the serve status of everything it reads. "Call `people` for what Sam cares
    about, then check `saves`" is a working map of what this record holds and
    what is being kept back, and publishing that map is the leak — the tool it
    names returning nothing does not unsay it.

    A build-time check rather than a filter at read time, for the reason the
    whole publication path exists: a filter is a promise, and an absent row is a
    fact.

    Returns problems rather than raising, so it prints alongside the manifest's
    own coverage failures. One list of everything wrong beats three runs.
    """
    problems: list[str] = []
    for row in rows:
        if not row.get("serve"):
            continue
        slug = row.get("slug", "?")
        try:
            needs = json.loads(row.get("needs") or "{}").get("exo", [])
        except json.JSONDecodeError:
            problems.append(f"procedure {slug}: `needs` is not readable JSON")
            continue
        for tool in needs:
            try:
                zones = toolzones.zones_for(tool)
            except toolzones.UnknownTool:
                # NOT skipped. A typo that resolves to no zones passes this
                # check by naming nothing, which publishes exactly the procedure
                # whose dependencies nobody managed to verify.
                problems.append(
                    f"procedure {slug}: needs `{tool}`, which is not a tool on the surface "
                    "(a typo here would silently empty this check)")
                continue
            for z in zones:
                if manifest["zones"].get(z) == "hold":
                    problems.append(
                        f"procedure {slug}: serve:true but it reads `{tool}`, which is backed "
                        f"by {z} — and {z} is held. Hold the procedure, or serve the zone.")
    return problems


def _has_column(con, view: str, col: str) -> bool:
    """An empty zone is written with the envelope only, so its payload columns do
    not exist. A publish rule that names one then dies on a Binder Error takes
    the whole nightly down because an upstream had nothing to say — which is a
    normal Tuesday, not a failure."""
    try:
        cols = {c[1] for c in con.execute(f'PRAGMA table_info("{view}")').fetchall()}
        return col in cols
    except Exception:
        return False


def _exposure_problems(manifest: dict, all_served: list[str]) -> list[str]:
    """Fail-loud on a grade that was typed, fail-quiet on one that was not.

    `all_served` is every zone the MANIFEST serves, never one run's `--only`
    scope. What a grade may not describe is a zone that is held; a zone this
    particular lane did not rebuild is still served, still in the projection,
    and still has rows on the surface to be public about.

    The two are different and both are deliberate (ADR-0019 §1). A zone with **no
    entry** is `private` silently — that is the safe reading of silence, and a
    manifest that failed on every ungraded zone would make adding a zone a chore
    rather than a decision. A zone with an **unrecognised** grade fails the build,
    because somebody typed something and the one thing it certainly is not is a
    considered `private`. It is also what keeps a `TODO` left in the block loud
    rather than quietly becoming the safe default and never being answered.
    """
    problems: list[str] = []
    graded = {k: v for k, v in manifest.get("zone_exposure", {}).items()
              if not k.startswith("_")}

    bad = {z: g for z, g in graded.items() if g not in EXPOSURE_GRADES}
    if bad:
        problems.append(
            "zone_exposure carries values that are not grades: "
            + ", ".join(f"{z}={g!r}" for z, g in sorted(bad.items()))
            + f" (must be one of {', '.join(EXPOSURE_GRADES)})")

    # A grade on a held zone is not harmless — it is the shape of somebody
    # believing they published something. The zone has no rows on the surface to
    # be public ABOUT, so say so rather than storing a claim about nothing.
    held = sorted(set(graded) - set(all_served))
    if held:
        problems.append(
            "zone_exposure grades zones that are not served: " + ", ".join(held)
            + " — a held zone has no rows on the surface to grade")
    return problems


def _resolve_exposure(manifest: dict, served_zones: list[str]) -> dict[str, str]:
    """Every served zone, explicitly graded. Absence resolved here and nowhere else.

    The remote end must never have to reason about a missing key: a bundle that
    omitted a zone would leave the worker choosing a default, and a default chosen
    twice is a default that will eventually differ.
    """
    graded = manifest.get("zone_exposure", {})
    return {z: graded.get(z, DEFAULT_EXPOSURE) for z in sorted(served_zones)}


def _zone_of(ref: str, zones: dict) -> str | None:
    """Longest declared prefix wins, so raw/import can serve while raw/daily holds."""
    best = None
    for z in zones:
        if ref.startswith(z + "/") and (best is None or len(z) > len(best)):
            best = z
    return best


def _held_refs(con, held_folders: list[str]) -> set[str]:
    if not held_folders:
        return set()
    placeholders = ", ".join("?" for _ in held_folders)
    return {
        r for (r,) in con.execute(
            f"SELECT origin_ref FROM t1_notes WHERE folder IN ({placeholders})",
            held_folders,
        ).fetchall()
    }


def _shingles(text: str, k: int = 12) -> set[str]:
    """Normalized k-word shingles — the unit of 'this passage is the same passage'."""
    w = text.split()
    return {" ".join(w[i:i + k]).lower() for i in range(max(0, len(w) - k + 1))}


def _content_guard(con, held_refs: set[str], served_folders: list[str],
                   overlap: float = 0.30) -> tuple[set[str], set[str]]:
    """Find served rows that reproduce held text.

    Folder is where a note FILED, not where its content went. The vault versions
    and copies across folders (`…ambient-music.md` in a held folder, `…-v2.md` in
    a served one), so a folder filter alone republishes held passages under a
    served note's name. This measures shingle overlap against every held body and
    reports the served refs and atom ids that have to go with them.

    Returns (served note origin_refs to drop, served atom ids to drop).
    """
    # Keyed on the merged held SET, not on held_folders. Holding is now decided
    # by three things — folder, gradient zone, and this guard — and shingling
    # only the folder-held bodies left the other two unguarded: a
    # refined/unshared note (held by path) reproduced inside a served note was
    # invisible here, which is precisely the case the guard was built for.
    held_text = con.execute(
        "SELECT body FROM t1_notes WHERE list_contains(?::VARCHAR[], origin_ref)",
        [sorted(held_refs) or [""]],
    ).fetchall()
    held = set()
    for (b,) in held_text:
        held |= _shingles(b or "")
    if not held:
        return set(), set()

    drop_notes: set[str] = set()
    for ref, body in con.execute(
        "SELECT origin_ref, body FROM t1_notes WHERE list_contains(?::VARCHAR[], folder)",
        [served_folders],
    ).fetchall():
        sh = _shingles(body or "")
        if sh and len(sh & held) / len(sh) >= overlap:
            drop_notes.add(ref)

    drop_atoms: set[str] = set()
    for aid, text in con.execute("SELECT id, text FROM t2_atom").fetchall():
        sh = _shingles(text or "")
        if sh and len(sh & held) / len(sh) >= overlap:
            drop_atoms.add(aid)

    return drop_notes, drop_atoms


def run(dry_run: bool = False, only: list[str] | None = None) -> int:
    manifest = _load_manifest()
    zones = manifest["zones"]
    folders = manifest["note_folders"]
    path_zones = manifest["path_zones"]
    served_zones = [z for z, d in zones.items() if d == "serve"]
    # Kept whole across the `--only` narrowing below, because publicity is a
    # property of the MANIFEST and not of one lane's scope. `--only` narrows what
    # a run RECOMPUTES; the zones it skips are carried forward from the live
    # projection and are still served. Checking grades against the narrowed list
    # made every scoped run refuse: the nightly notes lane publishes four zones
    # and would have been told the other twenty-five were graded but not served.
    all_served = list(served_zones)
    held_folders = [f for f, d in folders.items() if d == "hold"]
    served_folders = [f for f, d in folders.items() if d == "serve"]

    # `--only` narrows WHICH zones this run rebuilds. It never widens: a zone
    # the manifest holds cannot be published by naming it here, and a name that
    # is not a served zone is an error rather than a no-op — a typo that
    # silently published nothing would look exactly like a run that worked.
    if only is not None:
        unknown = [z for z in only if z not in zones]
        held_named = [z for z in only if zones.get(z) == "hold"]
        if unknown or held_named:
            print("publish: REFUSING — --only names zones it cannot publish:")
            for z in unknown:
                print(f"  - {z}: not in serve-manifest.json")
            for z in held_named:
                print(f"  - {z}: the manifest holds it; --only does not override policy")
            return 1
        served_zones = [z for z in served_zones if z in set(only)]
        if not served_zones:
            print("publish: --only matched no served zone")
            return 1

    con = catalog.connect("full", read_only=True)
    try:
        problems = _check_coverage(con, manifest)
        problems += _exposure_problems(manifest, all_served)
        if _has_column(con, "t1_procedure", "serve"):
            problems += _procedure_problems(
                [dict(zip(("slug", "needs", "serve"), r)) for r in
                 con.execute("SELECT slug, needs, serve FROM t1_procedure").fetchall()],
                manifest)
        if problems:
            print("publish: REFUSING — the manifest does not cover everything:")
            for p in problems:
                print(f"  - {p}")
            print("  (fail-closed: classify each as 'serve' or 'hold', then re-run)")
            return 1

        # The note machinery — both axes, the content guard and the spanning-id
        # assertion — reads t1_notes, and it exists to protect note-derived
        # zones. A run that publishes none of them neither needs it nor can do
        # it: under a zone-scoped rebuild the record may hold no t1_notes at all.
        #
        # The condition is exactly "is a note-derived zone in scope", never
        # "is t1_notes available". Skipping the guard because the notes happen
        # to be absent, while emitting t2_atom from somewhere, is the leak this
        # whole section exists to prevent.
        notes_in_scope = bool(set(served_zones) & (_NOTE_DERIVED | _LINK_ZONES))
        if not notes_in_scope:
            print("  no note-derived zone in scope — skipping both axes and the content guard")
            held: set[str] = set()
            by_zone_only: set[str] = set()
            dup_notes: set[str] = set()
            dup_atoms: set[str] = set()
        else:
            held = _held_refs(con, held_folders)

            # Axis two: gradient position. A note publishes only if BOTH axes
            # agree. Folder is an organisational accident — notes move between
            # folders and their content migrates across them. Path zone is the
            # semantic claim the vault's CONTEXT.md makes promises about
            # ("refined/unshared never leaves"), so it gets its own independent
            # veto rather than relying on a folder decision that coincides.
            zone_held = {
                r for (r,) in con.execute("SELECT origin_ref FROM t1_notes").fetchall()
                if path_zones.get(_zone_of(r, path_zones) or "", "hold") == "hold"
            }
            by_zone_only = zone_held - held
            held |= zone_held

            dup_notes, dup_atoms = _content_guard(con, held, served_folders)
            held |= dup_notes

            # t2_note_vec can only be keyed by the non-unique note id, and
            # this must be checked against the FINAL held set. Checking only
            # held_folders left the path axis and this guard unprotected: a held
            # note sharing an id with a served one still satisfied the
            # served-side subquery, so its embedding published. The assertion is
            # the last thing before writing, so every source of holding is
            # already merged into `held`.
            spanning = con.execute(
                """
                SELECT count(*) FROM (
                  SELECT id FROM t1_notes GROUP BY id
                  HAVING count(DISTINCT CASE WHEN list_contains(?::VARCHAR[], origin_ref)
                                              THEN 1 ELSE 0 END) > 1
                )
                """,
                [sorted(held) or [""]],
            ).fetchone()[0]
            if spanning:
                print(
                    f"publish: REFUSING — {spanning} note id(s) span both held and served "
                    "notes. t2_note_vec is keyed by that id, so publishing would leak."
                )
                return 1

        # A zone can be declared serve before it has ever been built — a new
        # loader lands, the manifest names it, and the t2 pass that fills it has
        # not run yet. Without this, `SELECT * FROM <view>` throws and the whole
        # projection dies over a zone that is merely early. Skipping publishes
        # LESS, which is the safe direction, but say so: a silently absent zone
        # looks identical to one that was never wanted.
        existing = {
            v for (v,) in con.execute(
                "SELECT view_name FROM duckdb_views() WHERE NOT internal"
            ).fetchall()
        }
        missing = [z for z in served_zones if z not in existing]
        if missing:
            print(f"  not built yet, skipping: {', '.join(sorted(missing))}")
            served_zones = [z for z in served_zones if z in existing]

        print(f"publish: {len(served_zones)} zones serve · {len(held_folders)} folders held "
              f"· {len(held)} notes held")
        if by_zone_only:
            print(f"  path axis: {len(by_zone_only)} note(s) held by gradient zone "
                  "that the folder axis would have published")
        if dup_notes or dup_atoms:
            print(f"  content guard: +{len(dup_notes)} notes, {len(dup_atoms)} atoms "
                  "reproduce held text under a served folder")

        if dry_run:
            print("  (dry run — nothing written)")
            return 0

        # Built aside, then swapped in. Writing straight into SERVE meant the
        # projection was destroyed before its replacement existed, so anything
        # that failed downstream — a brief naming a zone the manifest had just
        # retracted, a loader that had not run — left no projection at all
        # rather than yesterday's. The failure window was the whole build.
        #
        # It also took `cf/` with it. The Cloudflare bundle lives INSIDE this
        # directory, so a plain `wh publish` deleted schema.sql, data/, the
        # vectors and import.sh — every input the D1 load and the worker's test
        # harness need — without mentioning it.
        final = config.SERVE
        out = final.parent / (final.name + ".building")
        if out.exists():
            shutil.rmtree(out)
        out.mkdir(parents=True, exist_ok=True)

        held_list = sorted(held)
        summary: list[tuple[str, int]] = []

        for zone in served_zones:
            dest = out / f"{zone}.parquet"

            if zone == "t1_notes":
                sql = f"""
                    SELECT * EXCLUDE (origin_ref),
                           {_hash_expr('origin_ref')} AS origin_ref
                    FROM t1_notes
                    WHERE list_contains(?::VARCHAR[], folder)
                      AND NOT list_contains(?::VARCHAR[], origin_ref)
                """
                params = [served_folders, sorted(held) or [""]]
            elif zone in ("t2_atom",):
                sql = f"""
                    SELECT * EXCLUDE (origin_ref),
                           {_hash_expr('origin_ref')} AS origin_ref
                    FROM t2_atom
                    WHERE NOT list_contains(?::VARCHAR[], origin_ref)
                      AND NOT list_contains(?::VARCHAR[], id)
                """
                params = [held_list or [""], sorted(dup_atoms) or [""]]
            elif zone == "t1_draft" and not _has_column(con, "t1_draft", "title"):
                # An empty zone writes a parquet carrying ONLY the provenance
                # columns, so every payload column vanishes and any reader
                # naming one dies with "no such column". t0_event learned this
                # already; drafts hit it immediately, because zero drafts is the
                # normal state of a writer between pieces rather than an edge
                # case. Emit the shape explicitly so the schema is the same on
                # the day writing starts and the day it has finished.
                sql = """
                    SELECT *,
                           NULL::VARCHAR AS slug,    NULL::VARCHAR AS title,
                           NULL::VARCHAR AS description, NULL::VARCHAR AS started,
                           NULL::VARCHAR AS modified, NULL::BIGINT AS words,
                           NULL::VARCHAR AS state,   NULL::VARCHAR AS body
                    FROM t1_draft
                """
                params = []
            elif zone == "t1_procedure":
                # The only zone whose rows carry their own serve decision in the
                # payload, because it is the only one where the decision is per
                # document rather than per category: two procedures written the
                # same week can differ on whether an assistant should ever hold
                # them. The build has already refused if a served one reads a
                # held zone (_procedure_problems); this drops the ones the owner
                # marked hold. `serve` is emitted rather than excluded, so what
                # published says on its face that it was meant to.
                if _has_column(con, "t1_procedure", "serve"):
                    sql = "SELECT * FROM t1_procedure WHERE serve"
                else:
                    # No procedures written yet — the normal state of a fresh
                    # instance. An envelope-only parquet would give D1 a table
                    # with no payload columns, and `resources/list` names four of
                    # them, so the surface would fail on the day it was deployed
                    # rather than on the day someone wrote a procedure. Same
                    # lesson t1_draft taught.
                    sql = """
                        SELECT *,
                               NULL::VARCHAR AS slug,     NULL::VARCHAR AS title,
                               NULL::VARCHAR AS trigger,  NULL::VARCHAR AS kind,
                               NULL::VARCHAR AS needs,    NULL::VARCHAR AS abort_when,
                               NULL::VARCHAR AS acts,     NULL::VARCHAR AS verified,
                               NULL::BOOLEAN AS serve,    NULL::VARCHAR AS body
                        FROM t1_procedure
                    """
                params = []
            elif zone == "t2_affinity" and _has_column(con, "t2_affinity", "score"):
                # `score` is plays + mentions * 500. That 500 is a preference
                # weight, and it is the only one that ever reached served data
                # (ADR-0013: this surface ranks by relevance, never by
                # preference). Nothing read it — `taste` orders by plays — so it
                # was a tripwire rather than a feature. The column stays in the
                # store, where affinity remains a worked cross-zone example.
                sql = "SELECT * EXCLUDE (score) FROM t2_affinity"
                params = []
            elif zone == "t1_taste":
                # Row-level hold inside a served zone: the allergy and
                # Constraint rows (allergies, never-ingredients) carry
                # sensitive=true and WERE held. Decision reversed 2026-08-18:
                # they publish. An assistant that recommends a restaurant or a
                # recipe without them is not safer for the omission — it is
                # confidently wrong in the one direction that can hurt. The flag
                # stays as the semantic marker; publication is now the explicit
                # decision the loader asked for, not an inherited default.
                sql = "SELECT * FROM t1_taste"
                params = []
            elif zone == "t2_atom_vec":
                sql = """
                    SELECT v.* FROM t2_atom_vec v
                    JOIN t2_atom a ON a.id = v.id
                    WHERE NOT list_contains(?::VARCHAR[], a.origin_ref)
                      AND NOT list_contains(?::VARCHAR[], v.id)
                """
                params = [held_list or [""], sorted(dup_atoms) or [""]]
            elif zone == "t2_note_vec":
                sql = """
                    SELECT v.* FROM t2_note_vec v
                    WHERE v.id IN (
                        SELECT id FROM t1_notes
                        WHERE list_contains(?::VARCHAR[], folder)
                          AND NOT list_contains(?::VARCHAR[], origin_ref)
                    )
                """
                params = [served_folders, sorted(held) or [""]]
            elif zone == "t1_recipe" and _has_column(con, "t1_recipe", "is_seed"):
                # The seed pool is synthetic — machine-generated combinations
                # with no title, carrying is_seed=true. It exists so the eating
                # vertical has something to rank against; it is not real cooking.
                # Published, it was 50 invented recipes against 10 real ones, and
                # an assistant asked what the owner cooks would mostly have been told
                # about food that does not exist. The store keeps them; the
                # surface does not.
                sql = "SELECT * FROM t1_recipe WHERE NOT COALESCE(is_seed, false)"
                params = []
            elif zone == "t0_chat":
                # BOTH sides now. One side alone was a distorted record: 957 of
                # 2,136 are under 80 chars, and most of those are questions or
                # redirects — "so not the f'(x) kind of derivative?" means
                # nothing without the turn it answers. A reader cannot derive the
                # other half; it can only guess, which is worse than showing it.
                #
                # Still excluded: `vec` (10k embeddings, no reader, would triple
                # the bundle) and the held thread titles, which stay held here
                # exactly as in t0_chat_topic.
                #
                # Never embedded. The assistant's prose is retrievable as context
                # inside one thread, but it does not enter any vector space, so
                # search keeps returning the owner's words rather than a model's.
                ct = manifest.get("chat_topics", {})
                # Windowed with t0_chat_topic, not just held-title filtered. The
                # window is a publication decision and it was applied to one of
                # the two chat tables: 34 turns across 4 threads shipped whose
                # topic row had aged out, three of them on keeping secrets. No
                # tool reached them — `thread` resolves through t0_chat_topic
                # first — but that is the tool layer protecting a row, which is
                # exactly the trust this file exists to avoid needing. Worse,
                # they were invisible to review, because what is served is read
                # off t0_chat_topic.
                window = int(ct.get("window_days", 90))
                sql = f"""
                    SELECT * EXCLUDE (vec)
                    FROM t0_chat
                    WHERE NOT list_contains(?::VARCHAR[], title)
                      AND title IN (
                          SELECT title FROM t0_chat_topic
                          WHERE last_seen >= strftime(current_date - INTERVAL {window} DAY, '%Y-%m-%d')
                      )
                """
                params = [list(ct.get("hold_titles", [])) or [""]]
            elif zone == "t0_attention_thread":
                # Thread titles are written by a skill from the chats' content,
                # so a private conversation gets a revealing title here exactly
                # as it did in t0_chat_topic. Same review, same mechanism: titles
                # named in `attention_threads.hold_titles` never leave. Named,
                # not matched (ADR-0009's argument). No window: a thread is
                # already a rollup over time, and `last_touched` is its recency.
                sql, params = _attention_select(manifest)
            elif zone in _LINK_ZONES:
                # An edge leaves only if both of its ends do. The node set is
                # what the note and memory branches publish, recomputed from the
                # same rules rather than read back off their output, so a run
                # scoped to the links alone still filters correctly.
                sql, params = _link_select(con, zone, manifest, zones, served_folders, held)
            elif zone == "t1_memory":
                # Row-level and NOT configurable (ADR-0030). Serving the zone
                # lets Confirmed memories leave and nothing else: a Pending row
                # is a machine's proposal the owner has not accepted, and a
                # Superseded one is history, not a standing fact. Neither has a
                # manifest switch, because "serve the proposals" is not a
                # decision this file should be able to express.
                sql, params = _memory_select(con, manifest)
            elif zone == "t0_chat_topic" and _has_column(con, "t0_chat_topic", "last_seen"):
                # Attach the machine distillation. The columns are emitted
                # ALWAYS, null when no cache exists — a schema that changes
                # depending on whether a model has run yet is how "no such
                # column: summary" reaches production the first night a token is
                # missing. Same failure the empty-zone payload columns caused.
                ct = manifest.get("chat_topics", {})
                window = int(ct.get("window_days", 90))
                hold_titles = list(ct.get("hold_titles", [])) or [""]
                # exists() is not enough. A failed R2 fetch leaves a zero-byte
                # file that passes exists() and then dies inside DuckDB with
                # "Invalid Input Error" partway through publishing — a missing
                # optional input taking down the whole nightly.
                cache = config.CACHE / "thread_summary.parquet"
                usable = cache.exists() and cache.stat().st_size > 0
                if usable:
                    try:
                        con.execute(f"SELECT 1 FROM read_parquet('{cache}') LIMIT 1")
                    except Exception as exc:
                        print(f"  thread summaries unreadable ({str(exc)[:60]}) — publishing without")
                        usable = False
                if usable:
                    src = f"""
                        SELECT t.*, s.summary AS summary, s.model AS summary_by
                        FROM t0_chat_topic t
                        LEFT JOIN read_parquet('{cache}') s ON s.title = t.title
                    """
                else:
                    src = """
                        SELECT t.*, NULL::VARCHAR AS summary, NULL::VARCHAR AS summary_by
                        FROM t0_chat_topic t
                    """
                sql = f"""
                    SELECT * FROM ({src})
                    WHERE last_seen >= strftime(current_date - INTERVAL {window} DAY, '%Y-%m-%d')
                      AND NOT list_contains(?::VARCHAR[], title)
                """
                params = [hold_titles]
            elif zone == "t0_event" and _has_column(con, "t0_event", "start"):
                # Candidate events are a utility, not a record. They describe the
                # world rather than the owner, they age out on a fixed date, and the
                # pool refreshes daily — so a past event is pure payload with no
                # reader. The store keeps whatever the sources still list; the
                # projection carries only what is still actionable.
                # An empty zone still writes a parquet, but only with the
                # provenance columns — naming `start` then throws and takes the
                # whole publish down. An upstream that was not mirrored is a
                # normal state, not a reason to publish nothing.
                # Deduped on (title, start, venue): the library feed lists the
                # same session twice — two identical 'Family Story Time' rows at
                # 14:00, same venue — so the pool carried 12 phantom options.
                sql = """
                    SELECT * FROM (
                        SELECT *, row_number() OVER (
                            PARTITION BY lower(COALESCE(title,'')), COALESCE(start,''),
                                         lower(COALESCE(venue,''))
                            ORDER BY id
                        ) AS _rn
                        FROM t0_event
                        WHERE substr(start, 1, 10) >= strftime(current_date, '%Y-%m-%d')
                    ) WHERE _rn = 1
                """
                # EXCLUDE the helper: a window column left in the projection
                # ships a meaningless "_rn: 1" to every consumer and becomes a
                # D1 column nobody can explain.
                sql = sql.replace("SELECT * FROM (", "SELECT * EXCLUDE (_rn) FROM (", 1)
                params = []
            else:
                sql = f"SELECT * FROM {zone}"
                params = []

            con.execute(
                f"COPY ({sql}) TO '{dest}' (FORMAT PARQUET)", params
            )
            n = con.execute(
                f"SELECT count(*) FROM read_parquet('{dest}')"
            ).fetchone()[0]
            summary.append((zone, n))
            marker = "  (filtered)" if zone in _NOTE_DERIVED else ""
            print(f"  {zone:<18} {n:>8,}{marker}")

        # Carry the zones this run did not rebuild across from the live
        # projection, so `--only` narrows what was RECOMPUTED rather than what
        # exists. Without it the swap below replaces a whole projection with a
        # partial one, and the brief — which reads the projection — would
        # describe a record that had lost every zone the lane did not touch.
        #
        # These carried files are for the PROJECTION's completeness only. They
        # are deliberately kept out of the bundle (see `_scope.json` below and
        # publish_cf): re-importing a carried t1_notes would overwrite whatever
        # a notes lane loaded into D1 twenty minutes ago with a copy from last
        # night. A scoped run must load exactly what it recomputed and nothing
        # else.
        rebuilt = list(served_zones)
        if only is not None and final.exists():
            carried = 0
            for prior in sorted(final.glob("*.parquet")):
                if prior.stem in set(rebuilt):
                    continue
                shutil.copy2(prior, out / prior.name)
                n = con.execute(
                    f"SELECT count(*) FROM read_parquet('{out / prior.name}')"
                ).fetchone()[0]
                summary.append((prior.stem, n))
                carried += 1
            if carried:
                print(f"  carried forward {carried} zone(s) this run did not rebuild")

        # What the bundle step is allowed to emit. Written even for a full run,
        # so neither mode is the absent case — a missing marker is a refusal
        # downstream rather than a guess about which one was meant.
        (out / "_scope.json").write_text(json.dumps({
            "scope": "full" if only is None else "partial",
            "rebuilt": sorted(rebuilt),
        }, indent=1), encoding="utf-8")

        history = _update_surface_log(summary)

        # Which tools this instance offers (ADR-0020). Resolved against what
        # actually reached the projection rather than against the manifest: a
        # zone can be marked serve and still be absent because nothing has
        # written it yet, and a tool over an absent table fails the same way
        # whichever reason it is missing for.
        #
        # Ahead of the brief because the brief describes it. A caller told that
        # `recipes` exists, when this instance switched it off in favour of a
        # peer, goes looking for a tool it will never be offered.
        offered = surface.resolve({z for z, _n in summary})
        offered["peers"] = surface.peers()

        # The brief reads the projection we just wrote — never the store — so it
        # cannot carry held material even by mistake.
        # Field checks (exo/quality.py) before the brief, because the brief
        # carries their failures: a caller should hear that a field is broken
        # from the same page that tells it what the record holds.
        from .. import quality
        checks = quality.check(out)
        with open(out / "_quality.json", "w", encoding="utf-8") as f:
            json.dump({"checked": len(checks), "results": checks}, f, indent=2)
        for c in checks:
            mark = "ok  " if c["ok"] else "FAIL"
            print(f"  quality {mark} {c['name']}: {c['detail']}")
            if not c["ok"] and os.environ.get("GITHUB_ACTIONS"):
                print(f"::warning title=Data check failed::{c['name']}: {c['detail']}")

        from . import brief
        text = brief.build(dict(summary), history=history, src=out, offered=offered)
        (out / "brief.md").write_text(text, encoding="utf-8")
        print(f"  brief             {len(text.encode()):>8,} bytes")
        if only is not None:
            print("  (the bundle will not ship it — a scoped run's brief counts "
                  "carried zones, and the brief describes the whole record)")

        exposure = _resolve_exposure(manifest, [z for z, _n in summary])
        with open(out / "exposure.json", "w", encoding="utf-8") as f:
            json.dump({
                "_doc": "Resolved publicity per served zone (ADR-0019). Absence is "
                        "already applied — every served zone is listed explicitly, so "
                        "no reader downstream chooses a default of its own.",
                "grades": list(EXPOSURE_GRADES),
                "zones": exposure,
            }, f, indent=2)
        by_grade = {g: sum(1 for v in exposure.values() if v == g) for g in EXPOSURE_GRADES}
        print("  exposure: " + " · ".join(f"{n} {g}" for g, n in by_grade.items()))

        with open(out / "surface.json", "w", encoding="utf-8") as f:
            json.dump({
                "_doc": "The tools this instance offers (ADR-0020). Resolved here so "
                        "the surface reads a list instead of re-deciding one. Absence "
                        "of this file means every tool the engine defines — the tool "
                        "list is an ergonomic claim, and what may LEAVE is decided by "
                        "physical omission from the projection, not by this.",
                "tools": offered["tools"],
                "withheld": offered["withheld"],
                "peers": offered["peers"],
            }, f, indent=2)
        if offered["withheld"]:
            by_reason: dict[str, list[str]] = {}
            for tool, why in sorted(offered["withheld"].items()):
                by_reason.setdefault(why, []).append(tool)
            print(f"  surface:  {len(offered['tools'])} tools · "
                  + " · ".join(f"{why}: {', '.join(ts)}" for why, ts in sorted(by_reason.items())))
        else:
            print(f"  surface:  {len(offered['tools'])} tools, none withheld")

        _write_receipt(out, manifest, held_folders, summary)

        # Carried across rather than rebuilt: `cf/` is derived from the parquets
        # this run just replaced, so it survives as a working bundle but a STALE
        # one. Say so — a stale bundle that imports quietly is worse than an
        # absent one, and `import.sh` verifies against counts shipped inside the
        # bundle, so it cannot notice that the projection moved underneath it.
        old_cf = final / "cf"
        if old_cf.is_dir():
            shutil.move(str(old_cf), str(out / "cf"))
            print("  cf/ bundle kept, and is now STALE — run `wh publish --cf` before importing")

        # Swap. rename is atomic per step, so the worst interruption leaves the
        # previous projection under .previous rather than nothing under either.
        previous = final.parent / (final.name + ".previous")
        if previous.exists():
            shutil.rmtree(previous)
        if final.exists():
            final.rename(previous)
        out.rename(final)
        shutil.rmtree(previous, ignore_errors=True)
        return 0
    finally:
        con.close()


def _attention_select(manifest: dict) -> tuple[str, list]:
    """The served rows of t0_attention_thread: every thread but the held titles."""
    held = list(manifest.get("attention_threads", {}).get("hold_titles", []))
    return ("SELECT * FROM t0_attention_thread WHERE NOT list_contains(?::VARCHAR[], title)",
            [held or [""]])


def _served_nodes(con, manifest: dict, decisions: dict, served_folders: list[str],
                  held: set[str]) -> list[str]:
    """Every node id a served row carries: notes that pass both axes and the
    content guard, and Confirmed memories that pass theirs. A zone the manifest
    holds contributes no nodes, whatever its rows say."""
    nodes: list[str] = []
    if decisions.get("t1_notes") == "serve" and _has_column(con, "t1_notes", "body"):
        nid = "nullif(notion_id, '')" if _has_column(con, "t1_notes", "notion_id") else "NULL"
        nodes += [n for (n,) in con.execute(f"""
            SELECT DISTINCT COALESCE(lower(replace({nid}, '-', '')),
                                     'ref:' || {_hash_expr('origin_ref')})
            FROM t1_notes
            WHERE list_contains(?::VARCHAR[], folder)
              AND NOT list_contains(?::VARCHAR[], origin_ref)""",
            [served_folders, sorted(held) or [""]]).fetchall()]
    if decisions.get("t1_memory") == "serve" and _has_column(con, "t1_memory", "status"):
        msql, mparams = _memory_select(con, manifest)
        nodes += [n for (n,) in con.execute(
            f"SELECT DISTINCT notion_id FROM ({msql}) WHERE COALESCE(notion_id, '') <> ''",
            mparams).fetchall()]
    return sorted(set(nodes))


def _link_select(con, zone: str, manifest: dict, decisions: dict,
                 served_folders: list[str], held: set[str]) -> tuple[str, list]:
    if not _has_column(con, zone, "src"):
        extra = ", NULL::DOUBLE AS score" if zone == "t2_link" else ""
        return (f"SELECT *, NULL::VARCHAR AS src, NULL::VARCHAR AS dst, "
                f"NULL::VARCHAR AS edge_type, NULL::VARCHAR AS via, "
                f"NULL::VARCHAR AS src_kind, NULL::VARCHAR AS src_label, "
                f"NULL::VARCHAR AS dst_kind, NULL::VARCHAR AS dst_label{extra} "
                f"FROM {zone} WHERE false", [])
    nodes = _served_nodes(con, manifest, decisions, served_folders, held) or ["\x00"]
    # origin_ref is the source node id here, never a path; it is still hashed
    # so no column in the projection can carry a filename by accident.
    return (f"""SELECT * EXCLUDE (origin_ref), {_hash_expr('origin_ref')} AS origin_ref
                FROM {zone}
                WHERE list_contains(?::VARCHAR[], src) AND list_contains(?::VARCHAR[], dst)""",
            [nodes, nodes])


# The served shape of t1_memory, emitted even when the zone is empty: an
# envelope-only parquet gives D1 a table with no `memory` column, and the
# `memories` tool would fail on the day it was deployed rather than on the day
# the first memory was confirmed (the t1_draft lesson).
_MEMORY_COLS = ("memory", "subject", "quote", "status", "status_raw", "type", "authorship",
                "source_kind", "source_path", "source_link", "line_key", "synced_at",
                "superseded_by", "supersedes", "notion_id", "edited")


def _memory_select(con, manifest: dict) -> tuple[str, list]:
    """The served rows of t1_memory: Confirmed, and not about a held subject.

    `memories.hold_subjects` names subjects that never leave, matched whole and
    case-blind — named, not pattern-matched (ADR-0009's argument). It is a
    second lock, not the first: what must never be served should never be in
    the database at all, and the instance keeps it out by placement.
    """
    held = sorted({s.strip().lower() for s in
                   manifest.get("memories", {}).get("hold_subjects", []) if s.strip()})
    if not _has_column(con, "t1_memory", "status"):
        cols = ", ".join(f"NULL::VARCHAR AS {c}" for c in _MEMORY_COLS)
        return (f"SELECT *, {cols}, NULL::BOOLEAN AS superseded FROM t1_memory WHERE false", [])
    return ("SELECT * FROM t1_memory WHERE status = 'Confirmed' AND grounds "
            "AND NOT list_contains(?::VARCHAR[], lower(COALESCE(subject, '')))",
            # Not `[""]`, the idiom elsewhere: a memory may have no subject,
            # and an empty hold list must not hold every row that has none.
            [held or ["\x00"]])


def _hash_expr(col: str) -> str:
    """SHA-256 the ref in-database, truncated to 16 hex chars (matches _hash_ref)."""
    return f"substr(sha256({col}), 1, 16)"


def _update_surface_log(summary: list[tuple[str, int]]) -> list[dict]:
    """Record when each zone first appeared on the surface.

    A client caches tools/list at connect, so a tool added afterwards is
    invisible to it until it reconnects — which is a thing to avoid asking for.
    The brief is a resource and is re-read, so it is where news belongs. Derived
    rather than hand-written: a changelog someone has to remember to update is a
    changelog that is wrong by the second week.

    Append-only and outside the projection, so a rebuild cannot forget history.
    """
    import datetime as _dt
    path = config.LEDGER / "surface-log.json"
    log = {}
    if path.exists():
        try:
            log = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            log = {}
    today = _dt.date.today().isoformat()

    # First run establishes a baseline instead of announcing that all 22 zones
    # are new. "Everything arrived today" is true of the log and false of the
    # surface, and a changelog that cries new about everything is ignored by the
    # second read.
    first_run = "_baseline" not in log
    if first_run:
        log["_baseline"] = today
    for zone, _ in summary:
        log.setdefault(zone, today)

    config.LEDGER.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(log, indent=1, sort_keys=True), encoding="utf-8")

    baseline = log["_baseline"]
    return [
        {"zone": z, "since": d}
        for z, d in sorted(log.items(), key=lambda kv: kv[1], reverse=True)
        if z != "_baseline" and d > baseline
    ]


def _write_receipt(out, manifest, held_folders, summary) -> None:
    receipt = {
        "content_guard": "served rows reproducing held text are dropped (>=30% 12-word shingle overlap)",
        "held_folders": sorted(held_folders),
        "held_zones": sorted(z for z, d in manifest["zones"].items() if d == "hold"),
        "published": {z: n for z, n in summary},
        "origin_ref": "sha256[:16] — no filenames published",
    }
    with open(out / "_receipt.json", "w", encoding="utf-8") as f:
        json.dump(receipt, f, indent=2)
    print(f"  receipt -> {out / '_receipt.json'}")
