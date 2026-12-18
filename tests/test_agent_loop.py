"""The goal-driven agent loop (docs/workflow/16-agent-loop.md): the rules, the budget guard, searching, and the
loop itself."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime, timedelta

from jobagent.config import AgentSettings
from jobagent.workflow import agent_loop as al
from jobagent.workflow.agent_loop import YOUR_MOVE, Observation, TargetState, decide

NOW = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)
S = AgentSettings(backlog_target=0)  # the rules without stock building; stock has its own tests


def _obs(**kw) -> Observation:
    base = dict(now="2026-12-15T10:00:00", day="2026-12-15", cap=30, sent_today=5, spent=0.5, budget=3.0)
    return Observation(**{**base, **kw})


def _ago(minutes: int) -> str:
    return (NOW - timedelta(minutes=minutes)).isoformat(timespec="seconds")


# ------------------------------------------------------------------ the rules


def test_waits_for_you_and_for_the_day():
    assert decide(_obs(paused=True, approved_unsent=3), S, NOW).action == al.PAUSED
    assert decide(_obs(in_hours=False, seconds_to_hours=600), S, NOW).wait_s == 600
    assert decide(_obs(daily_running=True), S, NOW).action == al.DAILY_RUN
    assert decide(_obs(busy="Send approved"), S, NOW).action == al.BUSY
    assert decide(_obs(needs_you="CAPTCHA"), S, NOW).action == al.NEEDS_YOU
    met = decide(_obs(sent_today=30, approved_unsent=2, unmatched=5), S, NOW)
    assert met.action == al.GOAL_MET and "30 of 30" in met.reason


def test_what_you_approved_goes_first_even_near_the_budget():
    d = decide(_obs(approved_unsent=2, unmatched=9, slots=4, pool=["a"]), S, NOW)
    assert d.action == al.SEND and d.args == []
    # inside the reserve: sending still goes, other work doesn't
    assert decide(_obs(spent=2.9, approved_unsent=1), S, NOW).action == al.SEND
    assert decide(_obs(spent=2.9, unmatched=9), S, NOW).action == al.BUDGET
    # Chrome down: sending waits, matching (no browser) doesn't
    assert decide(_obs(approved_unsent=1, unmatched=3, chrome_up=False), S, NOW).action == al.MATCH
    assert decide(_obs(chrome_up=False, slots=3, pool=["a"]), S, NOW).action == al.CHROME


def test_match_only_what_fits_in_the_budget():
    d = decide(_obs(spent=2.75, unmatched=40, cost={**al.DEFAULT_COST, al.MATCH: 0.01}), S, NOW)
    # 3.00 - 2.75 - 0.20 reserve = 0.05 -> 5 jobs at $0.01
    assert d.action == al.MATCH and d.args[:2] == ["--limit", "5"] and "5 fit" in d.reason


def test_prepare_then_retry_then_search():
    d = decide(_obs(slots=2, pool=["a", "b", "c", "d"]), S, NOW)
    assert d.action == al.PREPARE and d.args[:2] == ["--limit", "2"] and d.args.count("--job") == 4  # spares
    d = decide(_obs(slots=2, retryable=["f1", "f2", "f3"]), S, NOW)
    assert d.action == al.RETRY and d.args == ["--limit", "2", "--job", "f1", "--job", "f2"]
    off = S.model_copy(update={"retry_failed": False})
    targets = [TargetState("AI", _ago(200)), TargetState("Arch", _ago(400))]
    d = decide(_obs(slots=6, retryable=["f1"], targets=targets), off, NOW)
    assert d.action == al.SEARCH and d.target == "Arch"  # searched longest ago
    assert d.args[d.args.index("--posted-within") + 1] == "1"
    assert d.args[d.args.index("--limit") + 1] == "18"  # 3x the room


def test_search_cooldown_daily_cap_and_going_deeper():
    fresh = [TargetState("AI", _ago(60)), TargetState("Arch", _ago(100))]
    d = decide(_obs(slots=5, targets=fresh), S, NOW)
    assert d.action == al.EXHAUSTED and "next search is due" in d.reason
    assert 60 <= d.wait_s <= 120 * 60
    assert decide(_obs(slots=5, targets=[TargetState("AI", _ago(200))], searches_today=5), S, NOW).action == (
        al.EXHAUSTED
    )
    thin = [TargetState("AI", _ago(200), last_saved=0, last_pages=3)]
    d = decide(_obs(slots=5, targets=thin, base_pages=2), S, NOW)
    assert d.args[d.args.index("--max-pages") + 1] == "4" and "deeper" in d.reason
    deepest = [TargetState("AI", _ago(200), last_saved=0, last_pages=4)]
    d = decide(_obs(slots=5, targets=deepest, base_pages=2), S, NOW)
    assert d.args[d.args.index("--max-pages") + 1] == "4"  # never past agent.max_search_pages
    # the pool already covers the room: no search
    assert decide(_obs(slots=2, pool=["a", "b"], stalled={al.PREPARE: _ago(-10)}, targets=thin), S, NOW).action == (
        al.IDLE
    )


def test_stalled_actions_wait_and_then_you():
    st = {al.PREPARE: _ago(-10)}  # until 10 minutes from now
    d = decide(_obs(slots=2, pool=["a"], pending_review=3, questions=1, stalled=st, targets=[]), S, NOW)
    assert d.action == al.WAIT_YOU and "3 in Review, 1 question" in d.reason
    assert decide(_obs(labels_due=True), S, NOW).action == al.LEARN


# ------------------------------------------------------------------ observe and the loop


def _job(conn, user, job_id, score, status="NEEDS_REVIEW"):
    conn.execute(
        "INSERT INTO jobs (user_id, job_id, url, title, status, match_score, match_json, easy_apply, created_at, "
        "updated_at) VALUES (?, ?, '', ?, ?, ?, '{}', 1, '2026-12-14 12:00:00', '2026-12-14 12:00:00')",
        (user, job_id, f"Job {job_id}", status, score),
    )


def _with(ctx, **agent):
    app = ctx.app.model_copy(deep=True)
    for k, v in agent.items():
        setattr(app.agent, k, v)
    app.agent.hours = "00:00-23:59"
    return dataclasses.replace(ctx, app=app)


class _Proc:
    def __init__(self):
        self.returncode = None

    def poll(self):
        return self.returncode


def test_loop_prepares_records_and_learns_its_costs(make_user, monkeypatch):
    from jobagent.web.actions import Runner

    ctx, conn = make_user("alice")
    ctx = _with(ctx)
    ctx.app.apply.auto_approve_above = 0  # this test is about prepare and retry; automatic approval has its own
    for job_id, score in (("a", 80), ("b", 70)):
        _job(conn, "alice", job_id, score, status="MATCHED")
    _job(conn, "alice", "f", 75, status="FAILED")
    conn.execute(
        "INSERT INTO applications (id, user_id, job_id, mode, result) VALUES ('x', 'alice', 'f', 'prepare', "
        "'FAILED: EasyApplyError: no Next or Review button on this step')"
    )
    conn.commit()
    launched, procs = [], []

    def spawn(args, log, env):
        log.write_text("line one\nSaved packet\n", encoding="utf-8")
        launched.append(args)
        procs.append(_Proc())
        return procs[-1]

    runner = Runner(ctx, spawn=spawn)
    spend = [0.10]
    monkeypatch.setattr(runner, "_spent_today", lambda: spend[0])
    monkeypatch.setattr(runner, "_chrome_up", lambda: True)
    loop = al.AgentLoop(runner)
    runner.agent = loop

    assert loop.turn() == al.WAIT_YOU_S
    assert launched[-1][-8:] == ["prepare", "--unattended", "--limit", "2", "--job", "a", "--job", "b"]
    assert loop.turn() == al.WAIT_YOU_S and len(launched) == 1  # one action at a time
    # the command ends: two jobs now wait in Review
    conn.execute("UPDATE jobs SET status = 'AWAITING_APPROVAL' WHERE job_id IN ('a', 'b')")
    for j in ("a", "b"):
        conn.execute(
            "INSERT INTO reviews (id, user_id, job_id, packet_json, answers_hash, status) VALUES (?, 'alice', ?, "
            "'{}', 'h', 'pending')",
            (f"r{j}", j),
        )
    conn.commit()
    procs[-1].returncode = 0
    spend[0] = 0.13  # the preparation cost 3 cents
    loop._done(0, "Saved packet")
    row = conn.execute("SELECT action, result, cost_usd, args_json FROM agent_decisions ORDER BY id").fetchone()
    assert (row["action"], row["result"], row["cost_usd"]) == ("prepare", "ok", 0.03)
    assert runner.auto_tried == {"a": runner.auto_tried["a"], "b": runner.auto_tried["b"]}
    assert loop.wake.is_set()
    # next turn: the failed job gets its one retry
    loop.turn()
    assert launched[-1][-4:] == ["--limit", "1", "--job", "f"]
    assert loop.status()["now"]["action"] == "retry"


def test_loop_stops_on_linkedin_and_step_now_clears_it(make_user, monkeypatch):
    from jobagent.web.actions import Runner

    ctx, conn = make_user("alice")
    ctx = _with(ctx)
    _job(conn, "alice", "a", 80, status="MATCHED")
    conn.commit()
    sent = []

    def notify(n):
        sent.append(n)

    procs = []
    runner = Runner(ctx, spawn=lambda a, log, env: procs.append(_Proc()) or procs[-1])
    monkeypatch.setattr(runner, "_spent_today", lambda: 0.0)
    monkeypatch.setattr(runner, "_chrome_up", lambda: True)
    loop = al.AgentLoop(runner, notify=notify)
    loop.turn()
    procs[-1].returncode = 2
    loop._done(2, "Stopped: LinkedIn shows a security check (CAPTCHA)")
    assert loop.turn() == al.WAIT_YOU_S
    assert loop.last["action"] == al.NEEDS_YOU and "CAPTCHA" in loop.last["reason"]
    loop.turn()  # the same wait again: logged once, notified once
    rows = conn.execute("SELECT action, result FROM agent_decisions ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [("prepare", "needs_you"), ("needs_you", "wait")]
    assert len(sent) == 1 and sent[0].needs_you
    loop.step_now()
    assert loop.needs_you is None


def test_loop_off_falls_back_to_the_review_refill(make_user, monkeypatch):
    from jobagent.web.actions import Runner

    ctx, _ = make_user("alice")
    ctx = _with(ctx, enabled=False)
    runner = Runner(ctx, spawn=lambda a, log, env: _Proc())
    called = []
    monkeypatch.setattr(runner, "auto_prepare", lambda: called.append(1) or "off")
    loop = al.AgentLoop(runner)
    loop.turn()
    assert called and loop.last["action"] == al.OFF


def test_retry_only_form_problems_once(make_user):
    ctx, conn = make_user("alice")
    for job_id, result in (
        ("form", "FAILED: EasyApplyError: no Next or Review button on this step"),
        ("closed", "FAILED: no Easy Apply button on the job page"),
        ("twice", "FAILED: TimeoutError: a hidden radio button could not be clicked"),
    ):
        _job(conn, "alice", job_id, 70, status="FAILED")
        conn.execute(
            "INSERT INTO applications (id, user_id, job_id, mode, result) VALUES (?, 'alice', ?, 'prepare', ?)",
            (job_id, job_id, result),
        )
    conn.execute(
        "INSERT INTO applications (id, user_id, job_id, mode, result) VALUES ('t2', 'alice', 'twice', 'prepare', "
        "'FAILED: again')"
    )
    conn.commit()
    assert al.retryable(ctx, conn) == ["form"]


def test_search_history_counts_the_daily_run(make_user, tmp_path):
    ctx, conn = make_user("alice")
    ctx.paths.preferences.write_text(
        "search:\n  titles: [AI Engineer]\n  locations: [{name: Canada, geo_id: '101174742'}]\n", encoding="utf-8"
    )
    day = "2026-12-15"
    conn.execute(
        "INSERT INTO runs (id, user_id, kind, started_at) VALUES ('d', 'alice', 'daily', '2026-12-15 17:05:00')"
    )
    conn.execute(
        "INSERT INTO agent_decisions (user_id, at, day, action, reason, target, args_json, detail) VALUES "
        "('alice', '2026-12-15T15:00:00+00:00', ?, 'search', 'r', 'Main', ?, ?)",
        (day, json.dumps(["--max-pages", "3"]), json.dumps({"saved": 0})),
    )
    conn.commit()
    n, targets = al.search_history(ctx, conn, day)
    assert n == 1
    assert targets[0].name == "Main" and targets[0].last_search.startswith("2026-12-15T17:05")


def test_waits_for_the_morning_daily_run(make_user):
    ctx, conn = make_user("alice")  # daily.at 09:00, weekdays, 20 min jitter
    tue = datetime(2026, 12, 15, 9, 10)
    assert al.daily_due(ctx, conn, tue, "2026-12-15")
    assert not al.daily_due(ctx, conn, tue.replace(hour=8, minute=50), "2026-12-15")
    assert not al.daily_due(ctx, conn, tue.replace(minute=55), "2026-12-15")  # 09:00 + 20 + 30 passed
    assert not al.daily_due(ctx, conn, datetime(2026, 12, 19, 9, 10), "2026-12-19")  # Saturday
    conn.execute(
        "INSERT INTO runs (id, user_id, kind, started_at) VALUES ('d', 'alice', 'daily', '2026-12-15 17:05:00')"
    )
    conn.commit()
    assert not al.daily_due(ctx, conn, tue, "2026-12-15")  # it ran today


def test_safety_check_and_answer_typing_are_their_own_steps():
    # before sending after a change: check first (sends never go out unchecked)
    d = decide(_obs(gate_stale=True, approved_unsent=2, chrome_up=True), S, NOW)
    assert d.action == al.CHECK and "before sending" in d.reason
    # otherwise other work first; the check runs in a quiet moment, so later sends don't wait
    assert decide(_obs(gate_stale=True, chrome_up=True, slots=3, pool=["a"]), S, NOW).action == al.PREPARE
    assert decide(_obs(gate_stale=True, pending_review=4), S, NOW).action == al.CHECK
    assert decide(_obs(unkeyed=3, pending_review=4), S, NOW).action == al.TIDY
    assert decide(_obs(unkeyed=3, pending_review=4, stalled={al.TIDY: _ago(-10)}), S, NOW).action == al.WAIT_YOU
    before, after = _obs(gate_stale=True, unkeyed=3), _obs(gate_stale=False, unkeyed=0)
    assert al.progress(al.CHECK, before, after) and al.progress(al.TIDY, before, after)
    assert not al.progress(al.CHECK, before, before)


def test_check_and_tidy_start_a_command_instead_of_waiting():
    """They were decided but never run: not in WORK, so the loop kept choosing them as if they were waits."""
    assert decide(_obs(unkeyed=3), S, NOW).works
    assert decide(_obs(gate_stale=True, approved_unsent=1, chrome_up=True), S, NOW).works


STOCK = AgentSettings(backlog_target=60)


def test_after_the_goal_it_keeps_finding_jobs_for_later_days():
    targets = [al.TargetState("Backend", last_search=_ago(400), last_saved=5)]
    # goal met, stock low: match what was found, then search (no sending, no preparing)
    met = dict(sent_today=30, approved_unsent=2, slots=0, targets=targets)
    assert decide(_obs(**met, unmatched=4, stock=10), STOCK, NOW).action == al.MATCH
    d = decide(_obs(**met, stock=10), STOCK, NOW)
    assert d.action == al.SEARCH and "Building stock" in d.reason and "10 good job(s) in stock of 60" in d.reason
    # enough in stock: done for the day
    assert decide(_obs(**met, stock=60), STOCK, NOW).action == al.GOAL_MET
    # stock off: as before
    assert decide(_obs(**met, stock=0), S, NOW).action == al.GOAL_MET
    # searches used up, or nothing due yet: waits, still "goal met"
    used = decide(_obs(**met, stock=10, searches_today=5), STOCK, NOW)
    assert used.action == al.GOAL_MET and "searches are used" in used.reason
    recent = [al.TargetState("Backend", last_search=_ago(10), last_saved=5)]
    later = decide(_obs(sent_today=30, slots=0, targets=recent, stock=10), STOCK, NOW)
    assert later.action == al.GOAL_MET and "next search due" in later.reason
    # before the goal, low stock also searches when Review is full
    assert decide(_obs(slots=0, targets=targets, stock=10), STOCK, NOW).action == al.SEARCH


def test_a_search_of_mostly_known_jobs_makes_the_next_one_look_back_further():
    fresh = [al.TargetState("Backend", last_search=_ago(400), last_saved=6, last_known=0.4)]
    stale = [al.TargetState("Backend", last_search=_ago(400), last_saved=2, last_known=0.85)]
    d = decide(_obs(slots=5, targets=fresh), S, NOW)
    assert d.args[d.args.index("--posted-within") + 1] == "1"
    d = decide(_obs(slots=5, targets=stale), S, NOW)
    assert d.args[d.args.index("--posted-within") + 1] == "7"
    assert "past 7 days" in d.reason and "85% of the last results" in d.reason


def test_without_models_the_agent_waits_for_you_on_settings():
    o = _obs(setup="Main model and Fast model", approved_unsent=2)
    d = decide(o, AgentSettings(), NOW)
    assert d.action == "setup" and "Settings" in d.reason and d.action in YOUR_MOVE
