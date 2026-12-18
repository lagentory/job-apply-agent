"""What the web UI can change (tech-design 17 §4, step 7d): questions, pause/resume, and runs started in the background.

Review approve/decline/edit live on `ReviewsRepo`. Nothing here submits an application by itself: "Send approved
now" and "Run daily now" start the same CLI commands you would type (`submit-approved`, `daily`), which send only
what you approved and still check the daily cap, the stop file and the approved-answers hash.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jobagent.apply.repo import TRANSITIONS, ApplyRepo
from jobagent.core.user_context import UserContext
from jobagent.qa.memory import AnswersRepo, CatalogRepo
from jobagent.qa.types import SENSITIVE_ROOTS, FormField, job_specific, map_to_field, norm_text, root_of

# --------------------------------------------------------------------- matches

MATCH_STATUSES = ("NEEDS_REVIEW", "MATCHED", "SKIPPED")


MATCH_SORTS = {"score": "Best score", "newest": "Newest posting, then score"}


def match_list(ctx: UserContext, conn: sqlite3.Connection, status: str, sort: str = "score") -> list[dict[str, Any]]:
    """Jobs the Matcher decided on, with its reasons, for you to send to apply or skip. sort: "score" = best
    score first; "newest" = by posting day (newest first), best score first within a day."""
    from jobagent.apply.review_queue import posted_estimate
    from jobagent.search.repo import JobsRepo

    if status not in MATCH_STATUSES:
        raise ValueError(f"status must be one of {', '.join(MATCH_STATUSES)}")
    if sort not in MATCH_SORTS:
        raise ValueError(f"sort must be one of {', '.join(MATCH_SORTS)}")
    out = [match_entry(job) for job in JobsRepo(ctx, conn).list(status)]
    for j in out:  # posting day in your time zone (LinkedIn says "Posted 3 days ago", relative to when it was found)
        posted = posted_estimate(j.get("posted_at"), j.get("created_at"))
        j["posted_day"] = posted.astimezone().date() if posted else None
    out.sort(key=lambda j: (j["score"] is None, -(j["score"] or 0), j["title"] or ""))
    if sort == "newest":  # stable sort: within a day, the score order above is kept
        out.sort(key=lambda j: j["posted_day"].toordinal() if j["posted_day"] else 0, reverse=True)
    return out


def likely_review_jobs(ctx: UserContext, conn: sqlite3.Connection) -> list[str]:
    """Undecided jobs good enough to prepare for Review, best first (Easy Apply, not declined before). The
    score floor follows your decisions: see apply/review_queue.py."""
    from jobagent.apply.review_queue import candidates

    return candidates(ctx, conn)


def match_for(ctx: UserContext, conn: sqlite3.Connection, job_id: str) -> dict[str, Any] | None:
    """The Matcher's view of one job (score, reasons, gaps), for the Review page."""
    from jobagent.search.repo import JobsRepo

    job = JobsRepo(ctx, conn).get(job_id)
    return match_entry(job) if job and job.get("match_json") else None


def match_entry(job: dict[str, Any]) -> dict[str, Any]:
    from jobagent.core.untrusted import suspicious
    from jobagent.matching.label import matcher_guess, user_label
    from jobagent.matching.match import decision_reason
    from jobagent.programs.matcher import MatchResult

    match = json.loads(job["match_json"]) if job.get("match_json") else {}
    guess = matcher_guess(job) or {}
    why = ""
    if guess:
        try:
            why = decision_reason(MatchResult(**guess), limit=400)
        except (TypeError, ValueError):
            why = guess.get("summary", "")
    return {
        **{k: job.get(k) for k in ("job_id", "title", "company", "location", "workplace_type", "url")},
        **{k: job.get(k) for k in ("posted_at", "salary_text", "seniority", "created_at", "description")},
        "score": None if job.get("match_score") is None else round(job["match_score"]),
        "decision": guess.get("decision"),
        "why": why or match.get("error") or match.get("filtered_reason") or "",
        "strengths": [s.get("point", "") for s in guess.get("strengths", []) if s.get("point")],
        "gaps": [(g.get("requirement", ""), bool(g.get("must_have"))) for g in guess.get("gaps", [])],
        "adjustments": match.get("adjustments") or [],
        "label": user_label(job),
        "suspicious": suspicious(job.get("description")),
    }


def label_from_review(ctx: UserContext, conn: sqlite3.Connection, job_id: str, decision: str) -> bool:
    """Approving a review is an 'apply' label and declining a 'skip' one: both teach the Matcher (see
    `jobagent learn`). Never fails the approval: returns False when the job can't be labelled."""
    from jobagent.config import load_preferences
    from jobagent.matching.label import record_label, user_label
    from jobagent.profile.store import load_profile
    from jobagent.search.repo import JobsRepo

    try:
        job = JobsRepo(ctx, conn).get(job_id)
        if not job or not job.get("description"):
            return False
        if (user_label(job) or {}).get("decision") == decision:
            return True  # you already said so on Matches
        record_label(
            ctx,
            conn,
            job,
            decision,
            profile=load_profile(ctx),
            prefs=load_preferences(ctx.paths.preferences),
            note="from Review",
            set_status=False,
        )
        return True
    except Exception:  # noqa: BLE001  a label is a bonus; the decision itself already happened
        return False


def label_job(ctx: UserContext, conn: sqlite3.Connection, job_id: str, decision: str, note: str = "") -> str:
    """Your call on one job: apply (MATCHED: the next daily run prepares it) or skip. Saved as a Matcher example."""
    from jobagent.config import load_preferences
    from jobagent.matching.label import record_label
    from jobagent.profile.store import load_profile
    from jobagent.search.repo import JobsRepo

    if decision not in ("apply", "skip", "review"):
        raise ValueError("Choose apply or skip.")
    job = JobsRepo(ctx, conn).get(job_id)
    if job is None:
        raise KeyError(job_id)
    if job["status"] not in MATCH_STATUSES:
        raise ValueError(f"This job is {job['status']}: it can't be relabelled here.")
    profile = load_profile(ctx)
    if profile is None:
        raise ValueError("No profile yet: import your resume first.")
    record_label(ctx, conn, job, decision, profile=profile, prefs=load_preferences(ctx.paths.preferences), note=note)
    return f"{job.get('title') or job_id} - {job.get('company') or ''}".strip(" -")


# --------------------------------------------------------------------- questions


def pending_questions(ctx: UserContext, conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Open parked questions, one entry per distinct question with every job waiting on it."""
    rows = conn.execute(
        "SELECT p.*, j.title, j.company, j.url, j.match_score, j.location, j.workplace_type, j.posted_at, "
        "j.created_at AS found_at FROM pending_questions p "
        "LEFT JOIN jobs j ON j.user_id = p.user_id AND j.job_id = p.job_id "
        "WHERE p.user_id = ? AND p.resolved_at IS NULL ORDER BY p.created_at, p.id",
        (ctx.user_id,),
    ).fetchall()
    open_per_job: dict[str, int] = {}
    for r in rows:
        if r["job_id"]:
            open_per_job[r["job_id"]] = open_per_job.get(r["job_id"], 0) + 1
    groups: dict[str, dict[str, Any]] = {}
    for r in rows:
        f = json.loads(r["field_json"])
        key = f"{norm_text(f.get('label') or '')}|{f.get('type')}"
        g = groups.setdefault(
            key,
            {
                "id": r["id"],
                "question": f.get("label") or "",
                "type": f.get("type") or "text",
                "options": f.get("options") or [],
                "best_guess": json.loads(r["best_guess_json"] or "null"),
                "guess_note": r["guess_note"],
                "created_at": r["created_at"],
                "jobs": [],
            },
        )
        if any(j["job_id"] == r["job_id"] for j in g["jobs"]):
            continue
        g["jobs"].append(
            {
                "job_id": r["job_id"],
                "title": r["title"],
                "company": r["company"],
                "url": r["url"],
                "score": None if r["match_score"] is None else round(r["match_score"]),
                "location": r["location"],
                "workplace_type": r["workplace_type"],
                "posted_at": r["posted_at"],
                "other_questions": max(0, open_per_job.get(r["job_id"], 0) - 1),
            }
        )
    out = list(groups.values())
    for g in out:  # best job first inside a question, and the question's best score for sorting
        g["jobs"].sort(key=lambda j: -(j["score"] if j["score"] is not None else -1))
        scores = [j["score"] for j in g["jobs"] if j["score"] is not None]
        g["best_score"] = max(scores) if scores else None
    out.sort(key=lambda g: (g["best_score"] is None, -(g["best_score"] or 0), g["created_at"]))
    return out


def waiting_jobs(ctx: UserContext, conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Jobs stopped on questions only you can answer, with the Matcher's score and reasons and their open
    questions, best score first. Jobs with every question answered are listed by `ready_to_retry` instead."""
    from jobagent.search.repo import JobsRepo

    open_q: dict[str, list[dict[str, str]]] = {}
    for r in conn.execute(
        "SELECT id, job_id, field_json FROM pending_questions WHERE user_id = ? AND resolved_at IS NULL "
        "ORDER BY created_at, id",
        (ctx.user_id,),
    ):
        f = json.loads(r["field_json"])
        open_q.setdefault(r["job_id"], []).append({"id": r["id"], "question": f.get("label") or f.get("type") or ""})
    out = []
    for job in JobsRepo(ctx, conn).list("WAITING_FOR_USER"):
        if job["job_id"] not in open_q:
            continue
        e = match_entry(job)
        e.pop("description", None)
        e["questions"] = open_q[job["job_id"]]
        out.append(e)
    out.sort(key=lambda j: (j["score"] is None, -(j["score"] or 0), j["title"] or ""))
    return out


def _waiting_job(ctx: UserContext, conn: sqlite3.Connection, job_id: str) -> ApplyRepo:
    repo = ApplyRepo(ctx, conn)
    if repo.status(job_id) != "WAITING_FOR_USER":
        raise KeyError("That job isn't waiting on questions any more.")
    return repo


def give_up_job(ctx: UserContext, conn: sqlite3.Connection, job_id: str) -> None:
    """Don't apply to this one job: ABANDONED, and its open questions close (other jobs keep theirs)."""
    repo = _waiting_job(ctx, conn, job_id)
    repo.set_status(job_id, "ABANDONED")
    repo.resolve_job(job_id)


def undecide_job(ctx: UserContext, conn: sqlite3.Connection, job_id: str) -> None:
    """Not sure about this one job: back to Matches (Needs your call); its open questions close."""
    repo = _waiting_job(ctx, conn, job_id)
    repo.set_status(job_id, "NEEDS_REVIEW")
    repo.resolve_job(job_id)


def _same_question(ctx: UserContext, conn: sqlite3.Connection, pending_id: str) -> tuple[dict, list[sqlite3.Row]]:
    row = conn.execute(
        "SELECT * FROM pending_questions WHERE user_id = ? AND id = ? AND resolved_at IS NULL",
        (ctx.user_id, pending_id),
    ).fetchone()
    if row is None:
        raise KeyError("That question is already answered or doesn't exist.")
    f = json.loads(row["field_json"])
    want = (norm_text(f.get("label") or ""), f.get("type"))
    open_rows = conn.execute(
        "SELECT * FROM pending_questions WHERE user_id = ? AND resolved_at IS NULL", (ctx.user_id,)
    ).fetchall()
    same = [
        r
        for r in open_rows
        if (norm_text(json.loads(r["field_json"]).get("label") or ""), json.loads(r["field_json"]).get("type")) == want
    ]
    return f, same


def answer_question(ctx: UserContext, conn: sqlite3.Connection, pending_id: str, value: str) -> tuple[str, int]:
    """Remember your answer (approved, reused for this exact question from now on) and close every open copy of it.

    The jobs stay where they are (waiting for you); the next apply run picks them up and uses the answer."""
    f, same = _same_question(ctx, conn, pending_id)
    ftype = f.get("type") or "text"
    if ftype in ("resume", "file"):
        raise ValueError("File questions can't be answered here.")
    fld = FormField(f.get("label") or "", ftype, tuple(f.get("options") or ()))  # type: ignore[arg-type]
    final = map_to_field(value, fld)
    if final is None:
        hint = f" Choose one of: {', '.join(fld.options)}." if fld.options else ""
        raise ValueError(f"'{value}' doesn't fit this question.{hint}")
    this = next((r for r in same if r["id"] == pending_id), None)
    first_job = (this or (same[0] if same else {"job_id": None}))["job_id"]
    company = None
    if first_job:
        r = conn.execute(
            "SELECT company FROM jobs WHERE user_id = ? AND job_id = ?", (ctx.user_id, first_job)
        ).fetchone()
        company = r["company"] if r else None
    job_only = job_specific(fld.question, company)
    if job_only:  # about this company or posting: it answers this job only, the other copies stay open
        same = [r for r in same if r["job_id"] == first_job]
    AnswersRepo(ctx, conn).add(
        fld, None, final, "user", approved=True, confidence=1.0, company=company, job_id=first_job, job_only=job_only
    )
    repo = ApplyRepo(ctx, conn)
    for r in same:
        repo.resolve(r["id"])
    return final, len(same)


def answers_list(ctx: UserContext, conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every saved answer for the Profile → Answers tab, newest first, including those kept for one job."""
    catalog = CatalogRepo(conn)
    titles = {
        r["job_id"]: r["title"]
        for r in conn.execute("SELECT job_id, title FROM jobs WHERE user_id = ?", (ctx.user_id,))
    }
    usage = {
        r["id"]: (r["use_count"] or 0, r["last_used_at"])
        for r in conn.execute("SELECT id, use_count, last_used_at FROM answers WHERE user_id = ?", (ctx.user_id,))
    }
    out = []
    for a in reversed(AnswersRepo(ctx, conn).list(include_job_only=True)):
        key = a.canonical_key or ""
        category = catalog.category_of(key) or ("sensitive" if root_of(key) in SENSITIVE_ROOTS else None)
        out.append(
            {
                "id": a.id,
                "question": a.question_raw,
                "answer": a.answer,
                "key": a.canonical_key,
                "category": category,
                "field_type": a.field_type,
                "options": list(a.options),
                "approved": a.approved,
                "job_only": a.job_only,
                "company": a.company,
                "job_id": a.job_id,
                "job_title": titles.get(a.job_id or ""),
                "created_at": a.created_at,
                "use_count": usage.get(a.id, (0, None))[0],
                "last_used_at": usage.get(a.id, (0, None))[1],
            }
        )
    return out


def answer_edit(ctx: UserContext, conn: sqlite3.Connection, ans_id: str, body: dict[str, Any]) -> str:
    """Change a saved answer (it must still fit the question's options) or keep it with its job only."""
    repo = AnswersRepo(ctx, conn)
    a = repo.get(ans_id)
    if a is None:
        raise KeyError("That answer doesn't exist any more.")
    value = None
    if "answer" in body:
        text = str(body["answer"]).strip()
        if not text:
            raise ValueError("The answer can't be empty. Delete it instead.")
        fld = FormField(a.question_raw, a.field_type or "text", a.options)  # type: ignore[arg-type]
        value = map_to_field(text, fld)
        if value is None:
            hint = f" Choose one of: {', '.join(a.options)}." if a.options else ""
            raise ValueError(f"'{text}' doesn't fit this question.{hint}")
    job_only = bool(body["job_only"]) if "job_only" in body else None
    if job_only and not a.job_id:
        raise ValueError("This answer isn't linked to a job, so it can't be kept with one.")
    repo.update(ans_id, answer=value, job_only=job_only)
    if job_only is not None and value is None:
        return (
            "Kept with its job only: it won't be reused for other jobs." if job_only else "Reusable for other jobs now."
        )
    return f'Saved "{value}".'


def give_up_jobs(ctx: UserContext, conn: sqlite3.Connection, pending_id: str) -> int:
    """Don't apply to the jobs waiting on this question: they become ABANDONED and their questions close."""
    _f, same = _same_question(ctx, conn, pending_id)
    repo = ApplyRepo(ctx, conn)
    jobs = {r["job_id"] for r in same if r["job_id"]}
    for job_id in jobs:
        if "ABANDONED" in TRANSITIONS.get(repo.status(job_id) or "", set()):
            repo.set_status(job_id, "ABANDONED")
        repo.resolve_job(job_id)
    for r in same:
        repo.resolve(r["id"])
    return len(jobs)


def ready_to_retry(ctx: UserContext, conn: sqlite3.Connection, job_ids: list[str] | None = None) -> list[str]:
    """Jobs waiting for you whose questions are all answered: nothing left for you, ready to prepare again."""
    rows = conn.execute(
        "SELECT job_id FROM jobs j WHERE user_id = ? AND status = 'WAITING_FOR_USER' AND NOT EXISTS ("
        "SELECT 1 FROM pending_questions p WHERE p.user_id = j.user_id AND p.job_id = j.job_id "
        "AND p.resolved_at IS NULL) ORDER BY updated_at",
        (ctx.user_id,),
    ).fetchall()
    ids = [r[0] for r in rows]
    return [i for i in ids if job_ids is None or i in job_ids]


def jobs_on_question(ctx: UserContext, conn: sqlite3.Connection, pending_id: str) -> list[str]:
    """The jobs waiting on this question (and the same question elsewhere), before it is answered."""
    try:
        _f, same = _same_question(ctx, conn, pending_id)
    except KeyError:
        return []
    return list(dict.fromkeys(r["job_id"] for r in same if r["job_id"]))


def undecide_jobs(ctx: UserContext, conn: sqlite3.Connection, pending_id: str) -> int:
    """Not sure about the jobs waiting on this question after all: back to Matches (NEEDS_REVIEW, "needs your
    call"), and every question they were waiting on closes. Nothing is remembered as an answer."""
    _f, same = _same_question(ctx, conn, pending_id)
    repo = ApplyRepo(ctx, conn)
    jobs = {r["job_id"] for r in same if r["job_id"]}
    for job_id in jobs:
        if "NEEDS_REVIEW" in TRANSITIONS.get(repo.status(job_id) or "", set()):
            repo.set_status(job_id, "NEEDS_REVIEW")
        repo.resolve_job(job_id)
    for r in same:
        repo.resolve(r["id"])
    return len(jobs)


# ------------------------------------------------------------------ pause/resume


def pause(ctx: UserContext) -> None:
    """The stop file: a running browser session stops before its next action, and nothing new starts."""
    ctx.paths.stop_file.parent.mkdir(parents=True, exist_ok=True)
    ctx.paths.stop_file.write_text(
        f"Paused from the web UI at {datetime.now(UTC).isoformat(timespec='seconds')}\n", encoding="utf-8"
    )


def resume(ctx: UserContext) -> None:
    ctx.paths.stop_file.unlink(missing_ok=True)


# --------------------------------------------------------------- background runs

COMMANDS: dict[str, list[str]] = {
    "submit": ["submit-approved", "--unattended"],
    "daily": ["daily"],
    "prepare": ["apply", "--mode", "prepare", "--unattended"],  # + --job ID ...: the jobs you sent to apply
    "suggest": ["questions", "suggest"],
    "learn": ["learn", "--force"],
    "import_resume": ["profile", "import-resume", "--yes"],  # + FILE: rebuild your profile from this resume
    "render": ["resume", "render"],
    "apply_extras": ["profile", "apply-extras", "--yes"],
    "linkedin_sync": ["profile", "sync", "--yes"],  # read your LinkedIn profile (read-only)
    "linkedin_fill": ["profile", "fill-linkedin"],  # + ITEM: fill one LinkedIn edit form, never saves
    # started by the agent loop (docs/workflow/16-agent-loop.md), with its own arguments
    "search": ["search"],
    "match": ["match"],
    "learn_due": ["learn"],
    "gate": ["bench", "gate"],
    "tidy": ["questions", "key-answers", "--max-calls", "40"],
}
AGENT_KINDS = {
    "send": "submit",
    "match": "match",
    "prepare": "prepare",
    "retry": "prepare",
    "search": "search",
    "learn": "learn_due",
    "check": "gate",
    "tidy": "tidy",
}
PROFILE_RUNS = ("import_resume", "render", "apply_extras")  # no browser: they run even while the agent is paused
LABELS = {
    "submit": "Send approved",
    "daily": "Daily run",
    "prepare": "Prepare for review",
    "suggest": "Suggest answers",
    "learn": "Learn from your labels",
    "import_resume": "Import resume into your profile",
    "render": "Render your resume",
    "apply_extras": "Apply your profile corrections",
    "linkedin_sync": "Read your LinkedIn profile",
    "linkedin_fill": "Fill a LinkedIn edit form",
    "search": "Search for jobs",
    "match": "Match new jobs",
    "learn_due": "Learn from your labels",
    "gate": "Safety check",
    "tidy": "Type your new answers",
}


@dataclass
class Job:
    kind: str
    started_at: str
    log: Path
    proc: Any
    returncode: int | None = None


Spawn = Callable[[list[str], Path, dict[str, str]], Any]


def _spawn(args: list[str], log: Path, env: dict[str, str]) -> subprocess.Popen:
    out = log.open("w", encoding="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(
        args, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env, creationflags=flags
    )


@dataclass
class Runner:
    """At most one background command at a time, started from the UI; its output goes to a log file."""

    ctx: UserContext
    spawn: Spawn = _spawn
    current: Job | None = None
    last: Job | None = None
    queue: list[str] = field(default_factory=list)  # jobs you sent to apply, waiting to be prepared
    send_waiting: bool = False  # you approved something while another run was going: send it after
    auto_tried: dict[str, str] = field(default_factory=dict)  # job -> day it was auto-prepared (never twice a day)
    agent: Any = None  # the agent loop (docs/workflow/16-agent-loop.md), when it runs
    _agent_done: tuple[Any, Callable[[int, str], None]] | None = None  # (its process, callback when it ends)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _poll(self) -> None:  # the lock is held
        if self.current is not None:
            code = self.current.proc.poll()
            if code is not None:
                self.current.returncode = code
                self.last, self.current = self.current, None
        if self.current is None and not self.ctx.paths.stop_file.exists():
            if self.send_waiting:  # approved applications go first: you already said yes
                self.send_waiting = False
                self._launch("submit")
            elif self.queue:
                self._launch_queue()

    def start(self, kind: str, extra: list[str] | tuple[str, ...] = ()) -> Job:
        if kind not in COMMANDS or kind == "prepare":
            raise ValueError(f"unknown run {kind!r}")
        if extra and kind not in ("import_resume", "linkedin_fill"):
            raise ValueError(f"{kind} takes no arguments")
        with self._lock:
            self._poll()
            if self.current is not None:
                raise ValueError(f"{LABELS[self.current.kind]} is still running (started {self.current.started_at}).")
            if self.ctx.paths.stop_file.exists() and kind not in PROFILE_RUNS:
                raise ValueError("Paused: resume first.")
            return self._launch(kind, extra)

    def prepare(self, *job_ids: str) -> str:
        """Queue jobs you sent to apply; they are prepared (filled to LinkedIn's review page, never submitted) as
        soon as nothing else runs. Returns 'started', 'queued' or 'paused'."""
        with self._lock:
            for job_id in job_ids:
                if job_id not in self.queue:
                    self.queue.append(job_id)
            self._poll()
            if self.ctx.paths.stop_file.exists():
                return "paused"
            return "queued" if any(j in self.queue for j in job_ids) else "started"

    def prepare_best(self, ids: list[str], n: int) -> str:
        """The Prepare top N button: prepare the best n of ids, the rest standing by for closed ones. Busy: the
        best n wait in the queue (no spares). Returns 'started', 'queued' or 'paused'."""
        with self._lock:
            self._poll()
            if self.current is None and not self.ctx.paths.stop_file.exists():
                self._launch("prepare", ["--limit", str(n), *(a for i in ids for a in ("--job", i))])
                return "started"
        return self.prepare(*ids[:n])  # outside the lock: prepare takes it

    def send(self) -> str:
        """You approved: send the approved applications as soon as nothing else runs (each is checked against
        what you approved; anything changed comes back to Review). Returns 'started', 'queued' or 'paused'."""
        with self._lock:
            self._poll()
            self.send_waiting = True  # a send already running may have picked its jobs: one more pass after it
            self._poll()
            if self.ctx.paths.stop_file.exists():
                return "paused"
            return "queued" if self.send_waiting else "started"

    def auto_prepare(self, now: datetime | None = None) -> str:
        """Refill Review by itself (docs/workflow/12-review-queue.md): when nothing else runs, inside
        daily.auto_prepare_hours, Job Agent Chrome is reachable, no daily run is going and today's model budget
        isn't spent, prepare the best waiting jobs Review has room for. Never sends anything. Returns what it did,
        or why not."""
        from jobagent.apply.review_queue import in_hours, slots, to_prepare
        from jobagent.core.clock import local_today

        d = self.ctx.app.daily
        if not d.auto_prepare_minutes:
            return "off"
        with self._lock:
            self._poll()
            if self.current is not None or self.queue or self.send_waiting:
                return "busy"
            if self.ctx.paths.stop_file.exists():
                return "paused"
            if not in_hours(d.auto_prepare_hours, now or datetime.now()):
                return "outside hours"
            lock = self.ctx.paths.root / "daily.lock"
            if lock.exists() and time.time() - lock.stat().st_mtime < 6 * 3600:
                return "daily run going"
            if not self._chrome_up():
                return "Chrome not reachable"
            if self._spent_today() >= d.max_cost_usd:
                return "budget spent"
            from jobagent.memory.db import connect

            conn = connect(self.ctx.db_path)
            try:
                today = local_today()
                tried = {j for j, d in self.auto_tried.items() if d == today}
                ids, n = to_prepare(self.ctx, conn, skip=tried, spares=True), slots(self.ctx, conn)
            finally:
                conn.close()
            if not ids:
                return "nothing to prepare"
            n = min(n, len(ids))
            self.auto_tried.update(dict.fromkeys(ids[:n], today))  # spares not reached stay untried
            self._launch("prepare", ["--limit", str(n), *(a for i in ids for a in ("--job", i))])
            return f"preparing {n}"

    def launch_for_agent(self, action: str, args: list[str], on_done: Callable[[int, str], None]) -> bool:
        """The agent loop's next action, if nothing else runs, nothing you asked for waits and you haven't paused.
        on_done(returncode, log tail) is called when it ends. Returns False when it couldn't start."""
        with self._lock:
            self._poll()
            if self.current is not None or self.queue or self.send_waiting or self.ctx.paths.stop_file.exists():
                return False
            job = self._launch(AGENT_KINDS[action], args)
            self._agent_done = (job.proc, on_done)
            return True

    def _wake_agent(self) -> None:
        if self.agent is not None:
            self.agent.wake.set()

    def _chrome_up(self) -> bool:
        url = self.ctx.app.browser.cdp_url
        if not url:
            return True  # the agent starts its own browser profile
        from jobagent.browser.session import cdp_by_ip  # Chrome answers only for an IP or localhost

        try:
            with urllib.request.urlopen(cdp_by_ip(url).rstrip("/") + "/json/version", timeout=3):
                return True
        except OSError:
            return False

    def _spent_today(self) -> float:
        from jobagent.apply import report
        from jobagent.core.clock import local_today
        from jobagent.llm.roles import call_log_path

        return report.llm_cost(call_log_path(self.ctx), local_today())

    def _launch_queue(self) -> None:  # the lock is held
        ids, self.queue = self._still_matched(self.queue), []
        if ids:
            self._launch("prepare", ["--limit", str(len(ids)), *(a for i in ids for a in ("--job", i))])

    def _still_matched(self, ids: list[str]) -> list[str]:
        """Only jobs still waiting to be prepared (a daily run may have prepared them meanwhile): sent to apply,
        waiting on answers you have since given, or failed."""
        from jobagent.memory.db import connect

        conn = connect(self.ctx.db_path)
        try:
            marks = ",".join("?" * len(ids))
            rows = conn.execute(
                "SELECT job_id FROM jobs WHERE user_id = ? "
                "AND status IN ('MATCHED', 'NEEDS_REVIEW', 'WAITING_FOR_USER', 'FAILED') "
                f"AND job_id IN ({marks})",
                (self.ctx.user_id, *ids),
            ).fetchall()
        finally:
            conn.close()
        ok = {r[0] for r in rows}
        return [i for i in ids if i in ok]

    def _launch(self, kind: str, extra: list[str] | tuple[str, ...] = ()) -> Job:  # the lock is held
        now = datetime.now(UTC)
        log_dir = self.ctx.paths.root / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log = log_dir / f"ui-{kind}-{now.strftime('%Y%m%d-%H%M%S')}.log"
        args = [sys.executable, "-c", "from jobagent.cli import app; app()", "--user", self.ctx.user_id]
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "COLUMNS": "160"}
        proc = self.spawn([*args, *COMMANDS[kind], *extra], log, env)
        self.current = Job(kind, now.isoformat(timespec="seconds"), log, proc)
        if hasattr(proc, "wait"):  # when it ends, start what was queued meanwhile (no page needs to be open)
            threading.Thread(target=self._when_done, args=(proc,), daemon=True).start()
        return self.current

    def _when_done(self, proc: Any) -> None:
        proc.wait()
        with self._lock:
            job = next((j for j in (self.current, self.last) if j is not None and j.proc is proc), None)
            done = None
            if self._agent_done is not None and self._agent_done[0] is proc:
                done, self._agent_done = self._agent_done[1], None
            self._poll()
        if done is not None:  # the agent loop's own command: it records the result and takes the next turn
            tail = ""
            with contextlib.suppress(OSError):
                if job is not None:
                    tail = "\n".join(job.log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:])
            done(proc.returncode if proc.returncode is not None else -1, tail)
            return
        if self.agent is not None and self.ctx.app.agent.enabled:
            self._wake_agent()  # e.g. after a send: the loop decides what comes next
        else:
            self.auto_prepare()  # e.g. after a send: Review has room again

    def keep_review_stocked(self) -> None:
        """Background loop: a first check two minutes after start, then every daily.auto_prepare_minutes."""
        time.sleep(120)
        while True:
            with contextlib.suppress(Exception):  # never let the loop die; the next check tries again
                self.auto_prepare()
            time.sleep(max(60, self.ctx.app.daily.auto_prepare_minutes * 60))

    def status(self) -> dict[str, Any] | None:
        with self._lock:
            self._poll()
            job = self.current or self.last
        if job is None:
            return None
        try:
            tail = job.log.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
        except OSError:
            tail = []
        return {
            "queued": len(self.queue) + (1 if self.send_waiting else 0),
            "kind": job.kind,
            "label": LABELS[job.kind],
            "running": job is self.current,
            "started_at": job.started_at,
            "returncode": job.returncode,
            "log": str(job.log),
            "tail": "\n".join(tail),
        }


_TITLE_CUT = re.compile(r"\s*[(\[|/,:–—]|\s+-\s+", re.UNICODE)


def title_suggestions(ctx: UserContext, conn: sqlite3.Connection, limit: int = 8) -> list[dict[str, Any]]:
    """Job titles your good jobs use that no job target searches for yet: from jobs you applied to or approved,
    and jobs the Matcher scored 70 or more. Free (no model). Each: title, how many jobs, and an example."""
    from collections import Counter

    from jobagent.config import load_preferences

    try:
        wanted = [t.lower() for _, c in load_preferences(ctx.paths.preferences).search_targets() for t in c.titles]
    except Exception:  # noqa: BLE001  a broken preferences file: nothing to compare with
        return []
    rows = conn.execute(
        "SELECT title, company FROM jobs WHERE user_id = ? AND title IS NOT NULL AND (match_score >= 70 "
        "OR status IN ('SUBMITTED', 'APPROVED', 'AWAITING_APPROVAL'))",
        (ctx.user_id,),
    ).fetchall()
    counts: Counter[str] = Counter()
    example: dict[str, str] = {}
    for title, company in rows:
        short = re.sub(r"^remote\s+", "", _TITLE_CUT.split(title.strip(), maxsplit=1)[0].strip(), flags=re.I)
        if not 2 <= len(short.split()) <= 5:
            continue
        key = short.lower()
        if any(w == key or w in key for w in wanted):  # already searched (or a longer form of a searched title)
            continue
        counts[key] += 1
        example.setdefault(key, f"{title} - {company}" if company else title)
    out = []
    for key, n in counts.most_common():
        if n < 2 or len(out) >= limit:
            break
        out.append(
            {
                "title": " ".join(w if w.isupper() else w.capitalize() for w in key.split()),
                "jobs": n,
                "example": example[key],
            }
        )
    return out
