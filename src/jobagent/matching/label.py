"""Your apply / review / skip decisions on jobs become Matcher examples (tech-design 11 §6).

A label stores the Matcher's inputs as they were when you decided (profile, preferences, job) with your decision
as the gold answer. Relabelling a job replaces its example. A decision that differs from the Matcher's is a
`user_correction`; otherwise a `user_label`.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from typing import Any

from jobagent.config import Preferences
from jobagent.core.user_context import UserContext
from jobagent.matching.match import STATUS_FOR, match_inputs
from jobagent.memory.repos import ExamplesRepo
from jobagent.profile.schema import Profile
from jobagent.search.repo import FILTERED_OUT, JobsRepo


def matcher_guess(job: dict[str, Any]) -> dict[str, Any] | None:
    match = json.loads(job["match_json"]) if job.get("match_json") else {}
    return match.get("result")


def user_label(job: dict[str, Any]) -> dict[str, Any] | None:
    match = json.loads(job["match_json"]) if job.get("match_json") else {}
    return match.get("user_label")


def jobs_to_label(
    repo: JobsRepo, *, status: str | None = None, include_labelled: bool = False, include_filtered: bool = False
) -> list[dict[str, Any]]:
    """Jobs with a description, oldest first; by default unlabelled and not filtered out by a rule."""
    out = []
    for job in reversed(repo.list(status)):
        if not job.get("description"):
            continue
        if not include_filtered and job["status"] == FILTERED_OUT and status != FILTERED_OUT:
            continue
        if not include_labelled and user_label(job):
            continue
        out.append(job)
    return out


def record_label(
    ctx: UserContext,
    conn: sqlite3.Connection,
    job: dict[str, Any],
    decision: str,
    *,
    profile: Profile,
    prefs: Preferences,
    note: str = "",
    today: date | None = None,
    set_status: bool = True,
) -> str:
    """Save your decision on one job as a Matcher example and (set_status) as the job's status. Returns the
    example id. Review decisions keep the status: approving or declining already moved the job on."""
    if decision not in STATUS_FOR:
        raise ValueError(f"decision must be apply, review or skip, not {decision!r}")
    examples, jobs = ExamplesRepo(ctx, conn), JobsRepo(ctx, conn)
    previous = user_label(job)
    if previous and previous.get("example_id"):
        examples.delete(previous["example_id"])
    guess = matcher_guess(job)
    source = "user_correction" if guess and guess.get("decision") != decision else "user_label"
    gold: dict[str, Any] = {"decision": decision}
    if note:
        gold["summary"] = note
    ex_id = examples.add("matcher", match_inputs(profile, prefs, job, today), gold, source)  # type: ignore[arg-type]
    jobs.set_label(
        job["job_id"],
        STATUS_FOR[decision] if set_status else None,
        {
            "decision": decision,
            "note": note,
            "example_id": ex_id,
            "matcher_decision": guess.get("decision") if guess else None,
            "at": (today or date.today()).isoformat(),
        },
    )
    return ex_id
