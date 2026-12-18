"""Records heard outside Last.fm (fetch-heard) never come back as unheard.

Synthetic rows only: the Notion properties are hand-written API shapes.
"""
from __future__ import annotations

import json

from exo import config
from exo.loaders import album_pool
from exo.provenance import Row
from exo.scripts_impl import fetch_album_pool as fap
from exo.scripts_impl import fetch_heard as fh


def _page(album="Some Record", artist="Some Act", marked="2026-12-18", source="chat", pid="aa-bb"):
    return {"id": pid, "created_time": "2026-12-17T00:00:00.000Z", "properties": {
        "Album": {"type": "title", "title": [{"plain_text": album}]},
        "Artist": {"type": "rich_text", "rich_text": [{"plain_text": artist, "text": {"content": artist}}]},
        "Marked": {"type": "date", "date": {"start": marked} if marked else None},
        "Source": {"type": "select", "select": {"name": source}},
    }}


def test_a_row_is_read_from_properties():
    h = fh.parse(_page())
    assert h == {"page_id": "aabb", "artist": "Some Act", "album": "Some Record",
                 "marked": "2026-12-18", "source": "chat"}
    assert fh.parse(_page(marked=None))["marked"] == "2026-12-17"   # created date stands in
    assert fh.parse(_page(album="")) is None
    assert fh.parse(_page(artist="")) is None


def test_run_writes_the_cache_and_lets_a_small_store_shrink(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EXPORTS", tmp_path)
    monkeypatch.setenv("EXO_HEARD_DATABASE", "db-1")
    pages = [_page(album="One", pid="1"), _page(album="Two", pid="2"),
             {**_page(album="Gone", pid="3"), "in_trash": True}]
    monkeypatch.setattr(fh.api, "_paged", lambda *a, **k: iter(pages))
    assert fh.run() == 0
    rows = json.loads((tmp_path / fh.CACHE).read_text())[fh.KEY]
    assert [r["album"] for r in rows] == ["One", "Two"]
    # deleting a row is how a mark is undone: a two-row store may become one
    pages[:] = [_page(album="One", pid="1")]
    assert fh.run() == 0
    assert len(json.loads((tmp_path / fh.CACHE).read_text())[fh.KEY]) == 1


def test_run_refuses_a_big_store_halving(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EXPORTS", tmp_path)
    monkeypatch.setenv("EXO_HEARD_DATABASE", "db-1")
    (tmp_path / fh.CACHE).write_text(json.dumps({fh.KEY: [
        {"artist": "A", "album": str(i)} for i in range(20)]}))
    monkeypatch.setattr(fh.api, "_paged", lambda *a, **k: iter([_page()]))
    assert fh.run() == 1
    assert len(json.loads((tmp_path / fh.CACHE).read_text())[fh.KEY]) == 20


def test_pool_drops_records_heard_elsewhere_on_the_loose_key(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EXPORTS", tmp_path)
    from exo.loaders import csv_sources
    monkeypatch.setattr(csv_sources, "lastfm", lambda: [
        Row(tier="t0", zone="music", source="lastfm", author="external",
            payload={"artist": "Other", "album": "Played", "track": "t"})])
    (tmp_path / fap.CACHE).write_text(json.dumps({"entries": [
        {"key": "scene\x1fscreamo", "kind": "scene", "name": "screamo",
         "albums": [{"artist": "Some Act", "album": "Some Record (Deluxe)", "rank": 1},
                    {"artist": "Some Act", "album": "Another Record", "rank": 2}]}]}))
    assert len(album_pool.load()) == 2          # no store yet: subtracts nothing
    (tmp_path / fh.CACHE).write_text(json.dumps({fh.KEY: [fh.parse(_page())]}))
    assert [r.payload["album"] for r in album_pool.load()] == ["Another Record"]
