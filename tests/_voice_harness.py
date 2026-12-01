"""The backward-compatibility harness for block voice labels (ADR-0036).

Shared by `test_voice_labels.py` and by the script that wrote the golden file
from the engine as it was before labels existed, so both sides run the SAME
steps: the Notion overlay over a fixed cache, then the atomizer over whatever
the overlay let ground. Nothing here may change once the golden file exists —
a change here is a change to what "byte-identical" is measured against.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

DATA = Path(__file__).parent / "data" / "voice_backcompat"
ARCHIVE = "a" * 32


def inputs() -> tuple[dict, list[dict]]:
    blob = json.loads((DATA / "input.json").read_text(encoding="utf-8"))
    return blob["cache"], blob["vault"]


def configure(config, root: Path, setenv) -> None:
    """Point the engine at an empty instance, the same way on both sides."""
    config.ROOT = root
    config.VAULT = root / "vault"
    config.setting = lambda s, k, d=None: d
    config.OWNER_VOICE = "ada"
    setenv("EXO_NOTION_WRITING_ADOPT", ARCHIVE)
    setenv("EXO_NOTION_WRITING_EXCLUDE", "Private")
    setenv("EXO_NOTION_WRITING_MIXED", "Research Log")
    os.environ.pop("EXO_NOTION_WRITING_SKIP", None)


def snapshot(cache: dict, vault: list[dict]) -> dict:
    """{"notes": [flat t1_notes rows], "atoms": [flat t2_atom rows]}."""
    from exo import t2
    from exo.loaders import notion_writing as nw
    from exo.provenance import Row

    rows = [Row(**v) for v in vault]
    out = nw.overlay(rows, json.loads(json.dumps(cache)))
    spans = nw.spans() if hasattr(nw, "spans") else []
    notes = [r.flat() for r in out]
    raw = sorted(((r.origin_ref, r.payload.get("title"), r.payload.get("folder"),
                   r.payload.get("body")) for r in out
                  if r.zone == "note" and r.grounds and r.payload.get("body")
                  and r.payload.get("note_type") != "refined"), key=lambda x: x[0])
    span_src = sorted(((s.origin_ref, s.payload["title"], s.payload["folder"],
                        s.payload["text"], s.payload["ordinal"], s.id) for s in spans
                       if s.grounds and s.payload["text"]),
                      key=lambda x: (x[0], x[4], x[5]))

    def read_source(q, params=None):
        if "FROM t1_notes" in q:
            return raw
        if "FROM t1_span" in q:
            return [x[:4] for x in span_src]
        raise AssertionError(q)

    saved = (t2.read_source, t2._ready, t2._ABOUT_ME_FOLDERS)
    t2.read_source, t2._ready, t2._ABOUT_ME_FOLDERS = read_source, (lambda *a: True), set()
    try:
        atoms = [r.flat() for r in t2.atomize()]
    finally:
        t2.read_source, t2._ready, t2._ABOUT_ME_FOLDERS = saved
    return {"notes": notes, "atoms": atoms}
