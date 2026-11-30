# ADR-0031 — The agent changed; the data layer did not

Status: accepted · 2026-11-30 · amends [ADR-0013](0013-the-read-surface-is-a-data-layer.md) (title and §2)

## Context

ADR-0013 is titled "The read surface is a data layer, and Poke is the agent",
and its §2 names Poke as the thing that decides how an answer reaches the
owner. ADR-0028 already recorded that Poke is gone and its access revoked. The
agents in front of the surface now are Claude — in chat, in a coding agent, and
as the proactive day-planning agent (Claude Duet) that runs Kairos.

## Decision

**The agent named in ADR-0013 is now Claude / Claude Duet. Everything else in
ADR-0013 stands unchanged.** The surface is a data layer: it answers what is
true, ranks by relevance and never by preference, owes the agent an honest
account of its own shape, and leaves conveyance to the human — whether to link,
quote, summarise or stay quiet — to the agent. §4 stands too: feedback and
ranking live where the engines live, and ADR-0006 is not amended.

Read "Poke" in ADR-0013 as "the agent". Its arguments never depended on which
vendor that was; that was the point of them.

## Consequences

- No code changes. The brief and the tool descriptions already say "the owner"
  and "the agent", never a product name.
- ADR-0028's caps follow the caller, not this ADR. If a caller with an ungated
  outbound action connects, ADR-0028 says what moves; nothing here does.
