"""Per-step application log (apply.steps): recording, summaries, daily report, bench trajectory."""

from __future__ import annotations

from datetime import datetime

import pytest
from langgraph.errors import GraphInterrupt

from jobagent.apply import report
from jobagent.apply.steps import (
    StepRecorder,
    StepsRepo,
    by_application,
    counts,
    outcome,
    render_markdown,
    summarize,
)
from jobagent.bench.report import BenchResult, trajectory_warnings, verdict


class _Usage:
    def __init__(self):
        self.calls = self.cache_hits = 0
        self.cost_usd = 0.0


class _LM:
    def __init__(self):
        self.usage = _Usage()


class _Pacer:
    total_s = 0.0


def _rec(ctx, conn):
    lm, pacer = _LM(), _Pacer()
    return StepRecorder(StepsRepo(ctx, conn), "r1", lms=[lm, lm], pacer=pacer), lm, pacer


def test_recorder_writes_counts_time_and_cost_never_text(make_user):
    ctx, conn = make_user("alice")
    rec, lm, pacer = _rec(ctx, conn)
    state = {"job_id": "j1", "mode": "prepare", "app_id": "a1", "pages_seen": 2, "error_rounds": 0}

    def decide():
        lm.usage.calls += 2
        lm.usage.cost_usd += 0.003
        pacer.total_s += 1.5
        return {
            "decisions": [
                {"action": "fill", "source": "history", "value": "Yes", "field": {"label": "Secret question?"}},
                {"action": "fill", "source": "llm_inferred", "value": "text"},
                {"action": "ask", "source": None},
                {"action": "keep", "source": "linkedin"},
            ]
        }

    rec.run("decide", state, decide)
    rec.run("advance", state, lambda: {"error_rounds": 1, "step": {}})
    rows = StepsRepo(ctx, conn).for_job("j1")
    assert [r["node"] for r in rows] == ["decide", "advance"] and [r["seq"] for r in rows] == [1, 2]
    d = rows[0]
    assert (d["fields"], d["from_memory"], d["from_model"], d["asked"]) == (4, 1, 1, 1)
    assert d["model_calls"] == 2 and d["cost_usd"] == pytest.approx(0.003)  # the same LM twice counts once
    assert d["ms_pacing"] == 1500 and d["page"] == 2 and d["app_id"] == "a1" and d["run_id"] == "r1"
    assert rows[1]["outcome"] == "form_error" and rows[1]["form_errors"] == 1
    assert "Secret" not in str(rows) and "Yes" not in str(rows)


def test_interrupts_are_not_logged_and_errors_are(make_user):
    ctx, conn = make_user("alice")
    rec, _, _ = _rec(ctx, conn)

    def waits():
        raise GraphInterrupt(())

    def breaks():
        raise ValueError("boom")

    with pytest.raises(GraphInterrupt):
        rec.run("ask_user", {"job_id": "j1"}, waits)
    with pytest.raises(ValueError):
        rec.run("fill", {"job_id": "j1"}, breaks)
    rows = StepsRepo(ctx, conn).for_job("j1")
    assert [(r["node"], r["outcome"]) for r in rows] == [("fill", "error:ValueError")]


def test_a_broken_log_never_breaks_the_application(make_user):
    ctx, conn = make_user("alice")
    rec, _, _ = _rec(ctx, conn)
    conn.execute("DROP TABLE app_steps")
    assert rec.run("open", {"job_id": "j1"}, lambda: {"app_id": "a1"}) == {"app_id": "a1"}


def test_outcomes_and_counts():
    assert outcome("advance", {"stuck_rounds": 0}, {"stuck_rounds": 1}) == "stuck"
    assert outcome("advance", {}, {"step": {"is_review": True}}) == "review_page"
    assert outcome("advance", {}, {"step": {}, "pages_seen": 3}) == "next_page"
    assert outcome("record", {}, {"result": "HELD"}) == "held"
    assert outcome("gate", {}, {"approved": "you"}) == "cleared"
    assert counts("fill", {"decisions": [{"action": "fill", "value": "x"}, {"action": "keep"}]}, {})["filled"] == 1


def _app(rec, job, *nodes_outcomes):
    for node, out in nodes_outcomes:
        rec.run(node, {"job_id": job, "app_id": f"a-{job}", "pages_seen": out.pop("_page", 1)}, lambda o=out: o)


def test_summaries_report_and_bench_trajectory(make_user):
    ctx, conn = make_user("alice")
    rec, _, _ = _rec(ctx, conn)
    _app(
        rec,
        "1",
        ("open", {"app_id": "a-1"}),
        ("decide", {"decisions": []}),
        ("decide", {"decisions": []}),
        ("advance", {"step": {"is_review": True}}),
        ("record", {"result": "HELD"}),
    )
    _app(
        rec,
        "2",
        ("open", {"app_id": "a-2"}),
        ("decide", {"decisions": [{"action": "ask"}]}),
        ("record", {"result": "WAITING_FOR_USER"}),
    )
    _app(
        rec,
        "3",
        ("open", {"app_id": "a-3"}),
        ("advance", {"stuck_rounds": 1}),
        ("advance", {"stuck_rounds": 2}),
        ("record", {"result": "FAILED"}),
    )
    apps = {a.job_id: a for a in by_application(StepsRepo(ctx, conn).since("2000-01-01"))}
    assert apps["1"].reached_review and apps["1"].wasted == 1 and apps["1"].steps == 5
    assert apps["2"].asked == 1 and not apps["2"].reached_review
    assert apps["3"].retries == 2 and apps["3"].stopped_at == "record: failed"
    s = summarize(list(apps.values()))
    assert s["applications"] == 3 and s["reached_review"] == 1 and s["stuck_or_wasted"] == 2
    text = "\n".join(render_markdown(s))
    assert "Reached the review page (or sent): **1 of 3**" in text and "Where the others stopped" in text
    md = report.render("2026-12-11", [], open_questions=0, cap=30, cost_usd=0, user_id="alice", steps=s)
    assert "## How the applications went" in md
    assert "How the applications went" not in report.render(
        "2026-12-11", [], open_questions=0, cap=30, cost_usd=0, user_id="alice", steps={"applications": 0}
    )

    good = {"applications": 10, "reached_review": 9, "avg_steps": 10.0, "stuck_or_wasted": 0}
    bad = {"applications": 10, "reached_review": 6, "avg_steps": 14.0, "stuck_or_wasted": 2}
    assert len(trajectory_warnings(bad, good)) == 3 and trajectory_warnings(good, bad) == []
    assert trajectory_warnings({**bad, "applications": 3}, good) == []  # too few to compare
    r = BenchResult(datetime.now().isoformat(), ["trajectory"], None, previous={"trajectory": good}, trajectory=bad)
    verdict(r)
    assert r.verdict == "WARN" and any("review page" in x for x in r.reasons)


def test_prune_keeps_recent_rows(make_user):
    ctx, conn = make_user("alice")
    repo = StepsRepo(ctx, conn)
    for ts in ("2020-01-01 00:00:00", "2999-01-01 00:00:00"):
        repo.add(job_id="j", seq=1, node="open", started_at=ts, outcome="ok")
    assert repo.prune(180) == 1 and len(repo.for_job("j")) == 1
    assert repo.prune(0) == 0
