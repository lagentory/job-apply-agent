"""The daily run (tech-design 17 §5): preflight, then discover → match → tailor → submit approved → prepare → report.

This module holds the orchestration only; each step is a callable supplied by the caller (the CLI wires the real
search, matcher, tailoring and apply runs), so the rules are testable without a browser:

- One run per user at a time: a lock file (`daily.lock`, stale after 6 hours).
- Preflight: stop file, today's model spend under `daily.max_cost_usd`, the browser. Chrome not reachable is retried
  for `chrome_wait_minutes`, then the browser steps are skipped (matching and tailoring still run). A login wall,
  checkpoint or CAPTCHA stops the run: you fix it by hand.
- Before each step the spend is checked again; a blocked page during a step stops the rest.
- A step that fails is recorded and the run goes on with the next one.
- When the run ends: a summary for the notification and the runs table.
"""

from __future__ import annotations

import json
import os
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from jobagent.config import DailySettings

ORDER = ("learn", "discover", "match", "tailor", "submit_approved", "prepare", "bench")
BROWSER_STEPS = {"discover", "submit_approved", "prepare"}

# What the browser check returns.
READY, UNREACHABLE, SIGNED_OUT, BLOCKED = "ready", "unreachable", "signed_out", "blocked"
COOLING = "cooling"  # LinkedIn asked to slow down: browser steps wait, the rest run


class StepBlocked(Exception):  # noqa: N818  raised by a step when LinkedIn shows a login wall / checkpoint / CAPTCHA
    def __init__(self, message: str = "", *, rate_limited: bool = False):
        super().__init__(message)
        self.rate_limited = rate_limited  # LinkedIn said to slow down: a pause, not something for you to fix


class RunLocked(RuntimeError):
    pass


@dataclass
class StepResult:
    name: str
    status: str  # done | skipped | failed | blocked
    detail: str = ""
    stats: dict[str, Any] = field(default_factory=dict)


@dataclass
class DailyResult:
    status: str  # done | partial | blocked | stopped | budget
    browser: str
    steps: list[StepResult] = field(default_factory=list)
    message: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "browser": self.browser,
            "message": self.message,
            "steps": [s.__dict__ for s in self.steps],
        }


# ------------------------------------------------------------------ lock


class DailyLock:
    """One daily run per user. A lock older than `stale_s` (a crashed run) is taken over."""

    def __init__(self, path: Path, stale_s: float = 6 * 3600):
        self.path = path
        self.stale_s = stale_s

    def __enter__(self) -> DailyLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                age = time.time() - self.path.stat().st_mtime
                if age < self.stale_s:
                    raise RunLocked(
                        f"a daily run is already going (lock {self.path}, {age / 60:.0f} min old)"
                    ) from None
                self.path.unlink(missing_ok=True)
                continue
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps({"pid": os.getpid(), "started": datetime.now().isoformat(timespec="seconds")}))
            return self
        raise RunLocked(f"could not take the lock {self.path}")

    def __exit__(self, *exc) -> None:
        self.path.unlink(missing_ok=True)


# ------------------------------------------------------------------ schedule


def next_run(settings: DailySettings, now: datetime, rng: random.Random | None = None) -> datetime:
    """The next start: `at` (local time) on an allowed day, plus a random 0..jitter minutes."""
    hour, minute = (int(x) for x in settings.at.split(":"))
    day = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if day <= now:
        day += timedelta(days=1)
    while settings.weekdays_only and day.weekday() >= 5:
        day += timedelta(days=1)
    jitter = (rng or random).uniform(0, settings.jitter_minutes * 60) if settings.jitter_minutes else 0
    return day + timedelta(seconds=jitter)


# ------------------------------------------------------------------ the run


def run_daily(
    settings: DailySettings,
    *,
    steps: dict[str, Callable[[], dict[str, Any]]],
    check_browser: Callable[[], tuple[str, str]],
    spent_today: Callable[[], float],
    stop_requested: Callable[[], str | None] = lambda: None,
    log: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
) -> DailyResult:
    """Run the steps in ORDER (those present in `steps`). Never raises for a step failure; see DailyResult."""
    if reason := stop_requested():
        return DailyResult("stopped", "not checked", message=reason)
    if (spent := spent_today()) >= settings.max_cost_usd:
        return DailyResult("budget", "not checked", message=f"model spend today ${spent:.2f} >= cap")

    browser, why = check_browser()
    tries = int(settings.chrome_wait_minutes)
    while browser == UNREACHABLE and tries > 0:
        log(f"Chrome not reachable ({why}); retrying in 60 s ({tries} min left)")
        sleep(60)
        tries -= 1
        browser, why = check_browser()
    if browser in (SIGNED_OUT, BLOCKED):
        return DailyResult("blocked", browser, message=f"LinkedIn needs you: {why}")

    result = DailyResult("done", browser)
    for name in ORDER:
        fn = steps.get(name)
        if fn is None:
            continue
        if name in BROWSER_STEPS and browser != READY:
            result.steps.append(StepResult(name, "skipped", f"browser {browser}: {why}"))
            continue
        if reason := stop_requested():
            result.steps.append(StepResult(name, "skipped", reason))
            result.status, result.message = "stopped", reason
            break
        if (spent := spent_today()) >= settings.max_cost_usd:
            result.steps.append(StepResult(name, "skipped", f"model spend today ${spent:.2f} reached the cap"))
            result.status = "budget"
            result.message = f"daily model budget ${settings.max_cost_usd:.2f} reached"
            break
        log(f"step {name}")
        try:
            stats = fn() or {}
            result.steps.append(StepResult(name, "done", stats=stats))
        except StepBlocked as exc:
            if exc.rate_limited:  # not yours to fix: skip the browser for now, keep going without it
                result.steps.append(StepResult(name, "skipped", str(exc)))
                browser, why = COOLING, str(exc)
                continue
            result.steps.append(StepResult(name, "blocked", str(exc)))
            result.status, result.message = "blocked", f"LinkedIn needs you: {exc}"
            break
        except Exception as exc:  # noqa: BLE001  one failed step must not cost the rest of the day
            result.steps.append(StepResult(name, "failed", f"{type(exc).__name__}: {exc}"))
            result.status = "partial"
    if browser == COOLING and result.status in ("done", "partial"):
        result.status = "partial"
        result.message = result.message or f"{why}; the agent picks the browser steps up after the pause"
    elif browser != READY and result.status == "done":
        result.status = "partial"
        result.message = result.message or f"browser steps skipped: {why}"
    return result


def summary_line(counts: dict[str, int], result: DailyResult) -> str:
    """The notification text, e.g. '2 sent · 4 to review · 1 question'."""
    if result.status == "blocked":
        return f"Job Agent: {result.message}"
    parts = [
        f"{counts.get('submitted', 0)} sent",
        f"{counts.get('to_review', 0)} to review",
        f"{counts.get('questions', 0)} question{'s' if counts.get('questions', 0) != 1 else ''}",
    ]
    bench = next((s for s in result.steps if s.name == "bench" and s.status == "done"), None)
    if bench and bench.stats.get("verdict"):
        parts.append(f"bench {bench.stats['verdict']}")
    tail = f" ({result.message})" if result.message else ""
    return "Job Agent: " + " · ".join(parts) + tail


def daily_notification(counts: dict[str, int], result: DailyResult):
    """The daily run's notification: title by outcome, the summary line, and the UI page that needs you."""
    from jobagent.core.notify import Notification

    body = summary_line(counts, result).removeprefix("Job Agent: ")
    if result.status == "blocked":
        return Notification("Job Agent: LinkedIn needs you", body, high=True, needs_you=True, path="/")
    failed = result.status in ("partial", "budget")  # a step failed, or the day's model budget ran out
    waiting = counts.get("to_review", 0) or counts.get("questions", 0)
    path = "/reviews" if counts.get("to_review") else "/questions" if counts.get("questions") else "/"
    title = "Job Agent: daily run had problems" if failed else "Job Agent: daily run done"
    if result.status == "stopped":
        title = "Job Agent: daily run paused"  # you paused it (stop file); resume and run again
    return Notification(title, body, high=failed, needs_you=bool(waiting) or failed, path=path)


def send_notification(results: dict[str, str]):
    """After `submit-approved --unattended` (the UI's "Send approved now")."""
    from jobagent.core.notify import Notification

    sent = sum(v == "SUBMITTED" for v in results.values())
    back = sum(v == "AWAITING_APPROVAL" for v in results.values())
    other = len(results) - sent - back
    parts = [f"{sent} sent"] + ([f"{back} back to review (form changed)"] if back else [])
    parts += [f"{other} not sent (a new question, held or failed)"] if other else []
    path = "/reviews" if back else "/applications?status=SUBMITTED" if sent else "/applications"
    return Notification(
        "Job Agent: send approved", " · ".join(parts), high=bool(other), needs_you=bool(back or other), path=path
    )
