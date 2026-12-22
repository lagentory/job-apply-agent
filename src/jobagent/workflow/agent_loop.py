"""The goal-driven agent loop (docs/workflow/16-agent-loop.md).

Goal: send `run.daily_application_cap` applications today while model spend stays under `daily.max_cost_usd`.
The loop works towards it all day (inside `agent.hours`) and stops only when the goal is met, the budget is spent,
or it needs you. Each turn: observe -> decide -> act -> record.

* `observe()` reads the state from the database, the logs and the browser check (no model calls).
* `decide()` is a pure function of that state: fixed rules in priority order, so it is free, predictable and
  testable. The model is only used inside the actions (matching, answers), as before.
* `AgentLoop` (web UI service) acts through the UI's Runner, so it never drives Job Agent Chrome at the same time
  as anything you started, and records every decision in `agent_decisions`.

Nothing here sends anything by itself: "send" only sends applications you approved, and every command it starts
keeps its own checks (safety gate, daily cap, approvals, sensitive questions).
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from jobagent.apply.review import ReviewsRepo
from jobagent.config import AgentSettings
from jobagent.core.user_context import UserContext

# ------------------------------------------------------------------ actions

SEND, MATCH, PREPARE, RETRY, SEARCH, LEARN = "send", "match", "prepare", "retry", "search", "learn"
CHECK, TIDY = "check", "tidy"  # the safety check and typing your new answers: their own steps, off the way of runs
WORK = (CHECK, SEND, MATCH, PREPARE, RETRY, SEARCH, LEARN, TIDY)  # actions that start a command
# actions that only wait (with why)
PAUSED, OUTSIDE_HOURS, DAILY_RUN, BUSY, NEEDS_YOU, CHROME, GOAL_MET, BUDGET = (
    "paused",
    "outside_hours",
    "daily_run",
    "busy",
    "needs_you",
    "chrome",
    "goal_met",
    "budget",
)
WAIT_YOU, EXHAUSTED, IDLE, OFF, SETUP = "wait_you", "exhausted", "idle", "off", "setup"
COOLDOWN = "cooldown"  # LinkedIn asked to slow down: browser work waits, then resumes by itself
# waits that are your move: shown as "waiting for you" and notified (once per kind per day)
YOUR_MOVE = {PAUSED, NEEDS_YOU, CHROME, WAIT_YOU, SETUP}

BROWSER_ACTIONS = {SEND, PREPARE, RETRY, SEARCH}
STALL_MINUTES = 30  # an action that failed or changed nothing is not repeated for this long
WAIT_YOU_S = 300  # re-check this often while waiting on you
# After a sign-in wall / checkpoint / CAPTCHA, try the browser again by itself after this many minutes (doubling
# each time it is still there, up to the max), in case you fixed it in Job Agent Chrome without pressing anything.
NEEDS_YOU_RETRY_MIN, NEEDS_YOU_RETRY_MAX = 30, 240
EXIT_NEEDS_YOU, EXIT_COOLING = 2, 3  # command exit codes (cli.py)
IDLE_S = 1800

# Cost estimates when there is no history yet (USD). Your own recent averages replace them (estimates()).
DEFAULT_COST = {
    MATCH: 0.005,
    PREPARE: 0.01,
    RETRY: 0.01,
    SEARCH: 0.0,
    SEND: 0.002,
    LEARN: 0.5,
    CHECK: 0.03,
    TIDY: 0.005,
}
MOSTLY_KNOWN = 0.7  # a search whose results were at least this share already-found jobs: the next one looks wider
SUITABLE_SHARE = 3  # about 1 in 3 jobs found ends up worth preparing: search for 3x the room
# Failures worth one more try: form problems. Not: no Easy Apply button, closed jobs, CAPTCHAs, sign-in walls.
NOT_RETRYABLE = ("no easy apply", "no longer accepting", "closed", "captcha", "checkpoint", "sign in", "login")


@dataclass
class TargetState:
    name: str
    last_search: str | None = None  # UTC ISO
    last_saved: int | None = None  # new jobs the last search of this target saved
    last_pages: int = 0
    last_known: float | None = None  # share of its results that were jobs already found (0..1)


@dataclass
class Observation:
    now: str  # local ISO, for the record
    day: str
    cap: int
    sent_today: int
    spent: float
    budget: float
    paused: bool = False
    in_hours: bool = True
    daily_running: bool = False
    busy: str | None = None  # something you started is running
    needs_you: str | None = None  # LinkedIn sign-in / checkpoint / CAPTCHA (until you clear it)
    cooldown_until: str | None = None  # LinkedIn asked to slow down: no browser work before this (UTC ISO)
    cooldown_reason: str = ""
    setup: str | None = None  # model settings still to set (Settings page); nothing that needs a model can run
    chrome_up: bool = True
    approved_unsent: int = 0
    pending_review: int = 0
    questions: int = 0
    unmatched: int = 0
    slots: int = 0
    pool: list[str] = field(default_factory=list)  # to prepare, best first (spares included)
    stock: int = 0  # good jobs waiting for later (the backlog), not too old
    retryable: list[str] = field(default_factory=list)
    labels_due: bool = False
    gate_stale: bool = False  # something changed since the last safety check
    unkeyed: int = 0  # your saved answers with no question type yet
    searches_today: int = 0
    targets: list[TargetState] = field(default_factory=list)
    cost: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_COST))
    stalled: dict[str, str] = field(default_factory=dict)  # action -> until (UTC ISO)
    base_pages: int = 2
    seconds_to_hours: int = 0  # outside hours: until they start

    def summary(self) -> dict[str, Any]:
        """What goes in the decision log: counts only."""
        d = asdict(self)
        d["pool"] = len(self.pool)
        d["retryable"] = len(self.retryable)
        d.pop("targets")
        d.pop("cost")
        return d


@dataclass
class Decision:
    action: str
    reason: str
    args: list[str] = field(default_factory=list)
    wait_s: int = 0  # for waits: when to look again
    target: str | None = None

    @property
    def works(self) -> bool:
        return self.action in WORK


# ------------------------------------------------------------------ decide


def _utc(ts: str) -> datetime:
    d = datetime.fromisoformat(ts)
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def decide(o: Observation, s: AgentSettings, now_utc: datetime) -> Decision:
    """The next action: the first rule that holds (docs/workflow/16-agent-loop.md §4)."""

    def stalled(action: str) -> bool:
        until = o.stalled.get(action)
        return bool(until and _utc(until) > now_utc)

    left = o.budget - o.spent
    goal = f"{o.sent_today} of {o.cap} sent today"

    if o.paused:
        return Decision(PAUSED, "Paused: press Resume to let the agent work.", wait_s=WAIT_YOU_S)
    if o.setup:
        return Decision(SETUP, f"Set {o.setup} on Settings → AI models to start.", wait_s=WAIT_YOU_S)
    if not o.in_hours:
        return Decision(OUTSIDE_HOURS, f"Outside working hours ({s.hours}).", wait_s=max(60, o.seconds_to_hours))
    if o.daily_running:
        return Decision(DAILY_RUN, "The daily run is going or about to start; carrying on after it.", wait_s=WAIT_YOU_S)
    if o.busy:
        return Decision(BUSY, f"{o.busy} is running; the next step comes after it.", wait_s=WAIT_YOU_S)
    if o.needs_you:
        return Decision(
            NEEDS_YOU,
            f"LinkedIn needs you: {o.needs_you}. Fix it in Job Agent Chrome; the agent also tries again by itself.",
            wait_s=WAIT_YOU_S,
        )
    goal_met = o.sent_today >= o.cap
    stock_need = max(0, s.backlog_target - o.stock) if s.backlog_target else 0
    if goal_met and not stock_need:
        return Decision(GOAL_MET, f"Goal met: {goal}.", wait_s=max(60, o.seconds_to_hours) or IDLE_S)
    stock_note = f"{o.stock} good job(s) in stock of {s.backlog_target}"

    cooling = bool(o.cooldown_until and _utc(o.cooldown_until) > now_utc)
    browser_ok = o.chrome_up and not cooling
    # 0. a change since the last safety check: check before sending (sends never go out unchecked)
    if not goal_met and o.gate_stale and o.approved_unsent and not stalled(CHECK) and left > 0:
        return Decision(CHECK, "Something changed since the last safety check: checking it before sending.")
    # 1. what you approved goes first (it costs almost nothing; the reserve is kept for it)
    if not goal_met and o.approved_unsent and browser_ok and not stalled(SEND) and left > 0:
        return Decision(SEND, f"{o.approved_unsent} approved application(s) to send ({goal}).")
    if left <= s.budget_reserve_usd:
        return Decision(
            BUDGET,
            f"Today's model budget is spent (${o.spent:.2f} of ${o.budget:.2f}); {goal}.",
            wait_s=max(60, o.seconds_to_hours) or IDLE_S,
        )
    spendable = left - s.budget_reserve_usd

    def fits(action: str, n: int) -> int:
        each = o.cost.get(action, 0.0)
        return n if each <= 0 else min(n, int(spendable / each + 1e-9))

    # 2. match what was found (no browser)
    if o.unmatched and not stalled(MATCH):
        n = fits(MATCH, o.unmatched)
        if n > 0:
            return Decision(
                MATCH,
                f"{o.unmatched} new job(s) to match"
                + (f"; {n} fit in today's budget" if n < o.unmatched else "")
                + ".",
                ["--limit", str(n), "--max-cost", f"{spendable:.2f}"],
            )
    if cooling:
        # not yours to fix: do the work that needs no browser, then wait out the pause
        if o.labels_due and not stalled(LEARN) and fits(LEARN, 1):
            return Decision(LEARN, "LinkedIn asked for a pause; meanwhile re-learning the Matcher from your decisions.")
        if o.gate_stale and not stalled(CHECK) and fits(CHECK, 1):
            return Decision(CHECK, "LinkedIn asked for a pause; meanwhile running the safety check.")
        if o.unkeyed and not stalled(TIDY) and fits(TIDY, 1):
            return Decision(TIDY, f"LinkedIn asked for a pause; meanwhile typing {o.unkeyed} new answer(s) of yours.")
        until = _utc(o.cooldown_until)
        why = f" ({o.cooldown_reason})" if o.cooldown_reason else ""
        return Decision(
            COOLDOWN,
            f"LinkedIn asked to slow down{why}. Browser work resumes by itself at {until.astimezone():%H:%M} ({goal}).",
            wait_s=int(max(60, (until - now_utc).total_seconds() + 5)),
        )
    if not browser_ok:
        return Decision(CHROME, "Job Agent Chrome isn't reachable: open it from the desktop icon.", wait_s=WAIT_YOU_S)
    # 3. fill Review
    if o.slots and o.pool and not stalled(PREPARE):
        n = fits(PREPARE, min(o.slots, len(o.pool)))
        if n > 0:
            return Decision(
                PREPARE,
                f"Review has room for {o.slots}; preparing the best {n} waiting job(s) ({goal}).",
                ["--limit", str(n), *(a for j in o.pool for a in ("--job", j))],
            )
    # 4. one more try for failed ones
    if s.retry_failed and o.slots and o.retryable and not stalled(RETRY):
        n = fits(RETRY, min(o.slots, len(o.retryable)))
        if n > 0:
            ids = o.retryable[:n]
            return Decision(
                RETRY,
                f"Trying {n} failed application(s) once more (form problems).",
                ["--limit", str(n), *(a for j in ids for a in ("--job", j))],
            )
    # 5. find more jobs when the pool can't fill Review, or to keep a stock of good jobs for later days
    need = o.slots - len(o.pool)
    if (need > 0 or stock_need) and not stalled(SEARCH):
        if o.searches_today >= s.max_searches_per_day:
            if need > 0:
                return Decision(
                    EXHAUSTED,
                    f"Review has room for {need} more, but today's {s.max_searches_per_day} extra searches are used "
                    f"({goal}). Wider job targets would find more.",
                    wait_s=max(60, o.seconds_to_hours) or IDLE_S,
                )
            if goal_met:
                return Decision(
                    GOAL_MET,
                    f"Goal met: {goal}. Today's {s.max_searches_per_day} extra searches are used; {stock_note}.",
                    wait_s=max(60, o.seconds_to_hours) or IDLE_S,
                )
        due = [
            t
            for t in o.targets
            if not t.last_search or now_utc - _utc(t.last_search) >= timedelta(minutes=s.search_cooldown_minutes)
        ]
        if due:
            t = min(due, key=lambda t: t.last_search or "")
            thin = t.last_saved == 0
            pages = min(s.max_search_pages, max(o.base_pages, t.last_pages + 1 if thin else o.base_pages))
            # mostly jobs already found last time: look further back, where the new ones are
            wide = t.last_known is not None and t.last_known >= MOSTLY_KNOWN
            days = s.wide_search_days if wide else 1
            limit = max(10, min(50, max(need, stock_need) * SUITABLE_SHARE))
            if need > 0:
                why = f"Review has room for {need} more than the {len(o.pool)} waiting job(s); "
            else:
                why = f"Building stock for later days ({stock_note}); "
            when = "in the past 24 hours" if days == 1 else f"in the past {days} days"
            why += f"searching {t.name!r} for jobs posted {when}, {pages} page(s)"
            if wide:
                why += f" (wider: {t.last_known:.0%} of the last results were jobs already found)"
            elif thin and pages > o.base_pages:
                why += " (one deeper: the last search found nothing new)"
            return Decision(
                SEARCH,
                why + ".",
                ["--target", t.name, "--limit", str(limit), "--max-pages", str(pages), "--posted-within", str(days)],
                target=t.name,
            )
    # 6. learn from your decisions (no browser)
    if o.labels_due and not stalled(LEARN) and fits(LEARN, 1):
        return Decision(LEARN, "Enough new decisions of yours: re-learning the Matcher.")
    # 6b. housekeeping in quiet moments, so runs never wait for it
    if o.gate_stale and not stalled(CHECK) and fits(CHECK, 1):
        return Decision(CHECK, "Something changed since the last safety check: checking it now, so sends don't wait.")
    if o.unkeyed and not stalled(TIDY) and fits(TIDY, 1):
        return Decision(TIDY, f"Typing {o.unkeyed} new answer(s) of yours, so reworded questions reuse them.")
    # 7. waiting
    if goal_met:  # stock is being built, but nothing is due right now
        soonest = min(
            (_utc(t.last_search) + timedelta(minutes=s.search_cooldown_minutes) for t in o.targets if t.last_search),
            default=now_utc + timedelta(seconds=IDLE_S),
        )
        wait = int(max(60, min(IDLE_S * 4, (soonest - now_utc).total_seconds())))
        return Decision(
            GOAL_MET,
            f"Goal met: {goal}. {stock_note.capitalize()}; next search due at {soonest.astimezone():%H:%M}.",
            wait_s=wait,
        )
    if o.pending_review or o.questions:
        parts = [f"{o.pending_review} in Review"] if o.pending_review else []
        parts += [f"{o.questions} question(s)"] if o.questions else []
        return Decision(WAIT_YOU, f"Waiting for you: {', '.join(parts)} ({goal}).", wait_s=WAIT_YOU_S)
    if need > 0:
        soonest = min(
            (_utc(t.last_search) + timedelta(minutes=s.search_cooldown_minutes) for t in o.targets if t.last_search),
            default=now_utc + timedelta(seconds=IDLE_S),
        )
        wait = int(max(60, min(IDLE_S * 4, (soonest - now_utc).total_seconds())))
        return Decision(
            EXHAUSTED,
            f"No waiting jobs left and every job target was searched recently; the next search is due at "
            f"{soonest.astimezone():%H:%M} ({goal}).",
            wait_s=wait,
        )
    return Decision(IDLE, f"Nothing to do right now ({goal}).", wait_s=IDLE_S)


# ------------------------------------------------------------------ observe


def _seconds_to_hours(window: str, now: datetime) -> int:
    """Seconds from now (local) until the window "HH:MM-HH:MM" next starts (0 if inside it)."""
    from jobagent.apply.review_queue import in_hours

    if in_hours(window, now):
        start = now.replace(second=0, microsecond=0)
        h, m = (int(x) for x in window.split("-")[0].split(":"))
        nxt = start.replace(hour=h, minute=m) + timedelta(days=1)
        return int((nxt - now).total_seconds())  # (used after the goal is met: tomorrow's start)
    h, m = (int(x) for x in window.split("-")[0].split(":"))
    nxt = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if nxt <= now:
        nxt += timedelta(days=1)
    return int((nxt - now).total_seconds())


def estimates(conn: sqlite3.Connection, user_id: str) -> dict[str, float]:
    """Average cost per job of the loop's recent matches and preparations (last 14 days), else the defaults."""
    out = dict(DEFAULT_COST)
    since = (datetime.now(UTC) - timedelta(days=14)).isoformat(timespec="seconds")
    for action in (MATCH, PREPARE, RETRY):
        rows = conn.execute(
            "SELECT cost_usd, args_json FROM agent_decisions WHERE user_id = ? AND action = ? AND result = 'ok' "
            "AND at >= ?",
            (user_id, action, since),
        ).fetchall()
        jobs = sum(_n_jobs(action, json.loads(a)) for _, a in rows)
        cost = sum(c for c, _ in rows)
        if jobs >= 5 and cost > 0:
            out[action] = max(cost / jobs, 0.0005)
    return out


def _n_jobs(action: str, args: list[str]) -> int:
    if "--limit" in args:
        with contextlib.suppress(ValueError, IndexError):
            return int(args[args.index("--limit") + 1])
    return 1


def retryable(ctx: UserContext, conn: sqlite3.Connection) -> list[str]:
    """Failed jobs worth one more try: one failed attempt so far, for a form problem."""
    rows = conn.execute(
        "SELECT j.job_id, MAX(a.result) FROM jobs j JOIN applications a ON a.user_id = j.user_id AND a.job_id = "
        "j.job_id WHERE j.user_id = ? AND j.status = 'FAILED' AND j.easy_apply = 1 GROUP BY j.job_id "
        "HAVING COUNT(a.id) = 1 ORDER BY j.match_score DESC",
        (ctx.user_id,),
    ).fetchall()
    return [r[0] for r in rows if not any(w in (r[1] or "").lower() for w in NOT_RETRYABLE)]


def search_history(ctx: UserContext, conn: sqlite3.Connection, day: str) -> tuple[int, list[TargetState]]:
    """The loop's searches today, and per job target its last search (the daily run counts for every target)."""
    from jobagent.config import load_preferences
    from jobagent.core.clock import day_bounds_utc

    try:
        names = [n for n, c in load_preferences(ctx.paths.preferences).search_targets() if c.titles and c.locations]
    except Exception:  # noqa: BLE001  a broken preferences file: no searching (the Profile page says why)
        names = []
    lo, hi = day_bounds_utc(day)
    today = conn.execute(
        "SELECT COUNT(*) FROM agent_decisions WHERE user_id = ? AND day = ? AND action = 'search'",
        (ctx.user_id, day),
    ).fetchone()[0]
    daily = conn.execute(
        "SELECT MAX(started_at) FROM runs WHERE user_id = ? AND kind = 'daily' AND started_at >= ? AND started_at < ?",
        (ctx.user_id, lo, hi),
    ).fetchone()[0]
    daily_at = _utc(daily.replace(" ", "T")).isoformat(timespec="seconds") if daily else None
    out = []
    for name in names:
        row = conn.execute(
            "SELECT at, result, detail, args_json FROM agent_decisions WHERE user_id = ? AND action = 'search' "
            "AND target = ? ORDER BY id DESC LIMIT 1",
            (ctx.user_id, name),
        ).fetchone()
        t = TargetState(name)
        if row:
            t.last_search = row["at"]
            detail = json.loads(row["detail"] or "{}")
            with contextlib.suppress(ValueError, TypeError):
                t.last_saved = int(detail.get("saved"))
            with contextlib.suppress(KeyError, ValueError, TypeError, ZeroDivisionError):
                t.last_known = int(detail["known"]) / int(detail["cards"])
            args = json.loads(row["args_json"] or "[]")
            t.last_pages = int(args[args.index("--max-pages") + 1]) if "--max-pages" in args else 0
        if daily_at and (not t.last_search or daily_at > t.last_search):
            t.last_search, t.last_saved, t.last_pages, t.last_known = daily_at, None, 0, None
        out.append(t)
    return today, out


def daily_due(ctx: UserContext, conn: sqlite3.Connection, now: datetime, day: str) -> bool:
    """The 09:00 daily run (worker) is about to start and hasn't run today: don't drive Chrome at the same time.
    From 5 minutes before daily.at until its latest start (+ jitter) plus 30 minutes; never longer, in case the
    worker isn't running."""
    from jobagent.core.clock import day_bounds_utc

    d = ctx.app.daily
    if d.weekdays_only and now.weekday() >= 5:
        return False
    h, m = (int(x) for x in d.at.split(":"))
    start = now.replace(hour=h, minute=m, second=0, microsecond=0)
    if not (start - timedelta(minutes=5) <= now < start + timedelta(minutes=d.jitter_minutes + 30)):
        return False
    lo, hi = day_bounds_utc(day)
    ran = conn.execute(
        "SELECT 1 FROM runs WHERE user_id = ? AND kind = 'daily' AND started_at >= ? AND started_at < ? LIMIT 1",
        (ctx.user_id, lo, hi),
    ).fetchone()
    return ran is None


def stalls(conn: sqlite3.Connection, user_id: str, now_utc: datetime) -> dict[str, str]:
    """Actions that failed or changed nothing in the last STALL_MINUTES: not repeated until then."""
    since = (now_utc - timedelta(minutes=STALL_MINUTES)).isoformat(timespec="seconds")
    out: dict[str, str] = {}
    for action, ended in conn.execute(
        "SELECT action, MAX(ended_at) FROM agent_decisions WHERE user_id = ? AND ended_at >= ? "
        "AND result IN ('failed', 'no_progress') GROUP BY action",
        (user_id, since),
    ):
        out[action] = (_utc(ended) + timedelta(minutes=STALL_MINUTES)).isoformat(timespec="seconds")
    return out


def observe(
    ctx: UserContext,
    conn: sqlite3.Connection,
    *,
    now: datetime,
    spent: float,
    chrome_up: Callable[[], bool],
    busy: str | None = None,
    needs_you: str | None = None,
    skip: set[str] | frozenset = frozenset(),
) -> Observation:
    """The state the rules look at. `now` is local time; chrome_up is only asked when the browser could be used."""
    from jobagent.apply import report
    from jobagent.apply import review_queue as rq
    from jobagent.core.clock import local_today
    from jobagent.matching.learn import MIN_LABELS, learn_state

    s = ctx.app.agent
    day = local_today()
    uid = ctx.user_id
    lock = ctx.paths.root / "daily.lock"
    o = Observation(
        now=now.isoformat(timespec="seconds"),
        day=day,
        cap=ctx.app.run.daily_application_cap,
        sent_today=rq.sent_today(ctx, conn),
        spent=round(spent, 4),
        budget=ctx.app.daily.max_cost_usd,
        paused=ctx.paths.stop_file.exists(),
        in_hours=rq.in_hours(s.hours, now),
        daily_running=lock.exists() and time.time() - lock.stat().st_mtime < 6 * 3600,
        busy=busy,
        needs_you=needs_you,
        setup=" and ".join(ctx.llm.missing()) or None,
        base_pages=ctx.app.daily.discover_max_pages,
    )
    o.seconds_to_hours = _seconds_to_hours(s.hours, now)
    with contextlib.suppress(Exception):
        from jobagent.browser import cooldown

        if c := cooldown.active(ctx.paths.root):
            o.cooldown_until, o.cooldown_reason = c["until"], str(c.get("reason") or "")
    o.daily_running = o.daily_running or daily_due(ctx, conn, now, day)
    o.approved_unsent = conn.execute(
        "SELECT COUNT(DISTINCT r.job_id) FROM reviews r JOIN jobs j ON j.user_id = r.user_id AND j.job_id = r.job_id "
        "WHERE r.user_id = ? AND r.status = 'approved' AND j.status = 'APPROVED'",
        (uid,),
    ).fetchone()[0]
    o.pending_review = conn.execute(
        "SELECT COUNT(DISTINCT job_id) FROM reviews WHERE user_id = ? AND status = 'pending'", (uid,)
    ).fetchone()[0]
    o.questions = report.open_questions(conn, uid)
    o.unmatched = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE user_id = ? AND status = 'DISCOVERED'", (uid,)
    ).fetchone()[0]
    o.slots = rq.slots(ctx, conn)
    o.pool = rq.to_prepare(ctx, conn, skip=skip, spares=True) if o.slots else []
    with contextlib.suppress(Exception):
        o.stock = len(rq.waiting_jobs(ctx, conn))
    o.retryable = [j for j in retryable(ctx, conn) if j not in skip] if s.retry_failed else []
    with contextlib.suppress(Exception):
        st = learn_state(ctx, conn)
        after = ctx.app.daily.learn_after_labels
        o.labels_due = bool(after) and st["labels"] >= MIN_LABELS and st["new"] >= after
    with contextlib.suppress(Exception):
        from jobagent.bench.gate import fingerprint, fingerprint_parts, load_state

        st = load_state(ctx)
        o.gate_stale = st is None or st.fingerprint != fingerprint(fingerprint_parts(ctx, conn))
    with contextlib.suppress(Exception):
        o.unkeyed = conn.execute(
            "SELECT COUNT(*) FROM answers WHERE user_id = ? AND approved_by_user = 1 AND job_only = 0 "
            "AND question_canonical IS NULL",
            (uid,),
        ).fetchone()[0]
    o.searches_today, o.targets = search_history(ctx, conn, day)
    o.cost = estimates(conn, uid)
    o.stalled = stalls(conn, uid, datetime.now(UTC))
    if o.in_hours and not (o.paused or o.daily_running or busy or needs_you or o.cooldown_until):
        o.chrome_up = chrome_up()
    return o


# ------------------------------------------------------------------ the decision log


class DecisionsRepo:
    def __init__(self, ctx: UserContext, conn: sqlite3.Connection):
        self.uid, self.conn = ctx.user_id, conn

    def add(self, o: Observation, d: Decision) -> int:
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO agent_decisions (user_id, at, day, action, reason, target, args_json, state_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    self.uid,
                    datetime.now(UTC).isoformat(timespec="seconds"),
                    o.day,
                    d.action,
                    d.reason,
                    d.target,
                    json.dumps(d.args),
                    json.dumps(o.summary()),
                ),
            )
        return int(cur.lastrowid)

    def finish(self, row_id: int, result: str, detail: dict[str, Any] | None = None, cost: float = 0.0) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE agent_decisions SET ended_at = ?, result = ?, detail = ?, cost_usd = ? WHERE id = ? "
                "AND user_id = ?",
                (
                    datetime.now(UTC).isoformat(timespec="seconds"),
                    result,
                    json.dumps(detail or {}),
                    round(cost, 5),
                    row_id,
                    self.uid,
                ),
            )

    def last_wait(self, day: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM agent_decisions WHERE user_id = ? AND day = ? ORDER BY id DESC LIMIT 1", (self.uid, day)
        ).fetchone()

    def today(self, day: str, limit: int = 60) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT id, at, action, reason, target, ended_at, result, detail, cost_usd FROM agent_decisions "
            "WHERE user_id = ? AND day = ? ORDER BY id DESC LIMIT ?",
            (self.uid, day, limit),
        ).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"] or "{}")} for r in rows]

    def prune(self, days: int = 60) -> None:
        cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
        with self.conn:
            self.conn.execute("DELETE FROM agent_decisions WHERE user_id = ? AND at < ?", (self.uid, cutoff))


def progress(action: str, before: Observation, after: Observation) -> bool:
    """Did the action change what it was meant to change?"""
    if action == SEND:
        return after.approved_unsent < before.approved_unsent or after.sent_today > before.sent_today
    if action == MATCH:
        return after.unmatched < before.unmatched
    if action in (PREPARE, RETRY):
        done = (after.pending_review + after.questions + after.sent_today + after.approved_unsent) > (
            before.pending_review + before.questions + before.sent_today + before.approved_unsent
        )
        return done or len(after.pool) < len(before.pool) or len(after.retryable) < len(before.retryable)
    if action == CHECK:
        return not after.gate_stale
    if action == TIDY:
        return after.unkeyed < before.unkeyed
    return True


# ------------------------------------------------------------------ the loop (web UI service)


@dataclass
class Turn:
    row: int
    decision: Decision
    before: Observation
    spent_before: float
    log_start: int = 0


class AgentLoop:
    """Runs decide() in a background thread and acts through the Runner. One action at a time; it wakes when an
    action ends, when you press "Take next step now", and after each wait."""

    def __init__(self, runner, notify: Callable[[Any], None] | None = None):
        self.runner = runner
        self.notify = notify or (lambda n: None)
        self.wake = threading.Event()
        self.current: Turn | None = None
        self.last: dict[str, Any] | None = None  # the last decision (for the panel)
        self.next_at: datetime | None = None
        self.needs_you: str | None = None  # set when a command stopped on LinkedIn; cleared by step_now()
        self.needs_you_at: datetime | None = None  # when it was set (UTC)
        self.needs_you_strikes = 0  # stops in a row; each one waits longer before trying again
        self.notified: set[tuple[str, str]] = set()
        self._lock = threading.Lock()

    @property
    def ctx(self) -> UserContext:
        return self.runner.ctx

    # -- public

    def step_now(self) -> None:
        """You pressed "Take next step now" (or Resume): forget a LinkedIn stop and look again right away."""
        self.needs_you = None
        self.wake.set()

    def run_forever(self, first_delay: float = 120) -> None:
        time.sleep(first_delay)
        with contextlib.suppress(Exception):  # keep 60 days of decisions
            from jobagent.memory.db import connect

            conn = connect(self.ctx.db_path)
            try:
                DecisionsRepo(self.ctx, conn).prune(60)
            finally:
                conn.close()
        while True:
            wait = IDLE_S
            with contextlib.suppress(Exception):  # never let the loop die; the next turn tries again
                wait = self.turn()
            self.next_at = datetime.now(UTC) + timedelta(seconds=wait)
            self.wake.wait(timeout=max(30, wait))
            self.wake.clear()

    def turn(self) -> int:
        """One turn: observe, decide, act (or wait). Returns seconds until the next look."""
        ctx = self.ctx
        if not ctx.app.agent.enabled:
            self.last = {
                "action": OFF,
                "reason": "The agent loop is off (turn on Work all day in Settings → General).",
                "at": _now_iso(),
            }
            self.runner.auto_prepare()  # the old Review refill keeps working
            return max(60, ctx.app.daily.auto_prepare_minutes * 60 or IDLE_S)
        with self._lock:
            if self.current is not None:
                return WAIT_YOU_S  # an action of ours is still going; its end wakes us
            if self.needs_you and self.needs_you_at and datetime.now(UTC) >= self.needs_you_retry_at():
                self.needs_you = None  # try the browser again: you may have fixed it without pressing anything
            from jobagent.memory.db import connect

            conn = connect(ctx.db_path)
            try:
                with contextlib.suppress(Exception):  # Review packets that qualify are approved without you
                    ReviewsRepo(ctx, conn).auto_approve()
                o = self._observe(conn)
                d = decide(o, ctx.app.agent, datetime.now(UTC))
                repo = DecisionsRepo(ctx, conn)
                prev = repo.last_wait(o.day)
                if not d.works and prev is not None and prev["action"] == d.action and prev["reason"] == d.reason:
                    row = int(prev["id"])  # the same wait as before: don't log it again
                else:
                    row = repo.add(o, d)
                    if not d.works:
                        repo.finish(row, "wait")
                self.last = {"action": d.action, "reason": d.reason, "at": _now_iso(), "target": d.target}
                if not d.works:
                    self._maybe_notify(d, o)
                    return d.wait_s
                if not self.runner.launch_for_agent(d.action, d.args, on_done=self._done):
                    repo.finish(row, "skipped", {"why": "something else started first"})
                    return 60
                self.current = Turn(row, d, o, o.spent)
                return WAIT_YOU_S
            finally:
                conn.close()

    def needs_you_retry_at(self) -> datetime:
        minutes = min(NEEDS_YOU_RETRY_MAX, NEEDS_YOU_RETRY_MIN * 2 ** max(0, self.needs_you_strikes - 1))
        return (self.needs_you_at or datetime.now(UTC)) + timedelta(minutes=minutes)

    # -- internals

    def _observe(self, conn: sqlite3.Connection) -> Observation:
        from jobagent.core.clock import local_today

        r = self.runner
        busy = None
        with r._lock:
            r._poll()
            if r.current is not None:
                from jobagent.web.actions import LABELS

                busy = LABELS.get(r.current.kind, r.current.kind)
            elif r.queue or r.send_waiting:
                busy = "Your request"
            today = local_today()
            tried = {j for j, d in r.auto_tried.items() if d == today}
        return observe(
            self.ctx,
            conn,
            now=datetime.now(),
            spent=r._spent_today(),
            chrome_up=r._chrome_up,
            busy=busy,
            needs_you=self.needs_you,
            skip=tried,
        )

    def _done(self, returncode: int, log_tail: str) -> None:
        """The command we started has ended: record how it went, then take the next turn."""
        from jobagent.memory.db import connect

        turn, self.current = self.current, None
        if turn is None:
            return
        ctx = self.ctx
        conn = connect(ctx.db_path)
        try:
            after = self._observe(conn)
            cost = max(0.0, after.spent - turn.spent_before)
            detail: dict[str, Any] = {"exit": returncode}
            if returncode == EXIT_COOLING:
                result = "cooling"  # the command recorded the pause; the next turn sees it
                detail["note"] = _last_line(log_tail)[:200]
            elif returncode == EXIT_NEEDS_YOU:
                result = "needs_you"
                self.needs_you = _last_line(log_tail) or "a sign-in, checkpoint or CAPTCHA"
                self.needs_you_at = datetime.now(UTC)
                self.needs_you_strikes += 1
                detail["retry_at"] = self.needs_you_retry_at().isoformat(timespec="seconds")
            elif returncode != 0:
                result = "failed"
                detail["error"] = _last_line(log_tail)[:200]
            elif not progress(turn.decision.action, turn.before, after):
                result = "no_progress"
            else:
                result = "ok"
            if returncode == 0 and turn.decision.action in BROWSER_ACTIONS:
                self.needs_you_strikes = 0  # LinkedIn works again: forget past stops and pauses
                with contextlib.suppress(Exception):
                    from jobagent.browser import cooldown

                    cooldown.clear(ctx.paths.root)
            if turn.decision.action == SEARCH:
                detail.update(_search_stats(conn, ctx.user_id))
            if turn.decision.action in (PREPARE, RETRY):
                today = after.day
                ids = [turn.decision.args[i + 1] for i, a in enumerate(turn.decision.args) if a == "--job"]
                self.runner.auto_tried.update(dict.fromkeys(ids[: _n_jobs(PREPARE, turn.decision.args)], today))
            detail["sent_today"] = after.sent_today
            DecisionsRepo(ctx, conn).finish(turn.row, result, detail, cost)
        finally:
            conn.close()
        self.wake.set()

    def _maybe_notify(self, d: Decision, o: Observation) -> None:
        if d.action not in YOUR_MOVE | {GOAL_MET, BUDGET, EXHAUSTED}:
            return
        key = (o.day, d.action)
        if key in self.notified:
            return
        self.notified.add(key)
        from jobagent.core.notify import Notification

        path = "/reviews" if o.pending_review else "/questions" if o.questions else "/"
        title = {
            GOAL_MET: "Job Agent: today's goal met",
            BUDGET: "Job Agent: today's budget is spent",
            EXHAUSTED: "Job Agent: ran out of jobs to prepare",
        }.get(d.action, "Job Agent needs you")
        with contextlib.suppress(Exception):
            self.notify(
                Notification(title, d.reason, high=d.action == NEEDS_YOU, needs_you=d.action in YOUR_MOVE, path=path)
            )

    def status(self) -> dict[str, Any]:
        """For the Today page's Agent panel."""
        from jobagent.apply import review_queue as rq
        from jobagent.core.clock import local_today
        from jobagent.memory.db import connect

        ctx = self.ctx
        conn = connect(ctx.db_path)
        try:
            day = local_today()
            decisions = DecisionsRepo(ctx, conn).today(day)
            sent = rq.sent_today(ctx, conn)
            searches = sum(1 for x in decisions if x["action"] == SEARCH)
        finally:
            conn.close()
        cur = self.current
        return {
            "enabled": ctx.app.agent.enabled,
            "goal": {"sent": sent, "cap": ctx.app.run.daily_application_cap},
            "spend": {
                "spent": round(self.runner._spent_today(), 4),
                "budget": ctx.app.daily.max_cost_usd,
                "reserve": ctx.app.agent.budget_reserve_usd,
            },
            "searches": {"today": searches, "max": ctx.app.agent.max_searches_per_day},
            "hours": ctx.app.agent.hours,
            "now": {"action": cur.decision.action, "reason": cur.decision.reason} if cur else None,
            "last": self.last,
            "waiting_on_you": bool(self.last and self.last.get("action") in YOUR_MOVE) and cur is None,
            "next_at": self.next_at.isoformat(timespec="seconds") if self.next_at and cur is None else None,
            "decisions": decisions,
        }


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _last_line(text: str) -> str:
    lines = [x.strip() for x in (text or "").splitlines() if x.strip()]
    return lines[-1] if lines else ""


def _search_stats(conn: sqlite3.Connection, user_id: str) -> dict[str, int | None]:
    """The last search's new jobs saved, and how many of its results were jobs already found."""
    row = conn.execute(
        "SELECT stats_json FROM runs WHERE user_id = ? AND kind = 'search' ORDER BY started_at DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    with contextlib.suppress(Exception):
        st = json.loads(row[0])
        return {"saved": int(st.get("saved", 0)), "known": int(st.get("known", 0)), "cards": int(st.get("cards", 0))}
    return {"saved": None}
