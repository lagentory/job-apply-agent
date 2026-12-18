"""Local time for people, UTC for storage: day bounds, display, the cap by local day, and match reasons."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime

import pytest

from jobagent.core.clock import day_bounds_utc, fmt_local, local_day_of, local_today, parse_utc
from jobagent.matching.match import decision_reason
from jobagent.programs.matcher import Gap, MatchResult


@pytest.fixture
def pacific():
    if not hasattr(time, "tzset"):
        pytest.skip("time.tzset is POSIX only (the Docker image); Windows uses the system zone")
    old = os.environ.get("TZ")
    os.environ["TZ"] = "America/Los_Angeles"  # UTC-8 in December (BC is UTC-7 all year from Nov 2026)
    time.tzset()
    yield
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    time.tzset()


def test_local_day_and_display_pacific(pacific):
    # 2026-12-09 01:30 UTC is still the evening of Dec 8 in Los Angeles (UTC-8).
    late = datetime(2026, 12, 9, 1, 30, tzinfo=UTC)
    assert local_today(late) == "2026-12-08"
    assert day_bounds_utc("2026-12-08") == ("2026-12-08 08:00:00", "2026-12-09 08:00:00")
    assert fmt_local("2026-12-09 01:30:00") == "2026-12-08 17:30 PST"
    assert local_day_of("2026-12-09T01:30:00.000+00:00") == "2026-12-08"


def test_parse_and_format_edge_cases():
    assert parse_utc("2026-12-08 21:23:47") == datetime(2026, 12, 8, 21, 23, 47, tzinfo=UTC)
    assert parse_utc("") is None and parse_utc(None) is None and parse_utc("soon") is None
    assert fmt_local(None) == "" and fmt_local("soon") == "soon"
    start, end = day_bounds_utc(local_today())
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    assert start <= now < end


def test_daily_cap_counts_your_local_day(make_user):
    from jobagent.browser.guards import DailyCap

    ctx, conn = make_user("alice")
    cap = DailyCap(conn, "alice", 5)
    start, end = day_bounds_utc(local_today())
    conn.execute(
        "INSERT INTO jobs (user_id, job_id, title, company, url, status) VALUES ('alice','j1','t','c','u','SUBMITTED')"
    )
    for i, at in enumerate((start, end)):  # the first instant of today counts; the first of tomorrow doesn't
        conn.execute(
            "INSERT INTO applications (id, user_id, job_id, mode, started_at, submitted_at) "
            "VALUES (?, 'alice', 'j1', 'review', ?, ?)",
            (f"a{i}", at, at),
        )
    conn.commit()
    assert cap.used_today() == 1


def test_skip_reason_line():
    r = MatchResult(
        decision="skip",
        score=30,
        summary="A sales role, not engineering.",
        gaps=[Gap(requirement="French", must_have=True), Gap(requirement="Go", must_have=False)],
    )
    assert decision_reason(r) == "A sales role, not engineering. | missing: French"
    assert decision_reason(MatchResult(decision="skip", score=10, summary="x" * 400)).endswith("…")
