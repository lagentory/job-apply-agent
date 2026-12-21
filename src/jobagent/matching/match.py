"""`jobagent match`: pre-filter in code, then the Matcher, then code checks on its answer (tech-design 11 §4-5).

Status after matching: MATCHED (apply), NEEDS_REVIEW (review, or no valid answer), SKIPPED (skip),
FILTERED_OUT (a pre-filter rule). The model's raw answer and every code adjustment are kept in match_json.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

import dspy

from jobagent.config import MatchingSettings, Preferences
from jobagent.core.untrusted import suspicious
from jobagent.core.user_context import UserContext
from jobagent.matching.prefilter import prefilter_reason
from jobagent.observability import telemetry
from jobagent.profile.schema import Profile
from jobagent.programs.base import NeedsReviewError, run_module
from jobagent.programs.matcher import MatchResult
from jobagent.qa.pipeline import _resolve_profile_path
from jobagent.search.repo import DISCOVERED, FILTERED_OUT, JobsRepo

MATCHED, NEEDS_REVIEW, SKIPPED = "MATCHED", "NEEDS_REVIEW", "SKIPPED"
STATUS_FOR = {"apply": MATCHED, "review": NEEDS_REVIEW, "skip": SKIPPED}
DECISION_FOR = {v: k for k, v in STATUS_FOR.items()}
# Statuses a re-match may overwrite (never a job the user labelled, nor one past matching).
# This many invalid answers in a row means the provider is failing (no credits, outage), not the jobs: stop, and
# put the jobs of that streak back to DISCOVERED so the next run matches them.
MAX_FAILURES_IN_A_ROW = 3
REMATCHABLE = (DISCOVERED, FILTERED_OUT, MATCHED, NEEDS_REVIEW, SKIPPED)

_POINTER = re.compile(r"^\s*(?:profile\s*[:.]\s*)?([A-Za-z_][\w]*(?:\[\d+\])?(?:\.[A-Za-z_]\w*(?:\[\d+\])?)*)")


# ------------------------------------------------------------------ inputs


def profile_text(profile: Profile) -> str:
    return json.dumps(profile.content(), ensure_ascii=False)


def preferences_text(prefs: Preferences, today: date | None = None, target: str | None = None) -> str:
    """Your preferences as the Matcher reads them; the titles are those of the job target that found the job."""
    fixed = prefs.fixed_answers
    t = prefs.target(target)
    targets = [t] if t else [x for x in prefs.targets if x.enabled] or list(prefs.targets)
    places = list(
        dict.fromkeys(
            f"{loc.label()} ({', '.join(loc.workplace_types) if loc.workplace_types else 'any workplace'})"
            for x in targets
            for loc in x.locations
        )
    )
    lines = [
        f"Today: {(today or date.today()).isoformat()}",
        f"Wanted titles: {', '.join(prefs.titles_for(target)) or 'any'}",
        f"Places: {'; '.join(places) or 'any'}",
    ]
    levels = list(dict.fromkeys(lv for x in targets for lv in x.linkedin.experience))
    if levels and all(x.linkedin.experience for x in targets):
        lines.append(f"Seniority: {', '.join(levels)}")
    salaries = [x.skip.min_salary for x in targets]
    if salaries and all(salaries):
        lines.append(f"Minimum salary: {min(salaries)}")
    for key in ("work_authorization", "requires_sponsorship", "willing_to_relocate"):
        if fixed.get(key) is not None:
            lines.append(f"{key.replace('_', ' ').capitalize()}: {fixed[key]}")
    return "\n".join(lines)


def job_text(job: dict[str, Any]) -> str:
    head = [
        f"Title: {job.get('title')}",
        f"Company: {job.get('company')}",
        f"Location: {job.get('location') or '?'}"
        + (f" ({job['workplace_type']})" if job.get("workplace_type") else ""),
    ]
    for label, key in (
        ("Employment type", "employment_type"),
        ("Seniority", "seniority"),
        ("Salary", "salary_text"),
        ("Applicants", "applicants"),
    ):
        if job.get(key):
            head.append(f"{label}: {job[key]}")
    return "\n".join(head) + "\n\nDescription:\n" + (job.get("description") or "(none)")


def match_inputs(profile: Profile, prefs: Preferences, job: dict[str, Any], today: date | None = None) -> dict:
    """The Matcher's inputs, profile first (the shared prefix across jobs, for prompt caching)."""
    from jobagent.search.repo import job_target

    return {
        "profile": profile_text(profile),
        "preferences": preferences_text(prefs, today, job_target(job)),
        "job": job_text(job),
    }


# ------------------------------------------------------------------ code checks


@dataclass
class Checked:
    result: MatchResult
    model_decision: str
    adjustments: list[str] = field(default_factory=list)
    invalid_evidence: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        return STATUS_FOR[self.result.decision]


def check_result(
    result: MatchResult, profile: dict[str, Any], settings: MatchingSettings, description: str | None = None
) -> Checked:
    """Drop evidence that doesn't exist in the profile; 'apply' needs score >= threshold, no must-have gap,
    at least one strength with valid evidence and a posting without text aimed at AI tools, else 'review'; a
    'skip' inside the review band becomes 'review'."""
    out = Checked(result.model_copy(deep=True), result.decision)
    r = out.result
    for strength in r.strengths:
        good = []
        for item in strength.evidence:
            m = _POINTER.match(item)
            if m and _resolve_profile_path(profile, m.group(1)):
                good.append(m.group(1))
            else:
                out.invalid_evidence.append(item)
        strength.evidence = list(dict.fromkeys(good))
    if r.decision == "apply":
        must = [g.requirement for g in r.gaps if g.must_have]
        if r.score < settings.apply_threshold:
            out.adjustments.append(f"apply -> review: score {r.score} below {settings.apply_threshold}")
        elif must:
            out.adjustments.append(f"apply -> review: must-have gap ({'; '.join(must)[:200]})")
        elif not any(s.evidence for s in r.strengths):
            out.adjustments.append("apply -> review: no strength backed by a profile fact")
        elif found := suspicious(description):
            out.adjustments.append(f"apply -> review: the posting has text aimed at AI tools ({found[0]})")
        if out.adjustments:
            r.decision = "review"
    lo, hi = settings.review_band
    if r.decision == "skip" and lo <= r.score <= hi:
        out.adjustments.append(f"skip -> review: score {r.score} in review band {lo}-{hi}")
        r.decision = "review"
    return out


# ------------------------------------------------------------------ run


@dataclass
class MatchStats:
    jobs: int = 0
    filtered: dict[str, int] = field(default_factory=dict)
    decisions: dict[str, int] = field(default_factory=dict)
    adjusted: int = 0
    invalid: int = 0
    cost_usd: float = 0.0
    stopped: str | None = None  # why the run stopped early (e.g. the provider failing every call)

    def as_dict(self) -> dict:
        return asdict(self)


def decision_reason(r: MatchResult, limit: int = 240) -> str:
    """One line on why a job was skipped or left for review: the summary, then the must-have gaps."""
    must = [g.requirement for g in r.gaps if g.must_have]
    parts = [r.summary.strip()] if r.summary.strip() else []
    if must:
        parts.append("missing: " + "; ".join(must))
    text = " | ".join(parts)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def match_jobs(
    ctx: UserContext,
    conn: sqlite3.Connection,
    *,
    lm: dspy.LM,
    profile: Profile,
    prefs: Preferences,
    settings: MatchingSettings,
    jobs: list[dict[str, Any]],
    on_event: Callable[[str], None] = lambda msg: None,
    today: date | None = None,
) -> MatchStats:
    repo = JobsRepo(ctx, conn)
    stats = MatchStats()
    content = profile.content()
    streak: list[str] = []
    for job in jobs:
        with telemetry.span("job", job_id=job["job_id"], title=job.get("title"), company=job.get("company")):
            stats.jobs += 1
            label = f"{job['job_id']} {job.get('title')} - {job.get('company')}"
            reason = prefilter_reason(job, prefs)
            if reason:
                stats.filtered[reason] = stats.filtered.get(reason, 0) + 1
                repo.set_match(job["job_id"], FILTERED_OUT, None, {"filtered_reason": reason})
                on_event(f"filtered {label}: {reason}")
                telemetry.count("match", decision="filtered")
                continue
            inputs = match_inputs(profile, prefs, job, today)
            try:
                res = run_module(ctx, conn, "matcher", lm=lm, **inputs)
            except NeedsReviewError as exc:
                stats.invalid += 1
                stats.decisions["review"] = stats.decisions.get("review", 0) + 1
                repo.set_match(job["job_id"], NEEDS_REVIEW, None, {"error": str(exc)[:500]})
                on_event(f"review   {label}: no valid matcher answer")
                telemetry.count("match", decision="invalid")
                streak.append(job["job_id"])
                if len(streak) >= MAX_FAILURES_IN_A_ROW:
                    for job_id in streak:
                        repo.set_match(job_id, DISCOVERED, None, {})
                    stats.invalid -= len(streak)
                    stats.decisions["review"] -= len(streak)
                    stats.jobs -= len(streak)
                    if not stats.decisions["review"]:
                        del stats.decisions["review"]
                    stats.stopped = f"{len(streak)} failures in a row, last: {str(exc)[:300]}"
                    on_event(f"stopped: {stats.stopped}")
                    break
                continue
            streak.clear()
            checked = check_result(res.value, content, settings, job.get("description"))
            decision = checked.result.decision
            stats.decisions[decision] = stats.decisions.get(decision, 0) + 1
            stats.adjusted += bool(checked.adjustments)
            telemetry.set_attributes(decision=decision, score=checked.result.score, adjusted=bool(checked.adjustments))
            telemetry.count("match", decision=decision)
            repo.set_match(
                job["job_id"],
                checked.status,
                checked.result.score,
                {
                    "result": checked.result.model_dump(),
                    "model_decision": checked.model_decision,
                    "adjustments": checked.adjustments,
                    "invalid_evidence": checked.invalid_evidence,
                    "model": res.model,
                    "program_version": res.program_version,
                },
            )
            on_event(
                f"{decision:<8} {checked.result.score:>3} {label}"
                + (f"  [{checked.adjustments[0]}]" if checked.adjustments else "")
            )
            why = decision_reason(checked.result) if decision != "apply" else ""
            if why:
                on_event(f"{'':<12}why: {why}")
    stats.cost_usd = getattr(getattr(lm, "usage", None), "cost_usd", 0.0)
    return stats
