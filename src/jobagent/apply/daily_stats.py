"""Per-day statistics for the Reports tab: found, skipped, needs your call, prepared, approved, submitted, cost.

Days are your local days (stored times are UTC). Each number comes from what was recorded that day:

- found: new jobs saved by search (jobs.created_at), incl. those your rules filtered out at once;
- skipped: filtered by your rules (at search or match), skipped by the Matcher, or found closed / without
  Easy Apply when preparing;
- needs your call / matched: the Matcher's review / apply decisions (match runs);
- prepared: review packets made (reviews.created_at); approved / declined: your decisions (reviews.decided_at);
- submitted: applications sent (applications.submitted_at, as the daily cap counts them);
- cost: model spend (the call log).
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from jobagent.core.clock import day_bounds_utc, local_day_of, local_today
from jobagent.core.user_context import UserContext

COLUMNS = (
    ("found", "Found"),
    ("skipped", "Skipped"),
    ("needs_call", "Needs your call"),
    ("matched", "Matched apply"),
    ("prepared", "Prepared for Review"),
    ("approved", "Approved"),
    ("declined", "Declined"),
    ("submitted", "Submitted"),
    ("cost", "Model cost"),
)


def _days(n: int, today: str | None = None) -> list[str]:
    end = date.fromisoformat(today or local_today())
    return [(end - timedelta(days=i)).isoformat() for i in range(n)]


def daily_stats(
    ctx: UserContext, conn: sqlite3.Connection, days: int = 14, today: str | None = None
) -> list[dict[str, Any]]:
    """One row per local day, newest first, for the last `days` days (today included)."""
    wanted = _days(days, today)
    since = day_bounds_utc(wanted[-1])[0]
    rows: dict[str, dict[str, Any]] = {d: dict.fromkeys((k for k, _ in COLUMNS), 0) for d in wanted}
    uid = ctx.user_id

    def bump(ts: str | None, key: str, n: float = 1) -> None:
        day = local_day_of(ts)
        if day in rows:
            rows[day][key] += n

    for (ts,) in conn.execute("SELECT created_at FROM jobs WHERE user_id = ? AND created_at >= ?", (uid, since)):
        bump(ts, "found")
    for ts, raw in conn.execute(
        "SELECT started_at, stats_json FROM runs WHERE user_id = ? AND kind IN ('search', 'match') AND started_at >= ?",
        (uid, since),
    ):
        try:
            st = json.loads(raw or "{}") or {}
        except ValueError:
            continue
        dec = st.get("decisions") or {}  # match runs only
        filtered = sum(v for v in (st.get("filtered") or {}).values() if isinstance(v, int | float))
        bump(ts, "skipped", (dec.get("skip") or 0) + filtered)  # your rules (search or match), or the Matcher
        bump(ts, "needs_call", dec.get("review") or 0)
        bump(ts, "matched", dec.get("apply") or 0)
    for (ts,) in conn.execute(
        "SELECT MIN(started_at) FROM app_steps WHERE user_id = ? AND node = 'open' AND outcome = 'skipped' "
        "AND started_at >= ? GROUP BY job_id",
        (uid, since),
    ):
        bump(ts, "skipped")  # closed, or no Easy Apply any more, when it was being prepared
    for created, decided, status in conn.execute(
        "SELECT created_at, decided_at, status FROM reviews WHERE user_id = ? AND (created_at >= ? OR decided_at >= ?)",
        (uid, since, since),
    ):
        bump(created, "prepared")
        if decided and status in ("approved", "used"):
            bump(decided, "approved")
        elif decided and status == "declined":
            bump(decided, "declined")
    for (ts,) in conn.execute(
        "SELECT submitted_at FROM applications WHERE user_id = ? AND submitted_at >= ?", (uid, since)
    ):
        bump(ts, "submitted")
    _add_cost(ctx, rows)
    return [{"day": d, **rows[d]} for d in wanted]


def _add_cost(ctx: UserContext, rows: dict[str, dict[str, Any]]) -> None:
    from jobagent.llm.roles import call_log_path
    from jobagent.llm.usage import read_calls

    path = call_log_path(ctx)
    if not path.is_file():
        return
    for r in read_calls(path):
        day = local_day_of(r.get("ts"))
        if day in rows:
            rows[day]["cost"] += r.get("cost_usd") or 0.0


def totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {k: sum(r[k] for r in rows) for k, _ in COLUMNS}


def by_target(ctx: UserContext, conn: sqlite3.Connection, days: int = 14, today: str | None = None) -> list[dict]:
    """Jobs found in the period, per job target: how many, and where they stand now."""
    from jobagent.search.repo import job_target

    since = day_bounds_utc(_days(days, today)[-1])[0]
    out: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for row in conn.execute(
        "SELECT status, search_json FROM jobs WHERE user_id = ? AND created_at >= ?", (ctx.user_id, since)
    ):
        t = out[job_target(dict(row)) or "(before targets)"]
        t["found"] += 1
        status = row["status"]
        if status == "SUBMITTED":
            t["submitted"] += 1
        elif status in ("SKIPPED", "FILTERED_OUT"):
            t["skipped"] += 1
        elif status == "NEEDS_REVIEW":
            t["needs_call"] += 1
        elif status in ("AWAITING_APPROVAL", "APPROVED"):
            t["in_review"] += 1
    return sorted(({"target": k, **v} for k, v in out.items()), key=lambda r: -r["found"])
