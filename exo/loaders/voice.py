"""Block-level voice labels: who wrote which block of a page (ADR-0036).

Authorship used to be one verdict per page (`fetch_notion_writing.authorship`).
A page that holds two voices — his notes around a pasted Claude reply, a chat
transcript — could only be all his or all not. This module reads the labels
that let one page say both, and turns a page into SPANS: one per block, each
with a voice and a grounds flag. The span, not the page, is then the unit that
may or may not be read as his.

## The grammar

The same one the owner's site already renders, so a labeled block reads the
same in Notion, here and there. A labeled block is a QUOTE block whose first
line is a marker:

    [!<owner>] …                  his words, stated outright
    [!<owner>-edited] …           his edit of a draft that was not his
    [!claude] model · date · link Claude's words ([!ai] is an alias)
    [!quote] source               someone else's words

`<owner>` is the instance's `owner.voice` (exo.toml), the same label atoms
already carry. The rest of the first line is metadata, split on " · ". The
label covers that quote block and everything nested under it, and never a block
after it. A marker that is none of these is not guessed at: the block is
`unknown`, and the marker is recorded so the owner can see it.

## What an unlabeled block means

It depends on the page verdict, because a label may only ever NARROW what
counts as his (with the one exception below):

    human / unreviewed / ""   his — what it meant before labels existed
    ai                        claude
    mixed                     unknown: stored, never grounds, never quoted as his

## Verified [!owner]

A label is text anyone can type, including a model. On a human page a
[!owner] block is simply his. On a mixed or ai page it grounds only if its
words are found verbatim — whitespace and quote marks normalised, nothing else
— in his own chat turns (`t0_chat`, channel `his`) or in a human page. A label
that cannot be checked is held as `unknown`, with the claimed label and the
reason kept on the row.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from .. import config
from ..notes.sources.notion.blocks import LAYOUT

UNKNOWN = "unknown"
CLAUDE = "claude"
QUOTE = "quote"

LABEL = re.compile(r"^\s*\[!(?P<layer>[^\]\s]+)\][ \t]*(?P<meta>[^\n]*)")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def owner() -> str:
    return config.OWNER_VOICE


def layer_voice(layer: str) -> str | None:
    """The voice a written marker names, or None for a marker nobody defined."""
    lay = (layer or "").strip().lower()
    own = owner().lower()
    if lay == own:
        return owner()
    if lay == f"{own}-edited":
        return f"{owner()}-edited"
    if lay in (CLAUDE, "ai"):
        return CLAUDE
    if lay == QUOTE:
        return QUOTE
    return None


def parse_label(text: str) -> dict | None:
    """{layer, voice, meta, model, date, link, quote_source, rest} or None.

    `rest` is the block's text after the marker line — the words the label is
    about. `voice` is None when the marker is not one of the grammar's."""
    m = LABEL.match(text or "")
    if not m:
        return None
    layer, meta = m.group("layer"), m.group("meta").strip()
    voice = layer_voice(layer)
    rest = (text or "")[m.end():].lstrip("\n")
    parts = [p.strip() for p in meta.split("·")] if meta else []
    date = next((p for p in parts if _DATE.match(p)), "")
    link = next((p for p in parts if p.startswith(("http://", "https://"))), "")
    other = [p for p in parts if p and p not in (date, link)]
    return {
        "layer": layer, "voice": voice, "meta": meta, "date": date, "link": link,
        "model": other[0] if voice == CLAUDE and other else "",
        "quote_source": meta if voice == QUOTE else "",
        "rest": rest,
    }


def _subtree(node: dict) -> str:
    lines = [node.get("text") or ""]
    for kid in node.get("children") or []:
        lines.append(_subtree(kid))
    return "\n".join(x for x in lines if x.strip())


def _has_label(node: dict) -> bool:
    if node.get("type") == "quote" and LABEL.match(node.get("text") or ""):
        return True
    return any(_has_label(k) for k in node.get("children") or [])


def labeled(nodes: list | None) -> bool:
    return any(_has_label(n) for n in nodes or [])


def _walk(nodes: list):
    """(node, label | None, text) per span, in page order."""
    for n in nodes or []:
        kind = n.get("type", "")
        if kind in LAYOUT:
            yield from _walk(n.get("children") or [])
            continue
        lab = parse_label(n.get("text") or "") if kind == "quote" else None
        if lab is not None:
            parts = [lab["rest"]] + [_subtree(k) for k in n.get("children") or []]
            yield n, lab, "\n\n".join(p for p in parts if p.strip())
        elif any(_has_label(k) for k in n.get("children") or []):
            # A labeled quote nested under an ordinary block: the block's own
            # line is one span, and its children are walked for theirs.
            yield n, None, n.get("text") or ""
            yield from _walk(n.get("children") or [])
        else:
            yield n, None, _subtree(n)


def default_voice(verdict: str) -> str:
    if verdict == "ai":
        return CLAUDE
    if verdict == "mixed":
        return UNKNOWN
    return owner()        # human, unreviewed, or no verdict: as before labels


AUTHOR = {CLAUDE: "machine", QUOTE: "external", UNKNOWN: "machine"}


def author_of(voice: str) -> str:
    return AUTHOR.get(voice, "human")


def spanned(page: dict, verdict: str) -> bool:
    """Does this page get spans? Labeled pages, and every mixed page.

    Everything else — an unlabeled human or ai page, or one cached before block
    structure was kept — reads exactly as it did before labels: one note row,
    page-level author and grounds."""
    return verdict == "mixed" or labeled(page.get("blocks"))


def page_spans(page: dict, verdict: str, verify=None) -> list[dict]:
    """Spans for one page, or [] when the page is not `spanned`.

    `verify(text) -> bool` decides a [!owner] label on a mixed or ai page; with
    none given, such a label cannot be checked and the block is `unknown`."""
    if not spanned(page, verdict):
        return []
    nodes = page.get("blocks")
    if nodes is None:
        # Cached before blocks were kept: the whole body is one block nobody
        # can attribute. A mixed page stops grounding either way (ADR-0036).
        body = page.get("body") or ""
        return [_span("", 0, UNKNOWN, body, None, flag="no block structure cached")] \
            if body.strip() else []
    base = default_voice(verdict)
    own = owner()
    out: list[dict] = []
    for n, lab, text in _walk(nodes):
        if not text.strip():
            continue
        flag = ""
        verified = False
        if lab is None:
            voice = base
            if voice == UNKNOWN:
                flag = "unlabeled on a mixed page"
        elif lab["voice"] is None:
            voice, flag = UNKNOWN, f"unknown marker [!{lab['layer']}]"
        else:
            voice = lab["voice"]
        # `unreviewed` is a page the suspicion signals flagged: an owner label
        # there is checked like on a mixed or ai page, never taken on trust.
        if voice == own and lab is not None and verdict in ("mixed", "ai", "unreviewed"):
            verified = bool(verify and verify(text))
            if not verified:
                voice, flag = UNKNOWN, "owner label not found verbatim in his words"
        out.append(_span(n.get("id", ""), len(out), voice, text, lab, flag=flag,
                         verified=verified))
    return out


def _span(block_id: str, ordinal: int, voice: str, text: str, lab: dict | None, *,
          flag: str = "", verified: bool = False) -> dict:
    lab = lab or {}
    return {
        "block_id": block_id, "ordinal": ordinal, "voice": voice, "text": text,
        "label": lab.get("layer", ""), "meta": lab.get("meta", ""),
        "model": lab.get("model", ""), "date": lab.get("date", ""),
        "link": lab.get("link", ""), "quote_source": lab.get("quote_source", ""),
        "verified": verified, "flag": flag,
        "grounds": voice == owner(),
    }


# ─────────────────────────────── verification ───────────────────────────────

_QUOTES = str.maketrans({"‘": "'", "’": "'", "‚": "'", "‛": "'",
                         "“": '"', "”": '"', "„": '"', "‟": '"',
                         "′": "'", "″": '"'})
_WS = re.compile(r"\s+")


def norm(s: str) -> str:
    """Whitespace and quote marks only. Anything looser would let a paraphrase
    through, and a paraphrase of his words is not his words."""
    s = unicodedata.normalize("NFKC", s or "").translate(_QUOTES)
    return _WS.sub(" ", s).strip()


def chat_turns(path: Path | None = None) -> list[str]:
    """His chat turns, whole, from `t0_chat` (channel `his`).

    Read from the zone's parquet directly: t0_chat is grounds=false, so the
    wall (`read_source`) hides it from derivation by design, and this is a
    loader asking "did he say this", not a derivation reading it as source.
    `exo chatindex` writes the zone; T1 runs after it, so when the zone exists
    it is there to read. When it does not, nothing verifies against chat and
    an uncheckable label stays `unknown` — fail safe.
    """
    p = path or (config.T0 / "chat.parquet")
    if not p.exists():
        return []
    import pyarrow.parquet as pq
    t = pq.read_table(p)
    cols = set(t.column_names)
    if not {"channel", "text"} <= cols:
        return []
    chan = t.column("channel").to_pylist()
    text = t.column("text").to_pylist()
    ref = t.column("origin_ref").to_pylist() if "origin_ref" in cols else [""] * len(text)
    turn = t.column("turn").to_pylist() if "turn" in cols else list(range(len(text)))
    # A long turn is stored as consecutive chunks cut at line ends; joined back
    # in order they are the turn again, once whitespace is normalised.
    whole: dict[tuple, list[str]] = {}
    for c, x, r, n in zip(chan, text, ref, turn):
        if c == "his" and x:
            whole.setdefault((r, n), []).append(x)
    return ["\n".join(v) for v in whole.values()]


# A paragraph shorter than this cannot be verified: "That makes sense." or
# "Yes, exactly." turns up somewhere in any large corpus of his words by
# chance, so a short owner-labeled paragraph stays `unknown` (fail safe).
MIN_VERIFY_CHARS = 30
MIN_VERIFY_WORDS = 5


def verifiable(p: str) -> bool:
    return len(p) >= MIN_VERIFY_CHARS and len(p.split()) >= MIN_VERIFY_WORDS


class Verifier:
    """Is this text his, verbatim? Built once per index run, lazily.

    Every paragraph must be long enough to mean something (`verifiable`) and
    appear whole in his words; one short or unmatched paragraph fails the
    block."""

    def __init__(self, sources):
        self._sources = sources
        self._corpus: str | None = None

    def __call__(self, text: str) -> bool:
        if self._corpus is None:
            self._corpus = "\x00".join(norm(s) for s in self._sources() if s)
        paras = [norm(p) for p in re.split(r"\n\s*\n", text or "")]
        paras = [p for p in paras if p]
        return bool(paras) and all(verifiable(p) and p in self._corpus for p in paras)
