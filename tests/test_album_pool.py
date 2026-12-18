"""album_pool: a record already heard must never come back as unheard."""
import json

from exo import config
from exo.loaders import album_pool
from exo.provenance import Row
from exo.scripts_impl import fetch_album_pool as fap


def test_loose_forgives_editions_and_punctuation():
    base = album_pool.loose("Bladee", "Cold Visions")
    assert album_pool.loose("bladee", "Cold Visions (Deluxe)") == base
    assert album_pool.loose("Bladee", "Cold Visions [Explicit]") == base
    assert album_pool.loose("Aries", "WELCOME HOME - EP") == album_pool.loose("Aries", "Welcome Home")
    assert album_pool.loose("Bladee", "Crest") != base


def _scrobbles(monkeypatch, pairs):
    from exo.loaders import csv_sources
    monkeypatch.setattr(csv_sources, "lastfm", lambda: [
        Row(tier="t0", zone="music", source="lastfm", author="external",
            payload={"artist": a, "album": b, "track": "t"}) for a, b in pairs])


def test_loader_drops_heard_merges_sources_and_attaches_tags(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EXPORTS", tmp_path)
    _scrobbles(monkeypatch, [("Bladee", "Cold Visions")])
    (tmp_path / fap.CACHE).write_text(json.dumps({"entries": [
        {"key": "catalog\x1fbladee", "kind": "catalog", "name": "Bladee", "asked": "2026-09-29",
         "albums": [{"artist": "Bladee", "album": "Cold Visions (Deluxe)", "rank": 1},
                    {"artist": "Bladee", "album": "Crest", "rank": 2}]},
        {"key": "scene\x1frage", "kind": "scene", "name": "rage", "asked": "2026-09-29",
         "albums": [{"artist": "Bladee", "album": "Crest", "rank": 9},
                    {"artist": "Summrs", "album": "Fallen Raven", "rank": 5}]},
        {"key": "bladee\x1fcrest", "kind": "tags", "name": "Bladee", "album": "Crest",
         "status": "ok", "tags": ["drain", "2022"], "asked": "2026-09-29"},
    ]}))
    rows = {r.payload["album"]: r.payload for r in album_pool.load()}
    assert "Cold Visions (Deluxe)" not in rows, "a heard record leaked into the pool"
    assert rows["Crest"]["found_via"] == "back_catalog, scene"
    assert rows["Crest"]["scenes"] == "rage"
    assert rows["Crest"]["rank"] == 2
    assert rows["Crest"]["tags"] == "drain"          # the year is noise
    assert rows["Fallen Raven"]["tag_status"] == "pending"
    assert rows["Fallen Raven"]["artist_key"] == "summrs"


def test_pool_rows_are_not_grounds(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EXPORTS", tmp_path)
    _scrobbles(monkeypatch, [])
    (tmp_path / fap.CACHE).write_text(json.dumps({"entries": [
        {"key": "scene\x1frage", "kind": "scene", "name": "rage",
         "albums": [{"artist": "A", "album": "B", "rank": 1}]}]}))
    (row,) = album_pool.load()
    assert row.grounds is False and row.author == "external"


def test_artist_plays_counts_every_scrobble_on_the_worker_fold(tmp_path, monkeypatch):
    # The worker no longer counts plays per call — this column is the whole answer.
    monkeypatch.setattr(config, "EXPORTS", tmp_path)
    _scrobbles(monkeypatch, [("Bladee", "Cold Visions"), ("bladee", ""), ("Bladee ", "Crest"),
                             ("Ecco2k", "E")])
    (tmp_path / fap.CACHE).write_text(json.dumps({"entries": [
        {"key": "scene\x1frage", "kind": "scene", "name": "rage",
         "albums": [{"artist": "Bladee", "album": "Exeter", "rank": 1},
                    {"artist": "Summrs", "album": "Fallen Raven", "rank": 2}]}]}))
    rows = {r.payload["album"]: r.payload for r in album_pool.load()}
    assert rows["Exeter"]["artist_plays"] == 3, "album-less and case/space variants all count"
    assert rows["Fallen Raven"]["artist_plays"] == 0


def test_is_short_drops_singles_and_eps_on_evidence_only():
    ok = {"status": "ok"}
    assert album_pool.is_short("WELCOME HOME - EP")
    assert album_pool.is_short("Bounce - Single")
    assert album_pool.is_short("Night Drive (EP)")
    assert album_pool.is_short("Night Drive EP")
    assert album_pool.is_short("Bounce", tags=["screamo", "single"])
    assert album_pool.is_short("Bounce", {**ok, "tracks": 2, "seconds": 400})
    assert album_pool.is_short("Mind Killer", {**ok, "tracks": 6, "seconds": 900})
    # a ten-song, seventeen-minute record is an album, however short it runs
    assert not album_pool.is_short("Short LP", {**ok, "tracks": 10, "seconds": 1020})
    assert not album_pool.is_short("Full", {**ok, "tracks": 11, "seconds": 2400})
    # unknown is not short: no track list, or a track without a duration
    assert not album_pool.is_short("Unknown")
    assert not album_pool.is_short("Unknown", {"status": "none", "tracks": 0, "seconds": 0})
    assert not album_pool.is_short("Six", {**ok, "tracks": 6, "seconds": 0})
    # words that merely end in the letters are not markers
    assert not album_pool.is_short("Deep")
    assert not album_pool.is_short("Singles Club Anthems", {**ok, "tracks": 12, "seconds": 2700})


def test_loader_leaves_singles_out_of_the_pool(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "EXPORTS", tmp_path)
    _scrobbles(monkeypatch, [])
    (tmp_path / fap.CACHE).write_text(json.dumps({"entries": [
        {"key": "catalog\x1fact", "kind": "catalog", "name": "Act", "asked": "2026-12-01",
         "albums": [{"artist": "Act", "album": "Bounce", "rank": 1},
                    {"artist": "Act", "album": "Mind Killer", "rank": 2},
                    {"artist": "Act", "album": "Full Length", "rank": 3},
                    {"artist": "Act", "album": "Not Yet Asked", "rank": 4},
                    {"artist": "Act", "album": "Tagged One", "rank": 5}]},
        {"key": fap.info_key("Act", "Bounce"), "kind": "info", "name": "Act",
         "album": "Bounce", "status": "ok", "tracks": 1, "seconds": 180, "asked": "2026-12-01"},
        {"key": fap.info_key("Act", "Mind Killer"), "kind": "info", "name": "Act",
         "album": "Mind Killer", "status": "ok", "tracks": 3, "seconds": 0, "asked": "2026-12-01"},
        {"key": fap.info_key("Act", "Full Length"), "kind": "info", "name": "Act",
         "album": "Full Length", "status": "ok", "tracks": 10, "seconds": 2500, "asked": "2026-12-01"},
        {"key": "act\x1ftagged one", "kind": "tags", "name": "Act", "album": "Tagged One",
         "status": "ok", "tags": ["ep", "screamo"], "asked": "2026-12-01"},
    ]}))
    assert sorted(r.payload["album"] for r in album_pool.load()) == ["Full Length", "Not Yet Asked"]


def test_info_counts_tracks_and_only_sums_complete_durations(monkeypatch):
    replies = {
        "Two": {"album": {"tracks": {"track": [{"duration": 200}, {"duration": 180}]}}},
        "One": {"album": {"tracks": {"track": {"duration": 150}}}},
        "Gaps": {"album": {"tracks": {"track": [{"duration": 200}, {"duration": None}]}}},
        "Empty": {"album": {"tracks": {"track": []}}},
        "Missing": {"error": 6, "message": "Album not found"},
    }
    monkeypatch.setattr(fap, "_get", lambda p: replies[p["album"]])
    assert fap._info("k", "A", "Two") == ("ok", 2, 380)
    assert fap._info("k", "A", "One") == ("ok", 1, 150)
    assert fap._info("k", "A", "Gaps") == ("ok", 2, 0)
    assert fap._info("k", "A", "Empty") == ("none", 0, 0)
    assert fap._info("k", "A", "Missing") == ("none", 0, 0)
