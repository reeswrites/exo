"""The didn't-finish list (ADR-0043): fetched whole, never half-written, and
loaded as films with status 'dropped' that do not re-mint anyone else's id.

No network: the list page is stubbed with hand-written markup in each of the
shapes Letterboxd has served posters in, because the failure this guards
against is a markup change.
"""
from __future__ import annotations

import json

import pytest

from exo.loaders import csv_sources
from exo.provenance import Row, stable_id
from exo.scripts_impl import _fetch, fetch_letterboxd_dropped as dropped

# Current markup: a react poster component with the name and year in one attribute.
REACT = b"""<ul class="poster-list">
<li class="posteritem"><div class="react-component" data-component-class="LazyPoster"
  data-item-name="Solaris (1972)" data-item-slug="solaris" data-item-link="/film/solaris/"></div></li>
<li class="posteritem"><div class="react-component" data-component-class="LazyPoster"
  data-item-name="Don&#039;t Look Now (1973)" data-item-slug="dont-look-now"
  data-item-link="/film/dont-look-now/"></div></li>
</ul>"""

# Older markup: slug and link on the poster, the name only in the image alt.
OLDER = b"""<ul class="poster-list">
<li class="poster-container"><div class="really-lazy-load poster film-poster"
  data-film-slug="mirror" data-target-link="/film/mirror/">
  <img src="x.png" alt="Mirror" /></div></li>
<li class="poster-container"><div class="really-lazy-load poster film-poster"
  data-film-slug="stalker" data-target-link="/film/stalker/" data-film-release-year="1979">
  <img src="x.png" alt="Poster for Stalker (1979)" /></div></li>
</ul>"""

PAGE1 = REACT + b'<div class="paginate-nextprev"><a class="next" href="/u/list/l/page/2/">Older</a></div>'
PAGE2 = OLDER


@pytest.fixture(autouse=True)
def exports(tmp_path, monkeypatch):
    d = tmp_path / "exports"
    d.mkdir()
    monkeypatch.setattr(_fetch.config, "EXPORTS", d)
    monkeypatch.setattr(dropped.config, "EXPORTS", d)
    monkeypatch.setattr(csv_sources.config, "EXPORTS", d)
    monkeypatch.setenv("LETTERBOXD_USER", "u")
    monkeypatch.setenv("LETTERBOXD_DROPPED_LIST", "l")
    return d


def _cache(exports):
    return json.loads((exports / dropped.CACHE).read_text())["films"]


# ─────────────────────────────── the parse ───────────────────────────────


def test_the_current_markup_gives_title_year_and_a_film_link():
    got = dropped._films(REACT)
    assert [(f["name"], f["year"]) for f in got] == [("Solaris", "1972"), ("Don't Look Now", "1973")]
    assert got[0]["letterboxd_uri"] == "https://letterboxd.com/film/solaris/"


def test_the_older_markup_falls_back_to_the_image_alt():
    got = dropped._films(OLDER)
    assert [(f["name"], f["year"]) for f in got] == [("Mirror", ""), ("Stalker", "1979")]


def test_a_page_without_posters_parses_to_nothing():
    assert dropped._films(b"<html><body>No films</body></html>") == []


# ─────────────────────────────── the fetch ───────────────────────────────


def test_every_page_is_read_and_the_cache_is_the_whole_list(exports, monkeypatch):
    urls = []

    def get(url):
        urls.append(url)
        return PAGE2 if url.endswith("page/2/") else PAGE1

    monkeypatch.setattr(_fetch, "get", get)
    assert dropped.run() == 0
    assert urls == ["https://letterboxd.com/u/list/l/", "https://letterboxd.com/u/list/l/page/2/"]
    assert [f["slug"] for f in _cache(exports)] == ["solaris", "dont-look-now", "mirror", "stalker"]


def test_a_film_taken_off_the_list_leaves_the_cache(exports, monkeypatch):
    (exports / dropped.CACHE).write_text(json.dumps({"films": [{"slug": "gone", "name": "Gone"}]}))
    monkeypatch.setattr(_fetch, "get", lambda _u: REACT)
    assert dropped.run() == 0
    assert "gone" not in {f["slug"] for f in _cache(exports)}, "a list is a state, not a window"


def test_a_parse_to_zero_leaves_the_cache_alone(exports, monkeypatch):
    (exports / dropped.CACHE).write_text(json.dumps({"films": [{"slug": "a", "name": "A"}]}))
    monkeypatch.setattr(_fetch, "get", lambda _u: b"<html></html>")
    assert dropped.run() == 1
    assert len(_cache(exports)) == 1


def test_a_failed_page_writes_nothing_rather_than_half_a_list(exports, monkeypatch):
    (exports / dropped.CACHE).write_text(json.dumps({"films": [{"slug": "mirror", "name": "Mirror"}]}))

    def get(url):
        if url.endswith("page/2/"):
            raise OSError("connection reset")
        return PAGE1

    monkeypatch.setattr(_fetch, "get", get)
    assert dropped.run() == 1
    assert [f["slug"] for f in _cache(exports)] == ["mirror"], "page 2's films must not be un-dropped"


def test_it_says_what_to_set_when_unconfigured(monkeypatch, capsys):
    monkeypatch.delenv("LETTERBOXD_DROPPED_LIST")
    assert dropped.run() == 1
    assert "LETTERBOXD_DROPPED_LIST" in capsys.readouterr().out


# ─────────────────────────────── the loader ───────────────────────────────


@pytest.fixture
def ratings_csv(tmp_path, monkeypatch):
    path = tmp_path / "letterboxd_ratings.csv"
    path.write_text("Date,Name,Year,Letterboxd URI,Rating\n"
                    "2024-01-05,Stalker,1979,https://boxd.it/x,5\n"
                    "2024-02-05,Mirror,1975,https://boxd.it/y,3\n")
    monkeypatch.setattr(csv_sources.config, "latest", lambda _p: path)
    return path


def _drop(exports, *films):
    (exports / dropped.CACHE).write_text(json.dumps({"films": [
        {"name": t, "year": y, "slug": t.lower(), "letterboxd_uri": f"https://letterboxd.com/film/{t.lower()}/"}
        for t, y in films]}))


def test_every_film_carries_a_status(ratings_csv):
    assert {r.payload["status"] for r in csv_sources.letterboxd()} == {"watched"}


def test_a_dropped_film_is_a_film_row_with_no_date_and_no_rating(exports, ratings_csv):
    _drop(exports, ("Solaris", "1972"))
    got = {r.payload["title"]: r for r in csv_sources.letterboxd()}
    s = got["Solaris"]
    assert s.payload["status"] == "dropped" and s.payload["rating"] == ""
    assert s.created is None and s.zone == "film" and s.source == "letterboxd"


def test_watched_wins_a_logged_film_on_the_list_stays_watched(exports, ratings_csv):
    _drop(exports, ("Mirror", "1975"))
    rows = csv_sources.letterboxd()
    mirror = [r for r in rows if r.payload["title"] == "Mirror"]
    assert len(mirror) == 1, "never duplicated"
    assert mirror[0].payload["status"] == "watched"
    assert mirror[0].payload["rating"] == "3" and mirror[0].created == "2024-02-05"


def test_status_does_not_change_a_films_id(exports, ratings_csv):
    before = {r.payload["title"]: r.id for r in csv_sources.letterboxd()}
    _drop(exports, ("Mirror", "1975"), ("Solaris", "1972"))
    after = {r.payload["title"]: r.id for r in csv_sources.letterboxd()}
    assert after["Mirror"] == before["Mirror"] and after["Stalker"] == before["Stalker"]
    # ...and it is the id the loader minted before either label existed.
    rows = csv_sources.letterboxd()
    stalker = next(r for r in rows if r.payload["title"] == "Stalker")
    ident = {k: v for k, v in stalker.payload.items() if k not in ("director", "status")}
    assert stalker.id == stable_id("letterboxd", "film", *[ident[k] for k in sorted(ident)])
    assert isinstance(stalker, Row)
