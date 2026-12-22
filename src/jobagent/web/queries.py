"""Read-only data for the web UI pages (tech-design 17 §4). Every query is scoped to one user."""

from __future__ import annotations

import contextlib
import html
import json
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from jobagent.apply import report
from jobagent.apply.review import ReviewsRepo
from jobagent.browser.guards import DailyCap
from jobagent.core.clock import local_today
from jobagent.core.user_context import UserContext
from jobagent.llm.roles import call_log_path
from jobagent.search.repo import JobsRepo
from jobagent.workflow.daily import next_run


def today(ctx: UserContext, conn: sqlite3.Connection) -> dict[str, Any]:
    day = local_today()
    cap = DailyCap(conn, ctx.user_id, ctx.app.run.daily_application_cap)
    reviews = ReviewsRepo(ctx, conn)
    last = conn.execute(
        "SELECT * FROM runs WHERE user_id = ? AND kind = 'daily' ORDER BY started_at DESC, rowid DESC LIMIT 1",
        (ctx.user_id,),
    ).fetchone()
    last_run = None
    if last:
        stats = json.loads(last["stats_json"] or "{}")
        last_run = {**dict(last), "stats": stats, "worked_again_at": _worked_again_at(ctx, conn, last)}
    attempts = report.attempts(conn, ctx.user_id, day)
    return {
        "day": day,
        "sent": cap.used_today(),
        "cap": cap.cap,
        "to_review": len(reviews.list("pending")),
        # what a send can still use: the agent loop counts it the same way (an approval of a job that closed isn't)
        "approved": conn.execute(
            "SELECT COUNT(DISTINCT r.job_id) FROM reviews r JOIN jobs j ON j.user_id = r.user_id "
            "AND j.job_id = r.job_id WHERE r.user_id = ? AND r.status = 'approved' AND j.status = 'APPROVED'",
            (ctx.user_id,),
        ).fetchone()[0],
        "questions": report.open_questions(conn, ctx.user_id),
        "stock": _stock(ctx, conn),
        "auto_approve_above": ctx.app.apply.auto_approve_above,
        "spend": report.llm_cost(call_log_path(ctx), day),
        "budget": ctx.app.daily.max_cost_usd,
        "jobs": JobsRepo(ctx, conn).counts(),
        "attempts": attempts,
        "last_run": last_run,
        "next_run": next_run(ctx.app.daily, datetime.now()),
        "daily": ctx.app.daily,
        "stopped": ctx.paths.stop_file.exists(),
    }


def _worked_again_at(ctx: UserContext, conn: sqlite3.Connection, run: sqlite3.Row) -> str | None:
    """When LinkedIn first worked again after a blocked daily run, else None.

    Proof is a later search that read job cards, or a later apply run that took a job somewhere other than FAILED.
    (Blocked ones end as "failed", so they never count.)"""
    if run["status"] != "blocked":
        return None
    for r in conn.execute(
        "SELECT kind, ended_at, stats_json FROM runs WHERE user_id = ? AND kind IN ('search', 'apply') "
        "AND status = 'done' AND started_at >= ? ORDER BY started_at, rowid",
        (ctx.user_id, run["ended_at"] or run["started_at"]),
    ):
        stats = json.loads(r["stats_json"] or "{}")
        if r["kind"] == "search":
            worked = bool(stats.get("cards"))
        else:
            worked = any(v != "FAILED" for v in (stats.get("results") or {}).values())
        if worked:
            return r["ended_at"]
    return None


def _stock(ctx: UserContext, conn: sqlite3.Connection) -> dict[str, Any]:
    from jobagent.apply.review_queue import stock

    try:
        return stock(ctx, conn)
    except Exception:  # noqa: BLE001  a broken preferences file: show nothing rather than fail the page
        return {"waiting": 0, "days": 0, "target": 0}


def applications(
    ctx: UserContext,
    conn: sqlite3.Connection,
    *,
    status: str | None,
    q: str | None,
    limit: int = 200,
    every: bool = False,
) -> list[dict[str, Any]]:
    """One row per job (its latest attempt) with the job's status now; `every` lists each attempt instead. The
    status filter matches the job's status now (or, with `every`, each attempt's own result)."""
    rows = conn.execute(
        "SELECT a.id, a.job_id, a.mode, a.result, a.started_at, a.submitted_at, a.screenshot_path, a.resume_path, "
        "j.title, j.company, j.url, j.status AS job_status FROM applications a "
        "LEFT JOIN jobs j ON j.user_id = a.user_id AND j.job_id = a.job_id "
        "WHERE a.user_id = ? ORDER BY a.started_at DESC, a.rowid DESC LIMIT ?",
        (ctx.user_id, limit * 3),
    ).fetchall()
    waiting_on = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT job_id FROM pending_questions WHERE user_id = ? AND resolved_at IS NULL", (ctx.user_id,)
        )
    }
    out, seen = [], set()
    for r in rows:
        d = dict(r)
        d["status"], _, d["reason"] = (d["result"] or "UNFINISHED").partition(": ")
        d["now"] = d["job_status"] or d["status"]
        if d["now"] == "WAITING_FOR_USER" and d["job_id"] not in waiting_on:
            d["now"] = "ANSWERED"  # display only: every question answered, ready to prepare again
        if not every:
            if d["job_id"] in seen:
                continue
            seen.add(d["job_id"])
        if status and (d["status"] if every else (d["job_status"] or d["status"])) != status:
            continue
        if q and q.casefold() not in f"{d['title']} {d['company']} {d['job_id']}".casefold():
            continue
        out.append(d)
    return out[:limit]


def application(ctx: UserContext, conn: sqlite3.Connection, app_id: str) -> dict[str, Any] | None:
    r = conn.execute(
        "SELECT a.*, j.title, j.company, j.url FROM applications a "
        "LEFT JOIN jobs j ON j.user_id = a.user_id AND j.job_id = a.job_id WHERE a.user_id = ? AND a.id = ?",
        (ctx.user_id, app_id),
    ).fetchone()
    if r is None:
        return None
    d = dict(r)
    d["status"], _, d["reason"] = (d["result"] or "UNFINISHED").partition(": ")
    d["answers"] = json.loads(d.get("answers_json") or "[]")
    return d


def runs(ctx: UserContext, conn: sqlite3.Connection, *, kind: str | None, limit: int = 100) -> list[dict[str, Any]]:
    sql, args = "SELECT * FROM runs WHERE user_id = ?", [ctx.user_id]
    if kind:
        sql += " AND kind = ?"
        args.append(kind)
    rows = conn.execute(sql + " ORDER BY started_at DESC, rowid DESC LIMIT ?", [*args, limit]).fetchall()
    out = []
    for r in rows:
        stats = json.loads(r["stats_json"] or "{}")
        out.append({**dict(r), "stats": stats, "summary": run_summary(r["kind"], stats)})
    return out


def run_summary(kind: str, st: dict[str, Any]) -> str:
    """One readable line from a run's stats (cost has its own column; empty values are left out)."""
    if kind == "daily":
        sent, review, asks = (st.get(k) or 0 for k in ("submitted", "to_review", "questions"))
        line = f"{sent} sent · {review} to review · {asks} questions"
        return line + (f" · {st['message']}" if st.get("message") else "")
    if isinstance(st.get("results"), dict):
        return ", ".join(f"{k}: {v}" for k, v in st["results"].items())
    parts = []
    for k, v in st.items():
        if k == "cost_usd" or v is None or v == "" or isinstance(v, dict | list):
            continue
        parts.append(f"{k} {round(v, 3) if isinstance(v, float) else v}")
    return " · ".join(parts)


def run_kinds(ctx: UserContext, conn: sqlite3.Connection) -> list[str]:
    return [
        r[0] for r in conn.execute("SELECT DISTINCT kind FROM runs WHERE user_id = ? ORDER BY kind", (ctx.user_id,))
    ]


def reports(ctx: UserContext) -> list[str]:
    folder = ctx.paths.root / "reports"
    return sorted((p.stem for p in folder.glob("????-??-??.md")), reverse=True) if folder.is_dir() else []


def bench_reports(ctx: UserContext) -> list[dict[str, str]]:
    """Eval bench runs, newest first: name, when, verdict (from the report's JSON)."""
    folder = ctx.paths.root / "reports"
    out = []
    for p in sorted(folder.glob("bench-*.md"), reverse=True) if folder.is_dir() else []:
        verdict = "?"
        with contextlib.suppress(OSError, ValueError):
            verdict = json.loads(p.with_suffix(".json").read_text(encoding="utf-8")).get("verdict", "?")
        stamp = p.stem.removeprefix("bench-")
        out.append({"name": p.stem, "when": f"{stamp[:10]} {stamp[11:13]}:{stamp[13:15]}", "verdict": verdict})
    return out


def report_html(ctx: UserContext, day: str) -> str | None:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}|bench-\d{4}-\d{2}-\d{2}-\d{4}", day):
        return None
    path = ctx.paths.root / "reports" / f"{day}.md"
    return markdown_lite(path.read_text(encoding="utf-8")) if path.is_file() else None


def markdown_lite(text: str) -> str:
    """The report's small Markdown subset (headings, bullets, bold, code) to escaped HTML."""

    def inline(s: str) -> str:
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"`(.+?)`", r"<code>\1</code>", s)
        return re.sub(r"(https?://[^\s<]+)", r'<a href="\1" rel="noreferrer" target="_blank">\1</a>', s)

    out, in_list = [], False
    for line in text.splitlines():
        m = re.match(r"^(#{1,3}) (.*)", line)
        if line.startswith("- ") or (in_list and line.startswith("  ")):
            if not in_list:
                out.append("<ul>")
                in_list = True
            if line.startswith("- "):
                out.append(f"<li>{inline(line[2:])}")
            else:
                out.append(f"<br><span class=muted>{inline(line.strip())}</span>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if m:
            n = len(m.group(1)) + 1
            out.append(f"<h{n}>{inline(m.group(2))}</h{n}>")
        elif line.strip():
            out.append(f"<p>{inline(line)}</p>")
    if in_list:
        out.append("</ul>")
    return "\n".join(out)


def inside(base: Path, raw: str) -> Path | None:
    """`raw` (relative to `base`, or absolute) resolved, if it stays inside `base`; else None. Checked before the
    file system is asked anything about the path, so a request can't even learn whether a file elsewhere exists."""
    try:
        root = os.path.realpath(base) + os.sep
        full = os.path.realpath(os.path.join(root, raw))
    except (OSError, ValueError):
        return None
    if not full.startswith(root):  # the form CodeQL recognizes as a path check (py/path-injection)
        return None
    return Path(full)


def safe_file(ctx: UserContext, raw: str) -> Path | None:
    """A screenshot under this user's folder or one of your resumes, or None (no other files, no path tricks)."""
    suffix = Path(raw).suffix.lower()
    if suffix in (".png", ".jpg", ".jpeg"):
        path = inside(ctx.paths.root, raw)
    elif suffix in (".pdf", ".docx", ".txt"):  # your resumes (uploaded or rendered), nothing else
        path = inside(ctx.paths.resumes, raw)
    else:
        return None
    return path if path is not None and path.is_file() else None
