"""What to put in each Easy Apply field (tech-design 13 §3).

keep     LinkedIn already has a value and no error (contact details, your earlier answers on LinkedIn)
fill     an answer from your fixed answers, answer memory, profile, or the model (doc 08), or the resume to pick
upload   no resume to pick: upload the base resume
ask      only you can answer (needs_user), or a required field nothing else could answer
skip     optional and nothing safe to put there
A consent checkbox is never filled unless you approved that exact text before.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from jobagent.browser.forms import ExtractedField, to_form_field
from jobagent.qa.pipeline import QAContext, answer_question
from jobagent.qa.types import JobContext, map_to_field

Action = Literal["keep", "fill", "upload", "ask", "skip"]


@dataclass
class Decision:
    field: dict[str, Any]  # ExtractedField.as_dict()
    action: Action
    value: str | None = None
    source: str | None = None  # linkedin | fixed | history | profile | computed | llm_inferred | user | resume
    confidence: float = 0.0
    evidence: list[str] = field(default_factory=list)
    reason: str = ""
    best_guess: str | None = None
    answer: dict[str, Any] | None = None  # the AnswerResult, for recording your reply

    @property
    def extracted(self) -> ExtractedField:
        return ExtractedField(**self.field)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _result_dict(res) -> dict[str, Any]:
    # The trace keeps the answer model's inputs and draft, so your reply also becomes a training example.
    return asdict(res)


def decide_field(
    f: ExtractedField,
    qa: QAContext,
    job: JobContext,
    *,
    resume: Path | None,
    force: bool = False,
    cover_letter: Path | None = None,
) -> Decision:
    """`force` = LinkedIn rejected the current value (validation error): answer again instead of keeping it."""
    d = Decision(f.as_dict(), "skip")
    if f.type == "resume":
        if f.current_value and not force:
            d.action, d.value, d.source, d.reason = "keep", f.current_value, "linkedin", "Resume already selected."
        elif resume and resume.name in f.options:
            d.action, d.value, d.source, d.reason = "fill", resume.name, "resume", "Your resume (already uploaded)."
        elif resume:
            d.action, d.value, d.source, d.reason = "upload", str(resume), "resume", "Upload your resume."
        else:
            d.action, d.reason = "ask", "No resume to select or upload (run `jobagent resume render`)."
        return d
    if f.type == "file":
        if resume and any(w in f.label.lower() for w in ("resume", "cv")):
            d.action, d.value, d.source, d.reason = "upload", str(resume), "resume", "Your resume."
        elif cover_letter and "cover" in f.label.lower():
            d.action, d.value, d.source, d.reason = (
                "upload",
                str(cover_letter),
                "cover_letter",
                "Tailored cover letter.",
            )
        elif f.required:
            d.action, d.reason = "ask", "A required file upload that isn't a resume (not supported yet)."
        else:
            d.reason = "Optional file upload (e.g. cover letter): left empty."
        return d
    if f.current_value and not f.error and not force:
        d.action, d.value, d.source, d.reason = "keep", f.current_value, "linkedin", "Already filled in on LinkedIn."
        return d

    fld = to_form_field(f)
    res = answer_question(qa, fld, job)
    d.answer = _result_dict(res)
    d.confidence, d.evidence, d.best_guess, d.reason = res.confidence, list(res.evidence), res.best_guess, res.reason
    value = map_to_field(res.value, fld) if res.value is not None else None
    if f.is_consent and res.source != "history":
        value = None
        d.reason = "Consent: only filled when you approved this exact text before."
    if value is not None and f.error and f.current_value is not None and value == f.current_value:
        value = None  # the same value LinkedIn just rejected: ask you instead of repeating it
        d.best_guess = None
    if value is not None and not res.needs_user:
        d.action, d.value, d.source = "fill", value, res.source
    elif f.required or f.error:
        d.action = "ask"
    else:
        d.action, d.reason = "skip", f"Optional; left empty. {d.reason}".strip()
    if f.error:
        d.reason = f"LinkedIn says: {f.error}. {d.reason}".strip()
    return d
