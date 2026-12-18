"""Phase 7b: the daily run's rules (tech-design 17 §5) with fake steps: order, Chrome retry, blocked pages, a failing
step, the model budget, the stop file, the lock and the schedule."""

from __future__ import annotations

import os
import random
import time
from datetime import datetime, timedelta

import pytest

from jobagent.config import DailySettings, NotifySettings
from jobagent.core.notify import notifier
from jobagent.workflow.daily import (
    BLOCKED,
    ORDER,
    READY,
    SIGNED_OUT,
    UNREACHABLE,
    DailyLock,
    RunLocked,
    StepBlocked,
    next_run,
    run_daily,
    summary_line,
)


def _steps(calls: list[str], fail: dict[str, BaseException] | None = None):
    def make(name):
        def fn():
            calls.append(name)
            if fail and name in fail:
                raise fail[name]
            return {"ok": name}

        return fn

    return {n: make(n) for n in ORDER if n not in ("learn", "bench")}  # learning and the bench: own tests


def _run(settings=None, *, browser=(READY, "signed in"), spent=lambda: 0.0, stop=lambda: None, fail=None):
    calls: list[str] = []
    sleeps: list[float] = []
    states = list(browser) if isinstance(browser, list) else None

    def check():
        return states.pop(0) if states else browser

    res = run_daily(
        settings or DailySettings(),
        steps=_steps(calls, fail),
        check_browser=check,
        spent_today=spent,
        stop_requested=stop,
        log=lambda m: None,
        sleep=sleeps.append,
    )
    return res, calls, sleeps


def test_all_steps_in_order_when_ready():
    res, calls, _ = _run()
    assert res.status == "done" and calls == [n for n in ORDER if n not in ("learn", "bench")]
    assert [s.status for s in res.steps] == ["done"] * (len(ORDER) - 2)


def test_chrome_unreachable_is_retried_then_browser_steps_skipped():
    res, calls, sleeps = _run(DailySettings(chrome_wait_minutes=2), browser=(UNREACHABLE, "connection refused"))
    assert sleeps == [60, 60]
    assert calls == ["match", "tailor"]  # matching and tailoring need no browser
    assert res.status == "partial" and "connection refused" in res.message
    assert {s.name: s.status for s in res.steps}["prepare"] == "skipped"


def test_chrome_comes_back_during_the_wait():
    res, calls, sleeps = _run(
        DailySettings(chrome_wait_minutes=5), browser=[(UNREACHABLE, "x"), (UNREACHABLE, "x"), (READY, "ok")]
    )
    assert sleeps == [60, 60] and calls == [n for n in ORDER if n not in ("learn", "bench")] and res.status == "done"


@pytest.mark.parametrize("state", [SIGNED_OUT, BLOCKED])
def test_signed_out_or_blocked_stops_before_any_step(state):
    res, calls, _ = _run(browser=(state, "checkpoint: verify it's you"))
    assert res.status == "blocked" and calls == [] and "LinkedIn needs you" in res.message


def test_blocked_during_a_step_stops_the_rest():
    res, calls, _ = _run(fail={"discover": StepBlocked("login wall")})
    assert calls == ["discover"] and res.status == "blocked" and res.steps[-1].status == "blocked"


def test_a_failing_step_does_not_cost_the_rest_of_the_day():
    res, calls, _ = _run(fail={"match": ValueError("no profile")})
    assert calls == [n for n in ORDER if n not in ("learn", "bench")] and res.status == "partial"
    assert {s.name: s.status for s in res.steps}["match"] == "failed"


def test_budget_stops_further_steps():
    spent = iter([0.0, 0.0, 0.2, 1.5, 1.5, 1.5, 1.5])  # preflight, discover, match, then over the cap
    res, calls, _ = _run(DailySettings(max_cost_usd=1.0), spent=lambda: next(spent))
    assert calls == ["discover", "match"] and res.status == "budget"
    res, calls, _ = _run(DailySettings(max_cost_usd=1.0), spent=lambda: 2.0)
    assert res.status == "budget" and calls == []


def test_stop_file_stops_the_run():
    res, calls, _ = _run(stop=lambda: "stop file present")
    assert res.status == "stopped" and calls == []


def test_lock_allows_one_run_and_takes_over_a_stale_one(tmp_path):
    path = tmp_path / "daily.lock"
    with DailyLock(path), pytest.raises(RunLocked):
        DailyLock(path).__enter__()
    assert not path.exists()
    path.write_text("{}")
    old = time.time() - 7 * 3600
    os.utime(path, (old, old))
    with DailyLock(path):  # a crashed run's lock
        assert path.exists()
    assert not path.exists()


def test_next_run_skips_weekends_and_adds_jitter():
    s = DailySettings(at="09:00", weekdays_only=True, jitter_minutes=20)
    friday_10 = datetime(2026, 12, 11, 10, 0)  # a Friday, after 09:00
    when = next_run(s, friday_10, random.Random(1))
    assert when.date() == datetime(2026, 12, 14).date()  # Monday
    assert timedelta(0) <= when - datetime(2026, 12, 14, 9, 0) <= timedelta(minutes=20)
    s0 = DailySettings(at="09:00", weekdays_only=False, jitter_minutes=0)
    assert next_run(s0, datetime(2026, 12, 12, 8, 0)) == datetime(2026, 12, 12, 9, 0)  # Saturday, before 09:00
    with pytest.raises(ValueError):
        DailySettings(at="25:00")


def test_summary_line_and_notifier_without_url():
    res, _, _ = _run()
    assert summary_line({"submitted": 2, "to_review": 4, "questions": 1}, res) == (
        "Job Agent: 2 sent · 4 to review · 1 question"
    )
    blocked, _, _ = _run(browser=(BLOCKED, "captcha"))
    assert summary_line({}, blocked) == "Job Agent: LinkedIn needs you: captcha"
    printed: list[str] = []
    send = notifier(NotifySettings(), lambda k: None, printed.append, platform="linux")
    assert send("hello") == {} and printed == ["Job Agent: hello"]  # nothing set up: only logged


def test_learning_runs_first_so_new_jobs_use_it():
    calls: list[str] = []
    steps = {n: (lambda n=n: calls.append(n) or {}) for n in ORDER}
    run_daily(
        DailySettings(),
        steps=steps,
        check_browser=lambda: (READY, "ok"),
        spent_today=lambda: 0.0,
        log=lambda m: None,
        sleep=lambda s: None,
    )
    assert calls[:3] == ["learn", "discover", "match"]
