"""Embeddings — a content-addressed vector cache over text. Offline.

Vectors are bound to text BYTES, not to atoms: the cache keys on
`sha256(text)[:16]`, so any caller that produces the same text reuses the same
vector for free (and second-brain's cache is the same model, so the two can
converge later). A re-run only embeds genuinely new text.

Model: BAAI/bge-small-en-v1.5 via fastembed (ONNX, fully offline after the
one-time model download). 384-dim, float32, rounded to 6dp so cached vectors —
and therefore `wh verify` digests — are byte-stable.
"""
from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit

import pyarrow as pa
import pyarrow.parquet as pq

from . import config

MODEL = "BAAI/bge-small-en-v1.5"
DIMS = 384
VEC_PRECISION = 6
# fastembed's default batch pads every text in a batch to the longest one, so a
# big batch with one long span is catastrophically slow. 32 is second-brain's
# measured sweet spot (larger was 11-18x slower). Text is also capped upstream.
BATCH = 32
# Texts embedded between cache writes, so an interrupted run keeps its progress.
CHECKPOINT = 2000

_model = None

# Every corpus text is embedded at most this many characters, AFTER normalizing.
CAP = 2000

# BGE's own instruction for short-query → passage retrieval. It belongs on a
# short query only, never on corpus text and never on either side of a
# passage ↔ passage comparison (note ↔ note, atom ↔ atom): both sides of those
# are passages, and the instruction would put one of them in a different place.
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "


# ───────────────────────── embedding input ─────────────────────────
# What the model reads is NOT what is stored. A stored body or atom stays
# exactly as the owner wrote it; `normalize` only shapes the string handed to
# the embedder, so markup and URLs stop standing in for prose (ADR-0038).

_IMAGE = re.compile(r"!\[([^\]\n]*)\]\(\s*<?([^)\s>]*)>?(?:\s+\"[^\"]*\")?\s*\)")
_LINK = re.compile(r"\[([^\]\n]+)\]\(\s*<?([^)\s>]*)>?(?:\s+\"[^\"]*\")?\s*\)")
_AUTOLINK = re.compile(r"<(https?://[^>\s]+)>")
_BARE_URL = re.compile(r"\b(?:https?://|www\.)[^\s<>()\[\]\"'`]+")
_IFRAME = re.compile(r"<iframe\b[^>]*>(?:\s*</iframe>)?", re.I)
# Notion export block tags and color annotations. Deliberately a short list:
# prose names HTML elements (`<canvas>`, `<video>`), and those are words.
_NOTION_TAG = re.compile(
    r"</?(?:aside|details|summary|empty-block|callout|columns?|toggle|mention-[a-z]+|page|database)\b[^>]*/?>",
    re.I)
_NOTION_COLOR = re.compile(r"\s*\{\s*color=\"[^\"]*\"\s*\}")
_HEADING = re.compile(r"^\s{0,3}#{1,6}(?:\s+|$)")
_QUOTE = re.compile(r"^(?:\s*>\s?)+")
_TASK = re.compile(r"^(\s*(?:[-*+]|\d+[.)])\s+)\[[ xX]\]\s*")
_BULLET = re.compile(r"^(\s*)[*+](\s+)")
_RULE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_FENCE = re.compile(r"^\s*(?:```|~~~)")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
_STRONG = re.compile(r"(\*\*|__|~~)(?=\S)(.+?)(?<=\S)\1")
_EM = re.compile(r"(?<![\w*])([*_])(?=\S)([^*_\n]+?)(?<=\S)\1(?![\w*])")
_CODE = re.compile(r"`+([^`\n]*)`+")
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!$|<>~])")
_SPACES = re.compile(r"[ \t\u00a0]+")
_IMAGE_ALT_NOISE = re.compile(r"^(?:image|img|photo|picture|screenshot)?$|\.(?:png|jpe?g|gif|webp|heic|svg)$", re.I)


def _domain(url: str) -> str:
    u = url.strip()
    if u.lower().startswith("www."):
        u = "http://" + u
    try:
        host = urlsplit(u).hostname or ""
    except ValueError:
        host = ""
    return host[4:] if host.startswith("www.") else host


def _image(m: re.Match) -> str:
    alt = m.group(1).strip()
    return "[image]" if _IMAGE_ALT_NOISE.search(alt) else alt


def _link(m: re.Match) -> str:
    text, url = m.group(1).strip(), m.group(2)
    dom = _domain(url) if re.match(r"(?i)https?://|www\.", url) else ""
    if not dom:
        return text
    if re.match(r"(?i)https?://|www\.", text) or text.lower() in (dom, "www." + dom):
        return dom
    return f"{text} ({dom})"


def _bare(m: re.Match) -> str:
    """A bare URL → its domain, keeping sentence punctuation it swallowed."""
    url = m.group(0)
    core = url.rstrip(".,;:!?")
    return _domain(core) + url[len(core):]


def _line(line: str) -> str:
    """One line of markup → its words. Empty means the line was only syntax."""
    if _RULE.match(line) or _TABLE_SEP.match(line):
        return ""
    line = _QUOTE.sub("", line)
    line = _HEADING.sub("", line)
    line = _TASK.sub(r"\1", line)
    line = _BULLET.sub(r"\1-\2", line)
    stripped = line.strip()
    if stripped.startswith("|") or stripped.endswith("|") and stripped.count("|") >= 2:
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        line = " · ".join(c for c in cells if c)
    for _ in range(2):                     # nested **_x_**
        line = _STRONG.sub(r"\2", line)
    line = _EM.sub(r"\2", line)
    line = _CODE.sub(r"\1", line)
    line = _ESCAPE.sub(r"\1", line)
    return _SPACES.sub(" ", line).strip()


def normalize(text: str) -> str:
    """The string the embedder reads for `text`. Never stored, never shown.

    Images become their alt text (or `[image]`), links `text (domain)`, bare
    URLs their domain; heading marks, emphasis, table pipes, fences, quote
    markers and Notion export tags go. Paragraph breaks (a blank line) and
    line breaks inside a block (lists) survive; runs of whitespace collapse.

    The URL rule is also what makes the content-addressed cache hold: Notion
    re-signs its S3 image links on every fetch, so a body that embedded its
    URL was a new string — and a fresh embed — every night.
    """
    if not text:
        return ""
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    s = _IFRAME.sub("[embed]", s)
    s = _NOTION_TAG.sub("", s)
    s = _NOTION_COLOR.sub("", s)
    s = _IMAGE.sub(_image, s)
    s = _LINK.sub(_link, s)
    s = _AUTOLINK.sub(lambda m: _domain(m.group(1)), s)
    s = _BARE_URL.sub(_bare, s)
    blocks: list[list[str]] = [[]]
    for raw in s.split("\n"):
        if not raw.strip():
            if blocks[-1]:
                blocks.append([])
            continue
        if _FENCE.match(raw):
            continue
        line = _line(raw)
        if line:
            blocks[-1].append(line)
    return "\n\n".join("\n".join(b) for b in blocks if b)


def embed_input(text: str, cap: int = CAP) -> str:
    """normalize, THEN cap — so the budget is spent on words, not on a URL."""
    return normalize(text)[:cap]


def atom_input(title: str | None, text: str, cap: int = CAP) -> str:
    """A contextual atom: the note's title, a blank line, the atom. A paragraph
    cut out of its note loses what it is about; the title gives it back. The
    stored atom text is untouched."""
    t = (title or "").strip()
    return embed_input(f"{t}\n\n{text}" if t else text, cap)


def _get_model():
    global _model
    if _model is None:
        from fastembed import TextEmbedding
        _model = TextEmbedding(MODEL)
    return _model


def _key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _load_cache() -> dict[str, list[float]]:
    if not config.EMBED_CACHE.exists():
        return {}
    t = pq.read_table(config.EMBED_CACHE)
    return dict(zip(t.column("key").to_pylist(), t.column("vec").to_pylist()))


def _save_cache(cache: dict[str, list[float]]) -> None:
    config.ensure_dirs()
    t = pa.table({"key": list(cache.keys()), "vec": list(cache.values())})
    pq.write_table(t, config.EMBED_CACHE)


def embed_query(text: str) -> list[float]:
    """Embed one ephemeral string (a search query) WITHOUT touching the
    content-addressed cache. Queries aren't corpus text — caching them would
    bloat the cache with strings that never recur. Same model, same rounding, so
    a query vector is directly comparable to cached corpus vectors.

    The query is NOT normalized: a typed query has no export markup, and the
    read surface (Workers AI) embeds its queries raw, so the two stay alike.
    Nor does it carry QUERY_INSTRUCTION: note and atom search were tuned
    without it (ADR-0038 records why that is left alone)."""
    model = _get_model()
    vec = next(iter(model.embed([text], batch_size=1, parallel=0)))
    return [round(float(x), VEC_PRECISION) for x in vec]


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Vectors for `texts`, in order. Embeds only cache misses, then persists."""
    cache = _load_cache()
    misses = [t for t in dict.fromkeys(texts) if _key(t) not in cache]  # unique, order-preserving
    if misses:
        model = _get_model()
        # batch_size caps padding waste; parallel=0 fans the encode across all
        # cores (fastembed's recommendation for large sets) — ~1 core does 11/s.
        #
        # Embedded in chunks, with the cache written after each one. Saving only
        # at the end meant a run killed partway (a CI job hitting its timeout on
        # a big batch of new text) kept none of its work, so the next run started
        # from zero and was killed at the same place: a loop that never ends.
        # A chunk is a few minutes of CPU at worst; the write is a second.
        for start in range(0, len(misses), CHECKPOINT):
            chunk = misses[start:start + CHECKPOINT]
            for text, vec in zip(chunk, model.embed(chunk, batch_size=BATCH, parallel=0)):
                cache[_key(text)] = [round(float(x), VEC_PRECISION) for x in vec]
            _save_cache(cache)
    return [cache[_key(t)] for t in texts]
