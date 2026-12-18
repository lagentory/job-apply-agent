"""Matcher: should the candidate apply to this job? (tech-design 11 §5)

The model compares the job's requirements with profile facts only. Code then checks its output
(matching/match.py): evidence pointers must exist in the profile, and "apply" needs a high enough score and no
must-have gap, else it becomes "review".
"""

from __future__ import annotations

from typing import Any, Literal

import dspy
from pydantic import BaseModel, Field

from jobagent.core.untrusted import UNTRUSTED_RULE
from jobagent.programs.base import ModuleSpec, register

Decision = Literal["apply", "review", "skip"]


class Strength(BaseModel):
    point: str = Field(description="A job requirement the candidate meets, in a few words")
    evidence: list[str] = Field(
        default_factory=list,
        description="Profile paths that show it, e.g. 'experience[0].bullets[2]', 'skills[5]', 'education[0]'",
    )


class Gap(BaseModel):
    requirement: str = Field(description="What the job asks for that the profile does not show")
    must_have: bool = Field(
        False, description="True only when the job says it is required (not 'nice to have' / 'preferred')"
    )
    note: str = ""


class MatchResult(BaseModel):
    decision: Decision
    score: int = Field(0, ge=0, le=100, description="Fit 0-100: 70+ strong, 50-69 partial, under 50 poor")
    strengths: list[Strength] = Field(default_factory=list)
    gaps: list[Gap] = Field(default_factory=list)
    summary: str = Field("", description="One or two sentences: why this decision")


class MatchJob(dspy.Signature):
    """Decide whether the candidate should apply to this job, using only the facts in the profile.
    - Read the job's requirements; for each, check the profile. Never assume a skill, degree, certificate or
      years of experience the profile does not show.
    - decision: 'apply' = strong fit and nothing required is missing; 'review' = partial fit or unclear;
      'skip' = a different kind of role (e.g. finance, sales, recruiting for a software engineer), the wrong
      seniority, or a required item the candidate clearly lacks.
    - A must-have gap (a required degree, years, clearance, language, location or work authorization the profile
      or preferences do not meet) means 'skip' or 'review', never 'apply'.
    - Seniority counts: a junior or intern role for a senior candidate is a poor fit; so is an executive role
      the profile doesn't support.
    - The candidate's preferences (titles, workplace types, locations) are context: a job far from the wanted
      titles scores lower.
    - strengths: cite profile paths as evidence (e.g. 'experience[0].bullets[1]', 'skills[3]'); paths only.
    - gaps: list each missing requirement; must_have only when the job says required/must.
    - score: 70+ strong fit, 50-69 partial, under 50 poor.
    - {untrusted}"""

    profile: str = dspy.InputField(desc="Candidate profile JSON; paths such as experience[0].bullets[1] point into it")
    preferences: str = dspy.InputField(desc="What the candidate is looking for, and today's date")
    job: str = dspy.InputField(desc="The job: title, company, location, workplace, salary, description")
    result: MatchResult = dspy.OutputField()


MatchJob = MatchJob.with_instructions(MatchJob.instructions.replace("{untrusted}", UNTRUSTED_RULE))


def _decisions(gold: dspy.Example, pred: Any) -> tuple[str | None, str | None]:
    try:
        g = gold.result if isinstance(gold.result, dict) else gold.result.model_dump()
        return g.get("decision"), pred.result.decision
    except AttributeError:
        return None, None


def matcher_metric(gold: dspy.Example, pred: Any, trace: Any = None) -> float:
    """Agreement with the user's label. 'review' when the user decided is half right (a person looks at it);
    'apply' on a job the user marked 'skip' is 0 and also a hard failure (see matcher_hard_failure)."""
    g, p = _decisions(gold, pred)
    if g is None or p is None:
        return 0.0
    if g == p:
        return 1.0
    if p == "review":
        return 0.5
    return 0.0


def matcher_hard_failure(gold: dspy.Example, pred: Any) -> bool:
    g, p = _decisions(gold, pred)
    return g == "skip" and p == "apply"


MATCHER = register(
    ModuleSpec(
        name="matcher",
        role="judge",
        output_field="result",
        output_model=MatchResult,
        input_fields=("profile", "preferences", "job"),
        build=lambda: dspy.Predict(MatchJob),
        metric=matcher_metric,
        description="Apply / review / skip for one job, with score, strengths (cited) and gaps",
        max_demos=8,
        demo_shared_fields=("profile",),  # demos carry the job and your decision, not another copy of the profile
        hard_failure=matcher_hard_failure,
    )
)
