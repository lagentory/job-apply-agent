"""Per-step log of each application (docs/workflow/11-step-logs.md), in the `app_steps` table.

One row per graph step (open, decide, ask_user, fill, advance, gate, confirm, submit, record): time (with the
deliberate pacing split out), model calls and cost, field counts and an outcome. Never answer, question or profile
text, so the rows are safe to keep, export and send to tracing tools.

From these rows: the path each application took (trajectory), where it stopped, time and cost per application,
and how much it needed you.
"""

from __future__ import annotations

import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from jobagent.core.user_context import UserContext

YOUR_SOURCES = {"history", "fixed", "user", "approved"}  # filled from your own answers
MODEL_SOURCES = {"profile", "computed", "llm_inferred"}  # filled from what the model worked out
SQL_TS = "%Y-%m-%d %H:%M:%S"  # UTC, the format the other tables use (core.clock)
FILLS = {"fill", "upload"}
FINAL_OK = {"SUBMITTED", "AWAITING_APPROVAL", "HELD", "APPROVED"}  # reached the review page (or sent)


class StepsRepo:
    def __init__(self, ctx: UserContext, conn: sqlite3.Connection):
        self.conn, self.user_id = conn, ctx.user_id

    def add(self, **row: Any) -> None:
        cols = ["user_id", *row]
        with self.conn:
            self.conn.execute(
                f"INSERT INTO app_steps ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                (self.user_id, *row.values()),
            )

    def for_job(self, job_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM app_steps WHERE user_id = ? AND job_id = ? ORDER BY id", (self.user_id, job_id)
        ).fetchall()
        return [dict(r) for r in rows]

    def for_app(self, app_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM app_steps WHERE user_id = ? AND app_id = ? ORDER BY id", (self.user_id, app_id)
        ).fetchall()
        return [dict(r) for r in rows]

    def since(self, start_utc: str, end_utc: str = "9999") -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM app_steps WHERE user_id = ? AND started_at >= ? AND started_at < ? ORDER BY id",
            (self.user_id, start_utc, end_utc),
        ).fetchall()
        return [dict(r) for r in rows]

    def prune(self, keep_days: int) -> int:
        if keep_days <= 0:
            return 0
        cutoff = (datetime.now(UTC) - timedelta(days=keep_days)).strftime(SQL_TS)
        with self.conn:
            cur = self.conn.execute(
                "DELETE FROM app_steps WHERE user_id = ? AND started_at < ?", (self.user_id, cutoff)
            )
        return cur.rowcount


# ------------------------------------------------------------------ recording


def _usage(lms: list[Any]) -> tuple[int, int, float]:
    calls = hits = 0
    cost = 0.0
    for u in {id(lm): getattr(lm, "usage", None) for lm in lms if lm is not None}.values():
        if u is not None:
            calls, hits, cost = calls + u.calls, hits + u.cache_hits, cost + u.cost_usd
    return calls, hits, cost


def counts(node: str, state: dict[str, Any], out: dict[str, Any]) -> dict[str, int]:
    """Field counts for one step, from the graph state before it and the update it returned."""
    c = {"fields": 0, "filled": 0, "from_memory": 0, "from_model": 0, "asked": 0, "form_errors": 0}
    if node == "decide" and out.get("decisions") is not None:
        ds = out["decisions"]
        c["fields"] = len(ds)
        c["asked"] = sum(d.get("action") == "ask" for d in ds)  # counted here only (ask_user handles them)
        c["from_memory"] = sum(d.get("action") in FILLS and d.get("source") in YOUR_SOURCES for d in ds)
        c["from_model"] = sum(d.get("action") in FILLS and d.get("source") in MODEL_SOURCES for d in ds)
    elif node == "fill":
        c["filled"] = sum(d.get("action") in FILLS and d.get("value") is not None for d in state.get("decisions", []))
    elif node == "advance" and out.get("error_rounds", 0) > state.get("error_rounds", 0):
        c["form_errors"] = 1
    return c


def outcome(node: str, state: dict[str, Any], out: dict[str, Any]) -> str:
    """What the step led to: the job's result when it ended there, else what happened on the page."""
    if out.get("result"):
        return str(out["result"]).lower()
    if node == "advance":
        if out.get("error_rounds", 0) > state.get("error_rounds", 0):
            return "form_error"
        if out.get("stuck_rounds", 0) > state.get("stuck_rounds", 0):
            return "stuck"
        if (out.get("step") or {}).get("is_review"):
            return "review_page"
        return "next_page"
    if node == "ask_user":
        return "answered"
    if node == "gate":
        return "cleared" if out.get("approved") else "confirm"
    return "ok"


@dataclass
class StepRecorder:
    """Writes one row per graph step. Lives on the apply Runtime; `lms` are the models whose spend counts,
    `pacer` the browser pacer (its waits are reported apart from real work)."""

    repo: StepsRepo
    run_id: str | None = None
    lms: list[Any] = field(default_factory=list)
    pacer: Any = None
    seq: Counter = field(default_factory=Counter)

    def run(self, node: str, state: dict[str, Any], fn: Callable[[], dict]) -> dict:
        from langgraph.errors import GraphInterrupt

        calls0, hits0, cost0 = _usage(self.lms)
        pace0 = getattr(self.pacer, "total_s", 0.0)
        started = datetime.now(UTC).strftime(SQL_TS)
        t0 = time.monotonic()
        try:
            out = fn() or {}
        except GraphInterrupt:
            raise  # waiting for you: the step is recorded when it runs again with your reply
        except Exception as exc:
            self._write(node, state, {}, started, t0, calls0, hits0, cost0, pace0, f"error:{type(exc).__name__}")
            raise
        self._write(node, state, out, started, t0, calls0, hits0, cost0, pace0, outcome(node, state, out))
        return out

    def _write(self, node, state, out, started, t0, calls0, hits0, cost0, pace0, result) -> None:
        try:
            calls, hits, cost = _usage(self.lms)
            job_id = state.get("job_id") or ""
            self.seq[job_id] += 1
            self.repo.add(
                run_id=self.run_id or state.get("run_id"),
                job_id=job_id,
                app_id=out.get("app_id") or state.get("app_id") or None,
                mode=state.get("mode"),
                seq=self.seq[job_id],
                node=node,
                page=out.get("pages_seen") or state.get("pages_seen"),
                started_at=started,
                ms_total=int((time.monotonic() - t0) * 1000),
                ms_pacing=int((getattr(self.pacer, "total_s", 0.0) - pace0) * 1000),
                model_calls=calls - calls0,
                cache_hits=hits - hits0,
                cost_usd=round(cost - cost0, 6),
                outcome=result,
                **counts(node, state, out),
            )
        except Exception:  # noqa: BLE001, S110  the log must never break an application
            pass


# ------------------------------------------------------------------ summaries


@dataclass
class AppSummary:
    job_id: str
    app_id: str | None
    started_at: str
    steps: int = 0
    pages: int = 0
    retries: int = 0  # form errors + stuck rounds
    wasted: int = 0  # the same page decided more than once without a form error
    ms_total: int = 0
    ms_pacing: int = 0
    cost_usd: float = 0.0
    model_calls: int = 0
    filled: int = 0
    from_memory: int = 0
    from_model: int = 0
    asked: int = 0
    last_node: str = ""
    result: str = ""

    @property
    def reached_review(self) -> bool:
        return self.result.upper() in FINAL_OK

    @property
    def stopped_at(self) -> str:
        return f"{self.last_node}: {self.result}"


def by_application(rows: list[dict[str, Any]]) -> list[AppSummary]:
    """Group step rows into one summary per application attempt (app_id, else job and run)."""
    apps: dict[tuple, AppSummary] = {}
    decided: dict[tuple, Counter] = {}
    for r in rows:
        key = (r["app_id"] or "", r["job_id"], r["run_id"] or "")
        if r["app_id"] is None and r["node"] == "open":
            key = (f"open:{r['id']}", r["job_id"], r["run_id"] or "")
        a = apps.get(key) or apps.setdefault(key, AppSummary(r["job_id"], r["app_id"], r["started_at"]))
        a.steps += 1
        a.pages = max(a.pages, r["page"] or 0)
        a.ms_total += r["ms_total"]
        a.ms_pacing += r["ms_pacing"]
        a.cost_usd += r["cost_usd"]
        a.model_calls += r["model_calls"]
        a.filled += r["filled"]
        a.from_memory += r["from_memory"]
        a.from_model += r["from_model"]
        a.asked += r["asked"]
        if r["outcome"] in ("form_error", "stuck"):
            a.retries += 1
        if r["node"] == "decide":
            seen = decided.setdefault(key, Counter())
            seen[r["page"]] += 1
        a.last_node, a.result = r["node"], r["outcome"]
    for key, seen in decided.items():
        apps[key].wasted = max(sum(n - 1 for n in seen.values()) - apps[key].retries, 0)
    return list(apps.values())


def summarize(apps: list[AppSummary]) -> dict[str, Any]:
    """Figures over many applications: success, path, time, cost, how much they needed you."""
    finished = [a for a in apps if a.last_node == "record"]
    n = len(finished)
    if not n:
        return {"applications": 0}

    def avg(xs: list[float]) -> float:
        return sum(xs) / len(xs) if xs else 0.0

    results = Counter(a.result.upper() for a in finished)
    stops = Counter(a.stopped_at for a in finished if not a.reached_review and a.result.upper() != "SKIPPED")
    fields = sum(a.filled for a in finished)
    return {
        "applications": n,
        "reached_review": sum(a.reached_review for a in finished),
        "results": dict(results.most_common()),
        "avg_steps": avg([a.steps for a in finished]),
        "avg_pages": avg([a.pages for a in finished]),
        "retry_rate": sum(a.retries > 0 for a in finished) / n,
        "stuck_or_wasted": sum(a.wasted > 0 or a.retries > 1 for a in finished),
        "avg_seconds": avg([a.ms_total / 1000 for a in finished]),
        "avg_work_seconds": avg([(a.ms_total - a.ms_pacing) / 1000 for a in finished]),
        "avg_cost_usd": avg([a.cost_usd for a in finished]),
        "total_cost_usd": sum(a.cost_usd for a in finished),
        "asked_per_app": avg([a.asked for a in finished]),
        "from_memory_share": (sum(a.from_memory for a in finished) / fields) if fields else None,
        "top_stops": stops.most_common(5),
    }


def application_steps(ctx: UserContext, conn: sqlite3.Connection, job_id: str) -> list[dict[str, Any]]:
    """Each attempt of one job, newest first, with its steps: for the job's page in the web UI."""
    rows = StepsRepo(ctx, conn).for_job(job_id)
    out = []
    for a in reversed(by_application(rows)):
        mine = [r for r in rows if (r["app_id"] or None) == a.app_id and (a.app_id or r["started_at"] >= a.started_at)]
        out.append({"summary": a, "steps": mine})
    return out


def day_summary(ctx: UserContext, conn: sqlite3.Connection, day: str) -> dict[str, Any]:
    """`summarize` over the applications that started on your local `day`."""
    from jobagent.core.clock import day_bounds_utc

    return summarize(by_application(StepsRepo(ctx, conn).since(*day_bounds_utc(day))))


def render_markdown(s: dict[str, Any]) -> list[str]:
    """The daily report's "How the applications went" section (empty when nothing ran)."""
    n = s.get("applications", 0)
    if not n:
        return []
    mem = s["from_memory_share"]
    lines = [
        "",
        "## How the applications went",
        "",
        f"- Reached the review page (or sent): **{s['reached_review']} of {n}**"
        + " ("
        + ", ".join(f"{k.lower().replace('_', ' ')} {v}" for k, v in s["results"].items())
        + ")",
        f"- Path: {s['avg_steps']:.1f} steps and {s['avg_pages']:.1f} pages per application; "
        f"{s['retry_rate']:.0%} needed a retry; {s['stuck_or_wasted']} looped or repeated a page",
        f"- Time: {s['avg_seconds']:.0f} s per application ({s['avg_work_seconds']:.0f} s of it real work, "
        "the rest deliberate pauses)",
        f"- Model cost: ${s['avg_cost_usd']:.4f} per application, ${s['total_cost_usd']:.4f} in all",
        f"- Needed you: {s['asked_per_app']:.1f} questions per application"
        + (f"; {mem:.0%} of filled fields came from your own answers" if mem is not None else ""),
    ]
    if s["top_stops"]:
        lines.append(
            "- Where the others stopped: " + "; ".join(f"{k.replace('_', ' ')} ({v})" for k, v in s["top_stops"])
        )
    return lines
