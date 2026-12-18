"""The submit gate (tech-design 13 §4-5): the only way an application gets sent.

- `check_gate` lists the hard conditions that block submitting outright (wrong mode, daily cap reached,
  errors or unanswered fields left on the form) and, separately, what auto mode may not decide alone
  (model-written text, answers below `qa.auto_confidence`): those go to you for review instead.
- `SubmitToken` is issued by the modal for the exact review page it shows (user, job, step hash) and used
  once: `EasyApplyModal.submit(token)` refuses a missing, reused or stale token, so nothing else can click
  Submit.
- `review_summary` is what you read before saying "submit": the job, the resume, every answer with its
  source, model-written text in full.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jobagent.browser.guards import DailyCap

SUBMIT_MODES = ("review", "auto", "approved")  # approved: the submit pass for a packet you approved
GENERATED = "llm_inferred"


@dataclass
class SubmitToken:
    user_id: str
    job_id: str
    step_hash: str
    nonce: str = field(default_factory=lambda: secrets.token_hex(8))
    used: bool = False


def step_hash(job_id: str, step: dict[str, Any], page_text: str) -> str:
    raw = "\x1f".join([job_id, str(step.get("title")), str(step.get("page")), str(step.get("pages")), page_text])
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


@dataclass
class GateCheck:
    blocked: list[str]  # any of these: never submit, the job is held
    needs_review: list[str]  # auto mode may not decide these alone: you review them

    @property
    def ok(self) -> bool:
        return not self.blocked


def check_gate(
    state: dict[str, Any],
    *,
    status: str | None,
    errors: list[str],
    cap: DailyCap | None,
    auto_confidence: float,
    allow_generated_text_auto: bool,
    tailored: Path | None,
    tailoring_rating: str | None,
) -> GateCheck:
    blocked: list[str] = []
    review: list[str] = []
    if state.get("mode") not in SUBMIT_MODES:
        blocked.append(f"mode {state.get('mode')!r} never submits")
    if status != "READY_TO_SUBMIT":
        blocked.append(f"job status is {status}, not READY_TO_SUBMIT")
    if cap is not None and cap.remaining() == 0:
        blocked.append(f"daily application cap reached ({cap.cap})")
    if errors:
        blocked.append("the form still shows errors: " + "; ".join(errors))
    if state.get("pending"):
        blocked.append("questions are still waiting for your answer")
    if not state.get("step", {}).get("is_review"):
        blocked.append("not on the review page")
    for a in state.get("answers", []):
        q = a.get("question") or a.get("type")
        if a.get("value") in (None, ""):
            blocked.append(f"{q}: no value")
        elif a.get("source") == GENERATED and not allow_generated_text_auto:
            review.append(f"{q}: written by the model")
        elif (
            a.get("source") not in ("linkedin", "resume", "user", "fixed")
            and (a.get("confidence") or 0) < auto_confidence
        ):
            review.append(f"{q}: confidence {a.get('confidence') or 0:.2f} < {auto_confidence}")
    if tailored and tailoring_rating not in ("better", "same"):
        review.append("tailored resume not rated yet (jobagent tailored rate)")
    return GateCheck(blocked, review)


def review_summary(state: dict[str, Any], *, resume: Path | None, check: GateCheck, used_today: int, cap: int) -> str:
    j = state.get("job", {})
    lines = [
        f"READY TO SUBMIT: {j.get('title')} - {j.get('company')}",
        f"  {j.get('url')}",
        f"  Resume: {resume or 'the one LinkedIn has on file'}",
        f"  Submitted today: {used_today}/{cap}",
        "  Answers:",
    ]
    for a in state.get("answers", []):
        conf = a.get("confidence")
        tag = a.get("source") or "?"
        if conf is not None and a.get("source") not in ("linkedin", "resume", "user"):
            tag += f" {conf:.2f}"
        value = str(a.get("value"))
        if a.get("source") == GENERATED:  # model-written text: shown in full
            lines.append(f"    - {a.get('question')} [{tag}]:")
            lines.extend(f"        {ln}" for ln in value.splitlines() or [""])
        else:
            lines.append(f"    - {a.get('question')}: {value[:120]} [{tag}]")
    if check.needs_review:
        lines.append("  Check these:")
        lines.extend(f"    ! {r}" for r in check.needs_review)
    lines.append('Type "submit" to send this application now; anything else holds it (nothing is sent).')
    return "\n".join(lines)
