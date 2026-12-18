"""The daily run, started inside the web app (docs/tech-design/18): at daily.at (local time, weekdays only if set,
plus a random 0..jitter minutes), through the same one-at-a-time Runner as every other action. So one container
runs everything; `jobagent worker` stays for running without the web app (never run both).

If something else is running at that moment, it tries again every minute until jitter + 60 minutes after the start
time (the agent loop holds off new work around then, see agent_loop.daily_due). Paused, or a daily run already
started today: that day is skipped.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from jobagent.core.clock import day_bounds_utc, local_today
from jobagent.memory.db import connect
from jobagent.workflow.daily import next_run

RETRY_SECONDS = 60


class DailySchedule:
    def __init__(
        self,
        runner: Any,
        *,
        now: Callable[[], datetime] = datetime.now,
        sleep: Callable[[float], None] = time.sleep,
        log: Callable[[str], None] = print,
    ) -> None:
        self.runner, self.now, self.sleep, self.log = runner, now, sleep, log
        self.next_at: datetime | None = None

    def ran_today(self) -> bool:
        ctx = self.runner.ctx
        lo, hi = day_bounds_utc(local_today(self.now()))
        conn = connect(ctx.db_path)
        try:
            row = conn.execute(
                "SELECT 1 FROM runs WHERE user_id = ? AND kind = 'daily' AND started_at >= ? AND started_at < ? "
                "LIMIT 1",
                (ctx.user_id, lo, hi),
            ).fetchone()
        finally:
            conn.close()
        return row is not None

    def start_once(self, when: datetime) -> str:
        """Start today's daily run: 'started', 'already' (ran today), 'paused', 'setup' (no models set yet) or
        'missed' (busy the whole time)."""
        if missing := self.runner.ctx.llm.missing():
            self.log(f"Daily run: skipped today, {' and '.join(missing)} not set (Settings).")
            return "setup"
        if self.ran_today():
            self.log("Daily run: already ran today, skipped.")
            return "already"
        give_up = when + timedelta(minutes=self.runner.ctx.app.daily.jitter_minutes + 60)
        while True:
            try:
                self.runner.start("daily")
            except ValueError as exc:
                if "Paused" in str(exc):
                    self.log("Daily run: skipped today, the agent is paused.")
                    return "paused"
                if self.now() >= give_up:
                    self.log(f"Daily run: skipped today, something else was running ({exc}).")
                    return "missed"
                self.sleep(RETRY_SECONDS)
                continue
            self.log("Daily run started.")
            return "started"

    def _plan_key(self) -> tuple[Any, ...]:
        """What the next start depends on: when it changes while waiting, the start is planned again."""
        d = self.runner.ctx.app.daily
        return (d.at, d.weekdays_only, d.jitter_minutes, os.environ.get("TZ", ""))

    def run_forever(self) -> None:
        while True:
            when = next_run(self.runner.ctx.app.daily, self.now())
            self.next_at = when
            self.log(f"Next daily run: {when:%a %Y-%m-%d %H:%M} (local time)")
            key = self._plan_key()
            changed = False
            while (left := (when - self.now()).total_seconds()) > 0:
                self.sleep(min(left, 60))
                if self._plan_key() != key:
                    changed = True
                    break
            if changed:
                continue
            try:
                self.start_once(when)
            except Exception as exc:  # never let the schedule thread die
                self.log(f"Daily run: could not start ({exc}).")
                self.sleep(RETRY_SECONDS)
