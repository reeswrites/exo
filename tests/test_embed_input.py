"""What the embedder reads (ADR-0038): normalized, contextual, capped — and
note-to-note similarity on best-matching chunks.

Synthetic only, no model: the normalizer is pure, and the scoring tests inject
vectors.
"""
from __future__ import annotations

import numpy as np

from exo import embed, t2
from exo.loaders import links as lk

S3 = ("https://prod-files-secure.s3.us-west-2.amazonaws.com/00000000-space/11111111-block/Untitled.png"
      "?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Content-Sha256=UNSIGNED-PAYLOAD"
      "&X-Amz-Credential=ASIA{cred}%2F20261202%2Fus-west-2%2Fs3%2Faws4_request"
      "&X-Amz-Date=20261202T{t}Z&X-Amz-Expires=3600&X-Amz-Signature={sig}&x-id=GetObject")


# ─────────────────────────────── normalize ───────────────────────────────

def test_an_image_becomes_its_alt_text_or_a_placeholder():
    assert embed.normalize("![a sketch of the loop](https://x.com/a.png)") == "a sketch of the loop"
    assert embed.normalize("![](https://x.com/a.png)") == "[image]"
    # Notion's default alt says nothing; neither does a filename.
    assert embed.normalize(f"![image]({S3.format(cred='A', t='1', sig='a')})") == "[image]"
    assert embed.normalize("![IMG_2041.HEIC](https://x.com/b)") == "[image]"


def test_a_link_keeps_its_words_and_names_its_domain():
    assert (embed.normalize("read [the essay](https://www.example.com/p/x?utm=1) today")
            == "read the essay (example.com) today")
    # A link whose text IS the URL says the domain once.
    assert embed.normalize("[https://example.com/a](https://example.com/a)") == "example.com"
    # A relative or internal link keeps its words only.
    assert embed.normalize("see [Beta](Beta.md)") == "see Beta"


def test_a_bare_url_becomes_its_domain_and_keeps_sentence_punctuation():
    assert (embed.normalize("via https://news.ycombinator.com/item?id=123. Then www.foo.org/x")
            == "via news.ycombinator.com. Then foo.org")
    assert embed.normalize("<https://example.com/a/b>") == "example.com"


def test_two_bodies_differing_only_in_the_s3_signature_embed_identically():
    a = f"![image]({S3.format(cred='AAA', t='080000', sig='0f1e2d')})\n\nwhat I actually wrote"
    b = f"![image]({S3.format(cred='BBB', t='081500', sig='9a8b7c')})\n\nwhat I actually wrote"
    assert a != b
    assert embed.embed_input(a) == embed.embed_input(b) == "[image]\n\nwhat I actually wrote"
    assert embed._key(embed.embed_input(a)) == embed._key(embed.embed_input(b))
    # and a bare signed URL is stable too
    assert embed.normalize(S3.format(cred="A", t="1", sig="a")) == embed.normalize(
        S3.format(cred="B", t="2", sig="b"))


def test_markdown_noise_goes_and_paragraph_and_list_breaks_stay():
    body = ("# A heading\n\n"
            "Some **bold** and _italic_ and `code`, snake_case stays, \\$5 unescaped.\n\n"
            "- [ ] a task\n* a bullet\n1. numbered\n\n"
            "| col a | col b |\n|---|:---:|\n| 1 | 2 |\n\n"
            "---\n\n"
            "> a quoted   line\n\n"
            "```python\nprint('x')\n```\n\n"
            "<aside>\ncallout text {color=\"gray_bg\"}\n</aside>\n\n"
            "an HTML <canvas> element is a word here")
    assert embed.normalize(body) == (
        "A heading\n\n"
        "Some bold and italic and code, snake_case stays, $5 unescaped.\n\n"
        "- a task\n- a bullet\n1. numbered\n\n"
        "col a · col b\n1 · 2\n\n"
        "a quoted line\n\n"
        "print('x')\n\n"
        "callout text\n\n"
        "an HTML <canvas> element is a word here")


def test_the_cap_applies_after_normalizing():
    url = S3.format(cred="A" * 400, t="1", sig="f" * 1500)
    body = f"![image]({url})\n\n" + "word " * 600
    raw_capped = body[:2000]
    assert "word" not in raw_capped                # the old cap kept only the URL
    got = embed.embed_input(body)
    assert len(got) == 2000 and got.startswith("[image]\n\nword word")


def test_normalize_never_touches_what_is_stored(monkeypatch):
    body = "![image](https://x.com/a.png?X-Amz-Signature=1)\n\nmy own words here, five plus"
    rows = [t2.Row(tier="t2", zone="atom", source="s", author="machine", grounds=False,
                   regenerable=True, id="a1", origin_ref="n",
                   payload={"title": "T", "voice": "v", "facet": "f", "text": body})]
    seen = {}
    monkeypatch.setattr(t2.embed, "embed_texts",
                        lambda texts: seen.setdefault("t", texts) and [[0.0]] * len(texts))
    t2.embed_atoms(rows)
    assert rows[0].payload["text"] == body          # stored verbatim
    assert seen["t"] == ["T\n\n[image]\n\nmy own words here, five plus"]


# ─────────────────────────── contextual atoms ───────────────────────────

def test_an_atom_is_embedded_under_its_note_title(monkeypatch):
    seen = {}
    monkeypatch.setattr(t2.embed, "embed_texts",
                        lambda texts: seen.setdefault("t", texts) and [[0.0]] * len(texts))
    mk = lambda title, text: t2.Row(tier="t2", zone="atom", source="s", author="machine",
                                    grounds=False, regenerable=True, id=text[:4], origin_ref="n",
                                    payload={"title": title, "voice": "v", "facet": "f", "text": text})
    t2.embed_atoms([mk("## On walking", "the **loop** matters more than the end"),
                    mk(None, "an atom from an untitled note")])
    assert seen["t"] == ["On walking\n\nthe loop matters more than the end",
                         "an atom from an untitled note"]


def test_atom_input_caps_after_adding_the_title():
    got = embed.atom_input("Title", "x" * 5000)
    assert len(got) == embed.CAP and got.startswith("Title\n\nxxx")


# ──────────────────────────── best-chunk scoring ────────────────────────────

def _unit(*rows):
    m = np.asarray(rows, dtype=np.float32)
    return m / np.linalg.norm(m, axis=1, keepdims=True)


def test_two_notes_score_their_best_matching_chunks_not_their_averages():
    # n1 and n2 share ONE paragraph (chunk direction e0) inside otherwise
    # unrelated notes; their whole-note vectors would sit far apart.
    nodes = ["n1", "n2", "n3"]
    owner = [0, 0, 0, 1, 1, 2]
    vecs = _unit([0, 1, 0, 0], [0, 0.9, 0.1, 0], [1, 0, 0, 0],      # n1
                 [1, 0.05, 0, 0], [0, 0, 1, 0],                     # n2
                 [0, 0, 0, 1])                                      # n3
    got = lk.similar_chunks(nodes, owner, vecs, k=5, floor=0.8)
    assert [(a, b) for a, b, _ in got] == [("n1", "n2")]
    assert got[0][2] == round(float(vecs[2] @ vecs[3]), 4)
    # deterministic, and independent of chunk order or block size
    shuffled = [5, 3, 0, 4, 1, 2]
    again = lk.similar_chunks(nodes, [owner[i] for i in shuffled], vecs[shuffled], k=5, floor=0.8,
                              block=1)
    assert again == got


def test_best_chunk_scoring_matches_one_vector_scoring_when_each_node_has_one_chunk():
    rng = np.random.default_rng(7)
    v = rng.normal(size=(40, 8)).astype(np.float32)
    v[1::2] = v[0::2] + 0.2 * v[1::2]
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    nodes = [f"n{i:02d}" for i in range(40)]
    assert (lk.similar_chunks(nodes, list(range(40)), v, k=3, floor=0.5, block=7)
            == lk.similar(nodes, v, k=3, floor=0.5))


def test_suggest_embeds_whole_notes_and_contextual_atoms_without_the_query_instruction():
    para = "a paragraph long enough to be its own atom here"

    def read_source(sql):
        if "t1_notes" in sql:
            return [("n/a", "a" * 32, "Alpha", f"{para}\n\nsomething else entirely in alpha"),
                    ("n/b", "b" * 32, "Beta", f"![image](https://x.com/i.png?X-Amz-Signature=9)\n\n{para}")]
        return []

    seen = []

    def fake_embed(texts):
        seen.extend(texts)
        # every chunk carrying the shared paragraph points one way
        return [[1.0, 0.0] if para in t else [0.0, 1.0] for t in texts]

    rows = lk.suggest(read_source, fake_embed)
    assert ("Alpha\n\n" + para) in seen and ("Beta\n\n" + para) in seen
    assert not any(embed.QUERY_INSTRUCTION in t or "X-Amz" in t for t in seen)
    assert [(r.payload["src"], r.payload["dst"]) for r in rows] == [("a" * 32, "b" * 32)]
    assert rows[0].payload["score"] == 1.0


def test_an_image_only_chunk_or_note_never_makes_a_suggestion():
    img = "![image](https://prod-files-secure.s3.amazonaws.com/a/b/c.png?X-Amz-Signature=deadbeef)"

    def read_source(sql):
        if "t1_notes" in sql:
            return [("n/a", "a" * 32, "Trip", f"{img}\n\nthe first note says one thing at length"),
                    ("n/b", "b" * 32, "Trip", f"{img}\n\nthe second note goes somewhere else"),
                    ("n/c", "c" * 32, "Trip", img)]
        return []

    seen = []

    def fake_embed(texts):
        seen.extend(texts)
        return [[1.0, 0.0] if "[image]" in t and "note" not in t else [0.0, 1.0] if "first" in t
                else [0.6, 0.8] for t in texts]

    rows = lk.suggest(read_source, fake_embed)
    assert "Trip\n\n[image]" not in seen and "[image]" not in seen
    assert not any(r.payload["src"] == "c" * 32 or r.payload["dst"] == "c" * 32 for r in rows)
