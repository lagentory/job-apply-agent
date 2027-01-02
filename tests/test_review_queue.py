"""Keeping Review stocked: the score floor follows your decisions, and how many jobs get prepared."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from jobagent.apply import review_queue as rq


def _job(conn, user, job_id, score, status="NEEDS_REVIEW", label=None, easy=1, posted=None, created=None):
    created = created or datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")  # fresh: old jobs are never prepared
    mj = json.dumps({"user_label": {"decision": label}} if label else {})
    conn.execute(
        "INSERT INTO jobs (user_id, job_id, url, title, status, match_score, match_json, easy_apply, posted_at, "
        "created_at, updated_at) VALUES (?, ?, '', ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            user,
            job_id,
            f"Job {job_id}",
            status,
            score,
            mj,
            easy,
            posted,
            created,
            created,
        ),
    )


def _ctx(ctx, **daily):
    import dataclasses

    app = ctx.app.model_copy(deep=True)
    for k, v in daily.items():
        setattr(app.daily, k, v)
    return dataclasses.replace(ctx, app=app)


def test_floor_goes_down_until_you_turned_jobs_down(make_user):
    ctx, conn = make_user("alice")
    # 55-59: you took 1 of 6, so the floor doesn't go below 60
    for i in range(5):
        _job(conn, "alice", f"s{i}", 56, status="SKIPPED", label="skip")
    _job(conn, "alice", "t0", 57, status="SUBMITTED")
    conn.commit()
    f = rq.review_floor(ctx, conn)
    assert f.floor == 60 and "60" in f.why
    conn.execute("DELETE FROM jobs")
    conn.commit()
    f = rq.review_floor(ctx, conn)  # no decisions: down to review_floor_min
    assert f.floor == 50 and "never below 50" in f.why


def test_floor_goes_up_when_you_turned_down_most_at_it(make_user):
    ctx, conn = make_user("alice")
    for i in range(5):  # 60-64: you turned down all 5
        _job(conn, "alice", f"s{i}", 61, status="SKIPPED", label="skip")
    for i in range(4):  # 65-69: you took 4 of 5
        _job(conn, "alice", f"k{i}", 66, status="SUBMITTED")
    _job(conn, "alice", "k9", 66, status="SKIPPED", label="skip")
    conn.commit()
    f = rq.review_floor(ctx, conn)
    assert f.floor == 65 and f.why.startswith("raised from 60") and "5 of 5" in f.why
    for i in range(3):  # now 65-69 is 4 of 8 taken: still fine; never above the Matcher's apply threshold
        _job(conn, "alice", f"z{i}", 67, status="SKIPPED", label="skip")
    conn.commit()
    assert rq.review_floor(ctx, conn).floor == 65


def test_slots_fill_review_to_target_best_first(make_user):
    ctx, conn = make_user("alice")
    ctx = _ctx(ctx, review_target=3, prepare_limit=10)
    for job_id, score in (("a", 80), ("b", 52), ("c", 66), ("d", 49)):
        _job(conn, "alice", job_id, score)
    _job(conn, "alice", "e", 90, easy=0)  # not Easy Apply: never prepared
    _job(conn, "alice", "x", 75, status="AWAITING_APPROVAL")
    conn.execute(
        "INSERT INTO reviews (id, user_id, job_id, app_id, packet_json, answers_hash, status, created_at, expires_at) "
        "VALUES ('r1', 'alice', 'x', NULL, '{}', 'h', 'pending', '2026-12-10 12:00:00', '2026-12-20 12:00:00')"
    )
    conn.commit()
    assert rq.waiting_in_review(ctx, conn) == 1
    assert rq.slots(ctx, conn) == 2
    assert rq.candidates(ctx, conn) == ["a", "c", "b"]  # floor 50 with no decisions, best first
    assert rq.slots(_ctx(ctx, review_target=0, prepare_limit=4), conn) == 4  # target = daily cap, capped per run
    assert rq.candidates(_ctx(ctx, prepare_review_min_score=0), conn) == []  # off: only Matched jobs


def test_review_holds_what_can_still_be_sent_today(make_user):
    from datetime import UTC, datetime

    ctx, conn = make_user("alice")
    ctx = _ctx(ctx, prepare_limit=50)
    ctx.app.run.daily_application_cap = cap = 15  # not the template's careful default of 5
    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    for i in range(3):  # sent today
        _job(conn, "alice", f"d{i}", 70, status="SUBMITTED")
        conn.execute(
            "INSERT INTO applications (id, user_id, job_id, mode, started_at, submitted_at, result) "
            "VALUES (?, 'alice', ?, 'approved', ?, ?, 'SUBMITTED')",
            (f"a{i}", f"d{i}", now, now),
        )
    conn.commit()
    assert rq.sent_today(ctx, conn) == 3
    assert rq.review_target(ctx, conn) == cap - 3 and rq.slots(ctx, conn) == cap - 3
    assert rq.review_target(_ctx(ctx, review_target=5), conn) == 5  # your smaller target wins
    assert rq.slots(_ctx(ctx, prepare_limit=4), conn) == 4


def test_posting_date_from_linkedins_relative_text():
    d = rq.posted_estimate("Posted 2 days ago", "2026-12-10 12:00:00")
    assert d.strftime("%Y-%m-%d %H") == "2026-12-08 12"
    assert rq.posted_estimate("Reposted 3 weeks ago", "2026-12-22 00:00:00").day == 1
    assert rq.posted_estimate(None, "2026-12-10 12:00:00").day == 10
    assert rq.posted_estimate("Posted 1 hour ago", None) is None


def test_matches_sort_by_score_or_by_day_then_score(make_user):
    from jobagent.web.actions import match_list

    ctx, conn = make_user("alice")
    _job(conn, "alice", "old_hi", 80, posted="Posted 5 days ago", created="2026-12-10 12:00:00")
    _job(conn, "alice", "new_lo", 55, posted="Posted 1 hour ago", created="2026-12-10 12:00:00")
    _job(conn, "alice", "new_hi", 70, posted="Posted 2 hours ago", created="2026-12-10 12:00:00")
    conn.commit()
    assert [j["job_id"] for j in match_list(ctx, conn, "NEEDS_REVIEW")] == ["old_hi", "new_hi", "new_lo"]
    by_day = match_list(ctx, conn, "NEEDS_REVIEW", "newest")
    assert [j["job_id"] for j in by_day] == ["new_hi", "new_lo", "old_hi"]
    assert by_day[0]["posted_day"] > by_day[2]["posted_day"]


class _Proc:
    def __init__(self):
        self.code = None

    def poll(self):
        return self.code


def test_review_refills_by_itself_without_a_click(make_user):
    from datetime import datetime

    from jobagent.web.actions import Runner

    ctx, conn = make_user("alice")
    ctx = _ctx(ctx, review_target=2, auto_prepare_minutes=30, auto_prepare_hours="08:00-21:00")
    for job_id, score in (("a", 80), ("b", 66), ("c", 58)):
        _job(conn, "alice", job_id, score)
    _job(conn, "alice", "m", 72, status="MATCHED")
    conn.commit()
    launched, procs = [], []

    def spawn(args, log, env):
        launched.append(args)
        procs.append(_Proc())
        return procs[-1]

    runner = Runner(ctx, spawn=spawn)
    day = datetime(2026, 12, 11, 10, 0)
    assert runner.auto_prepare(datetime(2026, 12, 11, 22, 0)) == "outside hours"
    assert runner.auto_prepare(day) == "preparing 2"
    # Matched first, then best score; the rest stand by as spares for closed jobs (they don't count)
    assert launched[-1][-10:] == ["--limit", "2", "--job", "m", "--job", "a", "--job", "b", "--job", "c"]
    assert runner.auto_prepare(day) == "busy"  # one run at a time
    procs[-1].code = 0
    assert runner.auto_prepare(day) == "preparing 2"  # same jobs still waiting: next ones, never twice a day
    assert launched[-1][-6:] == ["--limit", "2", "--job", "b", "--job", "c"]  # spares weren't marked as tried
    procs[-1].code = 0
    ctx.paths.stop_file.parent.mkdir(parents=True, exist_ok=True)
    ctx.paths.stop_file.write_text("", encoding="utf-8")
    assert runner.auto_prepare(day) == "paused"
    ctx.paths.stop_file.unlink()
    assert runner.auto_prepare(day) == "nothing to prepare"
    assert Runner(_ctx(ctx, auto_prepare_minutes=0), spawn=spawn).auto_prepare(day) == "off"
    assert "send" not in " ".join(" ".join(a) for a in launched) and all("prepare" in a for a in launched)


def test_closed_jobs_dont_use_up_a_place(make_user, monkeypatch):
    """A job found closed at the first step doesn't count toward --limit: the next one in line takes its place."""
    import contextlib

    from jobagent import cli
    from jobagent.browser.pages.easy_apply import NO_EASY_APPLY

    ctx, conn = make_user("alice")
    for job_id, score in (("a", 90), ("b", 85), ("c", 80), ("d", 75)):
        _job(conn, "alice", job_id, score, status="MATCHED")
    conn.commit()
    outcomes = {
        "a": {"result": "SKIPPED", "reason": NO_EASY_APPLY + ": the job is closed (no longer accepting applications)"},
        "b": {"result": "AWAITING_APPROVAL"},
        "c": {"result": "APPLIED_ELSEWHERE", "reason": "already applied"},
        "d": {"result": "AWAITING_APPROVAL"},
    }
    tried = []

    class _S:
        pass

    s = _S()
    s.ctx, s.conn, s.browser, s.channel = ctx, conn, None, None

    @contextlib.contextmanager
    def services(uid):
        yield s

    class _Session:
        capture = pacer = page = None

    @contextlib.contextmanager
    def session(*a, **k):
        yield _Session()

    def apply_one(graph, rt, *, job, **k):
        tried.append(job["job_id"])
        return outcomes[job["job_id"]]

    class _Gate:
        blocks_submits = False

    monkeypatch.setattr(cli, "open_services", services)
    monkeypatch.setattr(cli, "_safety_gate", lambda s: _Gate())
    monkeypatch.setattr(cli, "_offline_qa", lambda s: type("QA", (), {"fast_lm": None, "judge_lm": None})())
    monkeypatch.setattr(cli, "_base_resume", lambda s: None)
    monkeypatch.setattr(cli, "_skip_applied_by_you", lambda session, repo, rows: rows)
    monkeypatch.setattr(cli, "_qa_cost", lambda qa: 0.0)
    monkeypatch.setattr("jobagent.browser.session.open_session", session)
    monkeypatch.setattr("jobagent.workflow.apply_graph.apply_one", apply_one)
    monkeypatch.setattr("jobagent.workflow.apply_graph.build_graph", lambda cp: None)
    monkeypatch.setattr("jobagent.workflow.apply_graph.checkpointer_for", lambda p: None)
    results = cli._apply_run(job=None, limit=2, no_llm=True, no_tailor=True, mode="prepare", unattended=True)
    assert tried == ["a", "b", "c", "d"]  # a (closed) and c (applied by you) were replaced
    assert [j for j, r in results.items() if r == "AWAITING_APPROVAL"] == ["b", "d"]


def test_saved_jobs_from_a_remote_only_place_must_be_remote_unless_in_another_place(make_user):
    import json

    from jobagent.apply.review_queue import place_check

    ctx, _ = make_user("alice")
    ctx.paths.preferences.write_text(
        "search:\n  titles: [Engineer]\n  locations:\n  - Vancouver, BC\n"
        "  - {name: Canada, workplace_types: [remote]}\n  workplace_types: [remote, hybrid, onsite]\n",
        encoding="utf-8",
    )
    ok = place_check(ctx)
    canada = json.dumps({"location": "Canada (remote only)"})
    assert ok("remote", "Toronto, ON", canada)
    assert not ok("hybrid", "Toronto, ON", canada)
    assert not ok("onsite", "Greater Toronto Area, Canada", canada)
    assert ok("hybrid", "Vancouver, British Columbia, Canada", canada)  # in another place that allows it
    assert ok("onsite", "Toronto, ON", json.dumps({"location": "Vancouver, BC"}))  # found by an any-type place
    assert ok(None, "Toronto, ON", canada)  # unknown type: not left out


def test_stock_counts_good_waiting_jobs_and_leaves_out_old_ones(make_user):
    from jobagent.apply import review_queue as rq
    from jobagent.web import actions

    ctx, conn = make_user("alice")
    ctx.paths.preferences.write_text(
        "search:\n  titles: [Senior Software Engineer]\n  locations:\n  - Vancouver, BC\n", encoding="utf-8"
    )
    rows = [
        ("1", "MATCHED", 85, "Senior Software Engineer", "datetime('now')"),
        ("2", "MATCHED", 85, "Full Stack Engineer (Remote)", "datetime('now', '-1 day')"),
        ("3", "MATCHED", 90, "Full Stack Engineer - Platform", "datetime('now', '-40 days')"),  # too old
        ("4", "SUBMITTED", 75, "Full Stack Engineer", "datetime('now')"),
    ]
    for job_id, status, score, title, at in rows:
        conn.execute(
            "INSERT INTO jobs (user_id, job_id, url, title, company, status, match_score, easy_apply, created_at, "
            f"updated_at) VALUES ('alice', ?, '', ?, 'Acme', ?, ?, 1, {at}, {at})",
            (job_id, title, status, score),
        )
    conn.commit()
    assert rq.waiting_jobs(ctx, conn) == ["1", "2"]  # same score: newer first; the 40-day-old one is left out
    assert rq.stock(ctx, conn) == {"waiting": 2, "days": round(2 / ctx.app.run.daily_application_cap, 1), "target": 60}
    ideas = actions.title_suggestions(ctx, conn)
    assert [(i["title"], i["jobs"]) for i in ideas] == [("Full Stack Engineer", 3)]
