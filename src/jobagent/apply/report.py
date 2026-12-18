"""The daily report (implementation plan Phase 6): what was applied to, held, failed or is waiting for you.

Built from the applications table (one row per attempt) for one local day, plus the parked questions still
open, the daily cap and that day's model spend from the call log. Printed by `jobagent report` and saved as
data/users/<id>/reports/<date>.md.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from jobagent.core.clock import day_bounds_utc, local_day_of


@dataclass
class Attempt:
    job_id: str
    title: str
    company: str
    mode: str
    status: str  # SUBMITTED | HELD | FAILED | WAITING_FOR_USER | ...
    reason: str
    at: str
    submitted_at: str | None
    url: str


def attempts(conn: sqlite3.Connection, user_id: str, day: str) -> list[Attempt]:
    rows = conn.execute(
        "SELECT a.job_id, j.title, j.company, j.url, a.mode, a.result, a.started_at, a.submitted_at "
        "FROM applications a LEFT JOIN jobs j ON j.user_id = a.user_id AND j.job_id = a.job_id "
        "WHERE a.user_id = ? AND a.started_at >= ? AND a.started_at < ? ORDER BY a.started_at",
        (user_id, *day_bounds_utc(day)),
    ).fetchall()
    out = []
    for job_id, title, company, url, mode, result, at, sub in rows:
        status, _, reason = (result or "UNFINISHED").partition(": ")
        out.append(Attempt(job_id, title or "?", company or "?", mode, status, reason, at, sub, url or ""))
    return out


def llm_cost(call_log: Path, day: str) -> float:
    from jobagent.llm.usage import read_calls

    if not call_log.is_file():
        return 0.0
    return sum(r.get("cost_usd") or 0.0 for r in read_calls(call_log) if local_day_of(r.get("ts")) == day)


def render(
    day: str,
    items: list[Attempt],
    *,
    open_questions: int,
    cap: int,
    cost_usd: float,
    user_id: str,
    steps: dict | None = None,
) -> str:
    counts = Counter(a.status for a in items)
    submitted = [a for a in items if a.status == "SUBMITTED"]
    lines = [
        f"# Job applications - {day} ({user_id})",
        "",
        f"- Submitted: **{len(submitted)}** of a daily cap of {cap}",
        "- Attempts: " + (", ".join(f"{k} {v}" for k, v in counts.most_common()) or "none"),
        f"- Questions waiting for you: {open_questions}"
        + (" (`jobagent questions pending`)" if open_questions else ""),
        f"- Model spend today: ${cost_usd:.4f}",
    ]
    if steps:  # from the per-step log (apply.steps): success, path, time, cost per application
        from jobagent.apply.steps import render_markdown

        lines.extend(render_markdown(steps))

    def section(title: str, rows: list[Attempt], with_reason: bool) -> None:
        if not rows:
            return
        lines.extend(["", f"## {title}", ""])
        for a in rows:
            head = f"- {a.title} - {a.company} (`{a.job_id}`, {a.mode}, {a.submitted_at or a.at})"
            lines.append(head + (f": {a.reason}" if with_reason and a.reason else ""))
            if a.url:
                lines.append(f"  {a.url}")

    section("Submitted", submitted, False)
    section("Held at the review page", [a for a in items if a.status == "HELD"], True)
    section("Waiting for your answers", [a for a in items if a.status == "WAITING_FOR_USER"], True)
    section("Failed", [a for a in items if a.status == "FAILED"], True)
    other = [a for a in items if a.status not in ("SUBMITTED", "HELD", "WAITING_FOR_USER", "FAILED")]
    section("Other", other, True)
    return "\n".join(lines) + "\n"


def open_questions(conn: sqlite3.Connection, user_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM pending_questions WHERE user_id = ? AND resolved_at IS NULL", (user_id,)
    ).fetchone()
    return int(row[0])
