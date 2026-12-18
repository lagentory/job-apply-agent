"""Your time zone without .env: Settings → Daily run → Time zone wins, then TZ in .env, else the browser's zone is
saved the first time you open the web app (core/clock.py, POST /api/time-zone)."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from jobagent.core import clock
from jobagent.core.clock import apply_time_zone, time_zone_source, valid_time_zone
from jobagent.core.user_settings import SettingsError, save_settings
from jobagent.workflow.schedule import DailySchedule


@pytest.fixture
def no_env_tz(monkeypatch):
    """As if the container started without TZ; the process zone is put back afterwards."""
    old = os.environ.get("TZ")
    monkeypatch.setattr(clock, "_STARTED_TZ", "")
    yield
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    if hasattr(time, "tzset"):
        time.tzset()
    clock._applied = False


def test_time_zone_names() -> None:
    assert valid_time_zone("America/Vancouver") and valid_time_zone("UTC")
    assert not valid_time_zone("") and not valid_time_zone("Mars/Base 1") and not valid_time_zone("../etc/passwd")


def test_settings_win_over_env_and_nothing_means_the_machine_zone(monkeypatch) -> None:
    monkeypatch.setattr(clock, "_STARTED_TZ", "America/Toronto")
    assert time_zone_source("America/Vancouver") == ("America/Vancouver", "settings")
    assert time_zone_source("") == ("America/Toronto", "env")
    monkeypatch.setattr(clock, "_STARTED_TZ", "")
    assert time_zone_source("") == ("", "none")


def test_applying_a_zone_moves_today_and_clearing_it_goes_back(no_env_tz) -> None:
    if not hasattr(time, "tzset"):
        pytest.skip("time.tzset is POSIX only (the Docker image); Windows uses the system zone")
    os.environ.pop("TZ", None)
    time.tzset()
    assert apply_time_zone("Pacific/Kiritimati") == "settings"  # UTC+14
    assert datetime.now().astimezone().utcoffset() == timedelta(hours=14)
    apply_time_zone("")
    assert "TZ" not in os.environ


def test_settings_page_checks_the_name(make_user, root: Path) -> None:
    ctx, _ = make_user("alice")
    with pytest.raises(SettingsError, match="time zone"):
        save_settings(ctx, root, {"daily.time_zone": "Pacific Time"})
    assert save_settings(ctx, root, {"daily.time_zone": "America/Vancouver"}) == ["daily.time_zone"]


def test_the_browser_zone_is_saved_once_and_never_over_yours(make_user, root: Path, no_env_tz) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from jobagent.web.app import create_app

    from .test_web import _no_spawn

    make_user("alice")
    client = TestClient(create_app("alice", root, spawn=_no_spawn))
    csrf = {"X-CSRF-Token": client.get("/api/session").json()["csrf"]}
    assert not client.post("/api/time-zone", json={"time_zone": "not a zone"}, headers=csrf).json()["saved"]
    r = client.post("/api/time-zone", json={"time_zone": "America/Vancouver"}, headers=csrf).json()
    assert r == {"saved": True, "time_zone": "America/Vancouver"}
    # another browser (e.g. on a trip) doesn't change what is set
    assert not client.post("/api/time-zone", json={"time_zone": "Europe/Paris"}, headers=csrf).json()["saved"]
    field = next(
        f for s in client.get("/api/settings").json()["sections"] for f in s["fields"] if f["key"] == "daily.time_zone"
    )
    assert field["value"] == "America/Vancouver" and field["changed"]


def test_with_tz_in_env_the_browser_zone_is_not_saved(make_user, root: Path, monkeypatch) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from jobagent.web.app import create_app

    from .test_web import _no_spawn

    monkeypatch.setattr(clock, "_STARTED_TZ", "America/Toronto")
    make_user("alice")
    client = TestClient(create_app("alice", root, spawn=_no_spawn))
    csrf = {"X-CSRF-Token": client.get("/api/session").json()["csrf"]}
    assert not client.post("/api/time-zone", json={"time_zone": "America/Vancouver"}, headers=csrf).json()["saved"]


def test_the_daily_start_is_planned_again_when_the_zone_changes(make_user, monkeypatch) -> None:
    ctx, _ = make_user("alice")

    class Runner:
        def __init__(self):
            self.ctx = ctx

    plans: list[str] = []
    now = [datetime(2026, 12, 16, 7, 0)]

    def sleep(s):
        now[0] += timedelta(seconds=s)
        if len(plans) == 1:
            monkeypatch.setenv("TZ", "Pacific/Kiritimati")  # the browser's zone arrives while waiting
        if len(plans) == 2:
            raise SystemExit  # stop the endless loop

    sched = DailySchedule(Runner(), now=lambda: now[0], sleep=sleep, log=plans.append)
    with pytest.raises(SystemExit):
        sched.run_forever()
    assert len(plans) == 2 and all(p.startswith("Next daily run") for p in plans)
