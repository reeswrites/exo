"""The owner's day is in the owner's zone; timestamps stay UTC (ADR-0037).

Every test freezes the clock at 11:30 pm US-Eastern on 2026-12-01, when the UTC
date is already 2026-12-02, and runs the process in UTC — what a GitHub Actions
runner is. A "today" taken from the UTC timestamp, or from the machine's zone
alone, says the 2nd; the owner is still on the 1st.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone

import pytest

from exo import config, item
from exo.loaders import t1_index

FROZEN_UTC = datetime(2026, 12, 2, 4, 30, tzinfo=timezone.utc)  # 11:30 pm EST on the 1st
OWNER_TODAY = "2026-12-01"
UTC_TODAY = "2026-12-02"


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return FROZEN_UTC.astimezone(tz) if tz is not None else \
            FROZEN_UTC.astimezone().replace(tzinfo=None)


def _set_machine_zone(monkeypatch, name: str) -> None:
    monkeypatch.setenv("TZ", name)
    time.tzset()


@pytest.fixture
def machine_utc(monkeypatch):
    """Run as a cloud runner does: the process zone is UTC. Restored afterwards."""
    _set_machine_zone(monkeypatch, "UTC")
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def frozen(tmp_path, monkeypatch, machine_utc):
    monkeypatch.setattr(config, "ITEMS", tmp_path / "items")
    monkeypatch.setattr(item, "datetime", _FrozenDatetime)
    monkeypatch.setattr(config, "TIMEZONE", "America/New_York")
    return tmp_path / "items"


def _glance(items_dir, name):
    return json.loads((items_dir / "_glance" / f"{name}.json").read_text())


# ── the helper ───────────────────────────────────────────────────────────────

def test_owner_day_uses_configured_zone_on_a_utc_machine(frozen):
    assert item.owner_day() == OWNER_TODAY
    assert item.owner_day("2026-12-02T04:30:00+00:00") == OWNER_TODAY
    assert item.owner_day("2026-12-02T04:30:00Z") == OWNER_TODAY
    assert item.owner_day("2026-12-02T04:30:00") == OWNER_TODAY  # naive = UTC


def test_unset_zone_falls_back_to_machine_zone(frozen, monkeypatch):
    monkeypatch.setattr(config, "TIMEZONE", "")
    assert config.owner_tz() is None
    assert item.owner_day() == UTC_TODAY           # machine is UTC
    _set_machine_zone(monkeypatch, "America/New_York")
    assert item.owner_day() == OWNER_TODAY         # machine is Eastern


def test_config_reads_owner_timezone_from_toml_and_env(monkeypatch):
    monkeypatch.setattr(config, "_CFG", {"owner": {"timezone": "America/New_York"}})
    assert config.setting("owner", "timezone") == "America/New_York"
    monkeypatch.setattr(config, "TIMEZONE", "America/New_York")
    assert str(config.owner_tz()) == "America/New_York"


def test_unknown_zone_fails_loudly(monkeypatch):
    monkeypatch.setattr(config, "TIMEZONE", "America/Nowhere")
    with pytest.raises(ValueError, match="America/Nowhere"):
        config.owner_tz()


# ── the sites ────────────────────────────────────────────────────────────────

def test_complete_habit_defaults_to_owner_day_and_keeps_utc_timestamp(frozen):
    hid = item.create_habit("Lift", "daily", iso_now="2026-08-10T09:00:00+00:00")["id"]
    rec = item.complete_habit(hid)
    assert rec["date"] == OWNER_TODAY
    assert rec["ts"].startswith("2026-12-02T04:30:00")   # the instant stays UTC
    # an explicit instant is placed on the owner's day too
    rec2 = item.complete_habit(hid, iso_now="2026-11-30T03:00:00+00:00")
    assert rec2["date"] == "2026-11-29"


def test_list_habits_streak_is_as_of_owner_day(frozen):
    hid = item.create_habit("Lift", "daily", iso_now="2026-08-10T09:00:00+00:00")["id"]
    item.complete_habit(hid, "2026-11-29")
    item.complete_habit(hid, "2026-11-30")
    # As of the 1st, today is still open (grace) -> 2. As of the UTC 2nd, the 1st
    # would be a miss and the streak would read 0.
    assert item.list_habits()[0]["streak"] == 2
    assert item.list_habits(as_of=UTC_TODAY)[0]["streak"] == 0
    r = next(r for r in t1_index.items() if r.id == hid)
    assert r.payload["streak"] == "2"


def test_glances_are_stamped_with_owner_day(frozen):
    item.create_task("t", iso_now="2026-08-10T09:00:00+00:00")
    item.create_habit("Lift", "daily", iso_now="2026-08-10T09:00:00+00:00")
    item.create_slot("Dinner", "recipes", iso_now="2026-08-10T09:00:00+00:00")
    item.build_glance()
    item.build_habit_glance()
    item.build_slot_glance()
    assert _glance(frozen, "task")["generatedAt"] == OWNER_TODAY
    assert _glance(frozen, "slot")["generatedAt"] == OWNER_TODAY
    habit = _glance(frozen, "habit")
    assert habit["generatedAt"] == OWNER_TODAY
    assert next(d for d in habit["week"] if d["isToday"])["date"] == OWNER_TODAY


def test_fill_slot_defaults_to_owner_day(frozen):
    sid = item.create_slot("Dinner", "recipes", iso_now="2026-08-10T09:00:00+00:00")["id"]
    assert item.fill_slot(sid, "recipe:x")["date"] == OWNER_TODAY


def test_created_is_owner_day(frozen):
    res = item.create_task("late night idea")
    fm = item._split_frontmatter((frozen / "task").glob("*.md").__next__().read_text())
    assert fm["created"] == OWNER_TODAY
    assert res["path"].split("/")[-1].startswith(OWNER_TODAY)
