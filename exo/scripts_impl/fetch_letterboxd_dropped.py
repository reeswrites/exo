"""`exo fetch-letterboxd-dropped` — the films started and not finished, into Exo-owned raw/.

Letterboxd has no "did not finish" status. Members keep one as a plain list, and
the owner names theirs with LETTERBOXD_DROPPED_LIST (the slug in the list's URL,
`letterboxd.com/<user>/list/<slug>/`). Without it, a film abandoned twenty
minutes in is in no export and no feed, so "have I seen X?" answered "not in the
record" and an assistant recommended it back (ADR-0043).

**A list is a state, not a window.** Unlike the diary feed, the list page shows
every film on it, so the cache is rewritten whole each run, the way
`fetch-goodreads` rewrites its shelves. A film taken off the list (finished after
all) leaves the cache, which is the point. The grow-only guard in `_fetch` does
not apply; two other guards do:

  - a parse to zero films is a markup change, not an emptied list, and leaves
    the cache alone;
  - a page that fails to load leaves the cache alone, because writing the pages
    that did load would quietly un-drop every film on the one that did not.

The list carries titles and nothing else: no date, no rating, no note. So none
is written. Read the page the same way `fetch-letterboxd-avg` reads film pages:
one public GET, stdlib only, no key.

Markup: each poster is an element carrying the film's link as a `data-*`
attribute (`data-item-link`, `data-target-link` or `data-film-link`, depending
on the generation of the page) and its name either as `data-item-name`
("Title (Year)") or `data-film-name`, else in the poster image's `alt`. All three
are tried, so a markup move degrades to one fallback rather than to zero films —
and zero is refused anyway.
"""
from __future__ import annotations

import html
import json
import os
import re

from .. import config
from . import _fetch

CACHE = "letterboxd-dropped-cache.json"
KEY = "films"
MAX_PAGES = 20  # 100 films a page; a runaway-loop backstop, not an expected limit

_TAG = re.compile(r"<(?:div|li|a|span)\b[^>]*?\bdata-(?:item|target|film)-link=\"/film/[^\"]+\"[^>]*>", re.S)
_ATTR = re.compile(r"([\w-]+)=\"([^\"]*)\"")
_IMG_ALT = re.compile(r"<img\b[^>]*?\balt=\"([^\"]*)\"", re.S)
_YEAR_SUFFIX = re.compile(r"^(.*\S)\s+\((\d{4})\)$")
_NEXT = re.compile(r"class=\"[^\"]*\bnext\b[^\"]*\"[^>]*href=|href=\"[^\"]*/page/\d+/\"[^>]*class=\"[^\"]*\bnext\b", re.S)
# Lookahead for a poster's <img>, which sits inside the element when no name
# attribute is on it. Bounded so a nameless poster cannot borrow the next one's.
_ALT_REACH = 800


def _split_year(name: str) -> tuple[str, str]:
    m = _YEAR_SUFFIX.match(name.strip())
    return (m.group(1), m.group(2)) if m else (name.strip(), "")


def _films(page: bytes) -> list[dict]:
    """`[{name, year, slug, letterboxd_uri}]` in list order, deduped on slug."""
    text = page.decode("utf-8", "replace")
    out: list[dict] = []
    seen: set[str] = set()
    for m in _TAG.finditer(text):
        attrs = {k: html.unescape(v) for k, v in _ATTR.findall(m.group(0))}
        link = (attrs.get("data-item-link") or attrs.get("data-target-link")
                or attrs.get("data-film-link") or "")
        slug = link.strip("/").split("/")[-1]
        if not slug or slug in seen:
            continue
        name = attrs.get("data-item-name") or attrs.get("data-film-name") or ""
        if not name:
            alt = _IMG_ALT.search(text, m.end(), m.end() + _ALT_REACH)
            name = html.unescape(alt.group(1)) if alt else ""
            name = re.sub(r"^Poster for\s+", "", name)
        title, year = _split_year(name)
        year = (attrs.get("data-film-release-year") or attrs.get("data-item-release-year")
                or year)
        if not title:
            continue
        seen.add(slug)
        out.append({"name": title, "year": year, "slug": slug,
                    "letterboxd_uri": f"https://letterboxd.com/film/{slug}/"})
    return out


def _has_next(page: bytes) -> bool:
    return bool(_NEXT.search(page.decode("utf-8", "replace")))


def run() -> int:
    user = os.environ.get("LETTERBOXD_USER", "").strip()
    slug = os.environ.get("LETTERBOXD_DROPPED_LIST", "").strip().strip("/")
    if not user or not slug:
        print("fetch-letterboxd-dropped: set LETTERBOXD_USER and LETTERBOXD_DROPPED_LIST "
              "(the slug of a public list of films you did not finish)")
        return 1

    cached, _blob = _fetch.read_cache(CACHE, KEY)
    films: list[dict] = []
    seen: set[str] = set()
    for n in range(1, MAX_PAGES + 1):
        url = f"https://letterboxd.com/{user}/list/{slug}/" + (f"page/{n}/" if n > 1 else "")
        try:
            page = _fetch.get(url)
        except Exception as exc:
            print(f"fetch-letterboxd-dropped: page {n} failed ({exc}) — cache left as it was "
                  f"({len(cached):,} films)")
            return 1
        got = [f for f in _films(page) if f["slug"] not in seen]
        for f in got:
            seen.add(f["slug"])
        films += got
        if not got or not _has_next(page):
            break

    if not films:
        print("fetch-letterboxd-dropped: the list parsed to zero films — treating that "
              "as a markup change, not an emptied list; cache left as it was")
        return 1

    path = config.EXPORTS / CACHE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"list": slug, KEY: films}, indent=1, ensure_ascii=False),
                    encoding="utf-8")
    gone = {f.get("slug") for f in cached} - seen
    print(f"  letterboxd-dropped: {len(films):,} films -> {path.name}"
          + (f"  ({len(gone)} left the list since the last run)" if gone else ""))
    return 0
