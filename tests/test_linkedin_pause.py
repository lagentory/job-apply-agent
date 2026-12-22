"""LinkedIn rate limits pause browser work and resume on their own; quoted words in a form never count."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from jobagent.browser import cooldown
from jobagent.browser.guards import PageState, detect, page_text_outside_forms
from jobagent.config import AgentSettings, DailySettings
from jobagent.workflow import agent_loop as al
from jobagent.workflow.agent_loop import Observation, decide
from jobagent.workflow.daily import COOLING, ORDER, READY, StepBlocked, run_daily
from tests.test_agent_loop import _job, _Proc, _with

JOB = "https://www.linkedin.com/jobs/view/123/"
NOW = datetime(2026, 12, 15, 18, 0, tzinfo=UTC)
S = AgentSettings()

# LinkedIn's current Easy Apply markup: scrambled classes, no <form> or <label>; the question is a <p> beside a
# field whose aria-label repeats it (the shape of a real screening question that quoted an HTTP error).
QUESTION = (
    "Your service depends on a third-party API. Under heavy load, that API starts rejecting your calls with "
    "'Too Many Requests' errors (HTTP 429). What should your service do?"
)
EASY_APPLY = (
    '<html><body><main><h1>Senior Engineer</h1><div class="a1b2"><div class="c3d4">'
    f'<p class="x9">{QUESTION}*</p><div class="y8"><textarea class="z7" aria-label="{QUESTION}" rows="4">'
    "</textarea></div></div></div><button>Review</button></main></body></html>"
)
PAGE_TEXT = f"Senior Engineer {QUESTION}* Review"


def test_a_question_quoting_the_words_is_not_a_rate_limit():
    assert detect(JOB, "", PAGE_TEXT).state is PageState.RATE_LIMITED  # text alone can't tell
    assert detect(JOB, EASY_APPLY, PAGE_TEXT).ok  # the page's own HTML shows it's a question
    assert "Too Many Requests" not in page_text_outside_forms(EASY_APPLY)


def test_job_descriptions_and_classic_forms_are_left_out_too():
    desc = '<div class="jobs-description__content"><p>Handle unusual activity in payments.</p></div>'
    assert detect(JOB, f"<body>{desc}</body>", "Handle unusual activity in payments.").ok
    form = "<form><label>Have you seen 'Too Many Requests' errors?</label><input type=text></form>"
    assert detect(JOB, f"<body>{form}</body>", "Have you seen 'Too Many Requests' errors?").ok


def test_linkedins_own_messages_still_count():
    page = "<body><main><h1>Too Many Requests</h1><p>Please try again later.</p></main></body>"
    assert detect(JOB, page, "Too Many Requests Please try again later.").state is PageState.RATE_LIMITED
    alert = '<form><div role="alert">You\'ve reached the daily limit for Easy Apply.</div><input></form>'
    text = "You've reached the daily limit for Easy Apply."
    assert detect(JOB, f"<body>{alert}</body>", text).state is PageState.RATE_LIMITED
    assert detect(JOB, "", "", status=429).state is PageState.RATE_LIMITED
    check = "<body><h1>Let's do a quick security check</h1></body>"
    assert detect(JOB, check, "Let's do a quick security check").state is PageState.CHECKPOINT


def _apply_dialog(body: str, button: str) -> str:
    return (
        "<html><body><main><h1>Senior Engineer</h1></main><dialog open><header><h2>Apply to Acme</h2></header>"
        f"<div>{body}</div><footer><button><span><span>{button}</span></span></button></footer></dialog></body></html>"
    )


def test_the_review_page_quoting_the_words_is_not_a_rate_limit():
    """The last Easy Apply page shows questions and answers as plain text, without any form field."""
    url = "https://www.linkedin.com/jobs/view/1/"
    body = "<p>That API rejects calls with 'Too Many Requests' errors (HTTP 429). What now?</p><p>Back off.</p>"
    for button in ("Submit application", "Review", "Next", "Continue to next step"):
        assert detect(url, _apply_dialog(body, button), "Too Many Requests").ok, button


def test_a_block_shown_in_or_behind_the_apply_dialog_still_counts():
    url = "https://www.linkedin.com/jobs/view/1/"
    limit = "You've reached the daily limit"
    # the message replaced the application: no step button left
    assert not detect(url, _apply_dialog(f"<p>{limit}</p>", "Got it"), limit).ok
    # LinkedIn's alert inside a dialog that still has its button
    assert not detect(url, _apply_dialog(f'<div role="alert">{limit}</div>', "Submit application"), limit).ok
    # on the page behind the dialog
    page = _apply_dialog("<p>ok</p>", "Submit application").replace("Senior Engineer", limit)
    assert not detect(url, page, limit).ok


def test_cooldown_doubles_up_to_four_hours_and_resets(tmp_path):
    t = NOW
    assert cooldown.active(tmp_path, t) is None
    lengths = []
    for _ in range(5):
        until = cooldown.start(tmp_path, "page says 'Too Many Requests'", t)
        lengths.append(int((until - t).total_seconds() // 60))
        t = until + timedelta(minutes=1)
    assert lengths == [30, 60, 120, 240, 240]
    assert cooldown.active(tmp_path, until - timedelta(minutes=1))["strikes"] == 5
    cooldown.clear(tmp_path)  # a browser step worked again (the pause is over)
    assert cooldown.start(tmp_path, "again", t) == t + timedelta(minutes=30)
    # a day later, old strikes are forgotten
    later = t + timedelta(days=2)
    assert cooldown.start(tmp_path, "much later", later) == later + timedelta(minutes=30)


def _obs(**kw) -> Observation:
    base = dict(now=NOW.isoformat(), day="2026-12-15", cap=30, sent_today=3, spent=0.1, budget=3.0)
    return Observation(**{**base, **kw})


def test_during_a_pause_the_agent_keeps_doing_what_needs_no_browser():
    until = (NOW + timedelta(minutes=25)).isoformat()
    cooling = dict(cooldown_until=until, cooldown_reason="page says 'Too Many Requests'")
    d = decide(_obs(**cooling, approved_unsent=2, slots=3, pool=["a"]), S, NOW)
    assert d.action == al.COOLDOWN and d.action not in al.YOUR_MOVE
    assert 25 * 60 <= d.wait_s <= 25 * 60 + 10 and "resumes by itself" in d.reason
    assert decide(_obs(**cooling, unmatched=4, slots=3, pool=["a"]), S, NOW).action == al.MATCH
    assert decide(_obs(**cooling, gate_stale=True), S, NOW).action == al.CHECK
    # once the pause is over, browser work comes back
    past = dict(cooldown_until=(NOW - timedelta(minutes=1)).isoformat())
    assert decide(_obs(**past, approved_unsent=2), S, NOW).action == al.SEND


def test_daily_run_skips_the_browser_after_a_rate_limit_but_finishes_the_rest():
    calls: list[str] = []

    def make(name):
        def fn():
            calls.append(name)
            if name == "discover":
                raise StepBlocked("LinkedIn asked to slow down", rate_limited=True)
            return {}

        return fn

    steps = {n: make(n) for n in ORDER if n not in ("learn", "bench")}
    res = run_daily(
        DailySettings(),
        steps=steps,
        check_browser=lambda: (READY, "signed in"),
        spent_today=lambda: 0.0,
        log=lambda m: None,
        sleep=lambda s: None,
    )
    assert res.status == "partial" and "slow down" in res.message and "LinkedIn needs you" not in res.message
    assert "match" in calls and "tailor" in calls  # the rest of the day went on
    assert all(n not in calls for n in ("submit_approved", "prepare") if ORDER.index(n) > ORDER.index("discover"))
    res2 = run_daily(
        DailySettings(),
        steps={n: make(n) for n in ("match",)},
        check_browser=lambda: (COOLING, "paused"),
        spent_today=lambda: 0.0,
        log=lambda m: None,
        sleep=lambda s: None,
    )
    assert res2.status in ("done", "partial") and res2.status != "blocked"


def test_loop_treats_a_pause_as_no_stop_and_retries_after_a_sign_in_wall(make_user, monkeypatch):
    from jobagent.web.actions import Runner

    ctx, conn = make_user("alice")
    ctx = _with(ctx, enabled=True)
    _job(conn, "alice", "a", 80, status="MATCHED")
    conn.commit()
    procs = []
    runner = Runner(ctx, spawn=lambda a, log, env: procs.append(_Proc()) or procs[-1])
    monkeypatch.setattr(runner, "_spent_today", lambda: 0.0)
    monkeypatch.setattr(runner, "_chrome_up", lambda: True)
    loop = al.AgentLoop(runner, notify=lambda n: None)
    loop.turn()
    # LinkedIn asked to slow down: the command recorded a pause and exited 3
    cooldown.start(ctx.paths.root, "page says 'Too Many Requests'")
    procs[-1].returncode = 3
    loop._done(3, "LinkedIn asked to slow down")
    assert loop.needs_you is None
    loop.turn()  # no browser work and no "needs you": work without the browser (here the safety check) goes on
    assert loop.last["action"] not in al.BROWSER_ACTIONS | {al.NEEDS_YOU}
    if loop.current is not None:  # let that step end
        procs[-1].returncode = 0
        loop._done(0, "done")
    (ctx.paths.root / cooldown.FILE).unlink()
    # a sign-in wall: waits for you, but tries again by itself later
    loop.turn()
    while loop.current is not None and loop.current.decision.action not in al.BROWSER_ACTIONS:
        procs[-1].returncode = 0
        loop._done(0, "done")
        loop.turn()
    assert loop.current is not None and loop.current.decision.action in al.BROWSER_ACTIONS
    procs[-1].returncode = 2
    loop._done(2, "Stopped: login_wall")
    assert loop.needs_you and loop.needs_you_strikes == 1
    assert loop.needs_you_retry_at() - loop.needs_you_at == timedelta(minutes=30)
    loop.turn()
    assert loop.last["action"] == al.NEEDS_YOU
    loop.needs_you_at -= timedelta(minutes=31)  # time passes
    loop.turn()
    assert loop.needs_you is None and loop.last["action"] != al.NEEDS_YOU
