"""ResumeParser: resume text -> ParsedResume (design §4.2, §6.2). Runs on import; the user reviews the result."""

from __future__ import annotations

from typing import Any

import dspy

from jobagent.profile.schema import ParsedResume
from jobagent.programs.base import ModuleSpec, register


class ParseResume(dspy.Signature):
    """Convert the plain text of a resume into the structured profile schema.
    Rules:
    - Copy text verbatim: names, employers, titles, dates, degrees, bullets and numbers exactly as written.
      Do not reword, summarize, translate, correct or add anything.
    - Keep every role, education entry and bullet; keep the resume's order (newest first).
    - Dates stay as written ('November 2025', 'Present', '1997'). Do not convert them.
    - Bullets: drop only the marker ('-', '•'). A short intro sentence under a role goes in `summary`.
    - A per-role 'Technical Skills:' line goes into that role's `skills`, split on '·', ',' or '/' separators
      only where the resume clearly lists separate items.
    - Courses and certifications go in `certifications`; organizations and volunteering in `activities`.
    - Leave a field empty or null when the resume does not state it. Never guess."""

    resume_text: str = dspy.InputField(desc="Plain text extracted from the resume file")
    resume: ParsedResume = dspy.OutputField()


def _key(company: str, title: str) -> tuple[str, str]:
    return company.strip().lower(), title.strip().lower()


def resume_metric(gold: dspy.Example, pred: Any, trace: Any = None) -> float:
    """Recall of roles (company+title) and bullets, averaged; 0 if output is missing."""
    try:
        g, p = gold.resume, pred.resume
        g = g if isinstance(g, ParsedResume) else ParsedResume.model_validate(g)
        p = p if isinstance(p, ParsedResume) else ParsedResume.model_validate(p)
    except Exception:
        return 0.0
    gold_roles = {_key(e.company, e.title) for e in g.experience}
    pred_roles = {_key(e.company, e.title) for e in p.experience}
    gold_bullets = {b.strip() for e in g.experience for b in e.bullets}
    pred_bullets = {b.strip() for e in p.experience for b in e.bullets}
    roles = len(gold_roles & pred_roles) / len(gold_roles) if gold_roles else 1.0
    bullets = len(gold_bullets & pred_bullets) / len(gold_bullets) if gold_bullets else 1.0
    return (roles + bullets) / 2


RESUME_PARSER = register(
    ModuleSpec(
        name="resume_parser",
        role="judge",
        output_field="resume",
        output_model=ParsedResume,
        input_fields=("resume_text",),
        build=lambda: dspy.Predict(ParseResume),
        metric=resume_metric,
        description="Resume text -> structured profile (verbatim copy, no invention)",
    )
)
