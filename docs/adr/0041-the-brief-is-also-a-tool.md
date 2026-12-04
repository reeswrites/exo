# ADR-0041 — The brief is also a tool, because a client can always-allow a tool and not a resource

Date: 2026-12-04 · Status: accepted

## Context

The brief is the one artifact meant to be loaded before anything else: who the
owner is, hard constraints, rhythm, what the surface can answer. It has been an
MCP resource since the surface began (`exo://brief`), and the `initialize`
instructions told every client to read it first.

Hosted clients put a permission gate on every call they make to a connector, and
the setting that removes the gate — "always allow" — is per *tool*. Resources are
read through one generic resource reader that has no per-resource setting. So
the artifact whose whole job is to arrive unconditionally was the one call the
owner had to approve by hand at the start of every chat. A push that needs a
click every time is a pull with extra steps (ADR-0013).

ADR-0016 drew the line between tools and resources: a tool is a named question
whose answer depends on the record; a resource is a document with a stable
identity. The brief sits on that line — it is a document, and it is regenerated
from the record every publish — so the protocol does not settle which it is. The
client's permission model does.

## Decision

**The brief is served twice from one file: as the `exo://brief` resource, kept
as it is, and as a `brief` tool. The `initialize` instructions now point at the
tool.**

1. **Same bytes, one reader.** Both paths read `brief.md` from R2 through one
   function in `worker/src/index.js`; nothing new is generated. The tool returns
   the markdown raw, as one text block, not wrapped in the JSON envelope the
   engine's tools use — it is a document, not a row set — and a test pins that
   the two answers are byte-for-byte equal.
2. **No arguments.** The input schema is empty, and it does not get the `limit`
   every engine tool is given. Arguments are a surface to steer (ADR-0016); a
   tool with none has the same exposure as a resource read of a fixed URI.
   Stray arguments are ignored.
3. **Not in `TOOLS`.** It has no facets (ADR-0015), reads no D1 zone (ADR-0019),
   is not in `exo/toolzones.py` and is never filtered by `surface.json`
   (ADR-0020). Those all describe the engine's named questions over the
   projection; the brief is composed upstream from the projection and has none
   of them to declare. An instance that switched it off would have switched off
   the brief. It is listed first in `tools/list`, as the resource is first in
   `resources/list`.
4. **Annotated read-only.** It carries MCP's `annotations` with
   `readOnlyHint: true` — the protocol's field, not this repo's filing system,
   so the rule that `tools/list` exposes no facets still holds.
5. **Described as the first call.** "Call first, once per chat: who <owner> is,
   hard constraints, rhythm, and what this surface can answer." The owner's name
   comes from `OWNER_NAME`, as the instructions' does, so the engine names no
   one.
6. **Bounded and logged as before.** It skips `cap()`, as the resource always
   has: `brief.py` bounds it at publish (`MAX_BYTES`). Each call lands in
   `wh_audit` as tool `brief`.

## Consequences

- An owner sets `brief` to always allow once per client, and the brief stops
  asking.
- Clients connected before the deploy keep their cached tool list until they
  reconnect; until then they follow the old instructions and read the resource,
  which still works.
- `wh_audit` now shows how the brief is reached: `brief` versus
  `resources/read exo://brief`. If the resource stops being read, it can be
  retired later, as a separate decision.
- Bundle-free test: `worker/test/brief_tool.mjs`. `run.mjs` sets `brief` aside
  when comparing `tools/list` with `surface.json`.

## Alternatives

- **Resource only, and ask the owner to approve it every chat.** The status quo,
  and the reason for this change.
- **Make the brief an engine tool in `TOOLS`.** It would need facets, `reads`, a
  `toolzones.py` line and a domain, none of which mean anything for it, and a
  `[tools] disable` or a held zone could switch it off.
- **Drop the resource.** A client that pinned `exo://brief` would break on the
  day of the deploy, and some clients do read resources unprompted. Renaming a
  published address is a migration, not an edit.
