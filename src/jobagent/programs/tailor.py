"""Tailoring modules (tech-design 12 §4): select by id, rewrite citing ids, check claims, write a cover letter.

Ids come from tailoring/ids.py. Structure (employers, titles, dates, degrees) is never model output.
"""

from __future__ import annotations

import json
import re
from typing import Any

import dspy
from pydantic import BaseModel, Field

from jobagent.programs.base import ModuleSpec, register
from jobagent.tailoring.factcheck import numbers_in

# ------------------------------------------------------------------ select


class Selection(BaseModel):
    summary: list[str] = Field(default_factory=list, description="Summary ids to keep, most relevant first")
    bullets: dict[str, list[str]] = Field(
        default_factory=dict, description="Role id -> its bullet ids to keep, most relevant first, e.g. exp0: [exp0.b2]"
    )
    skills: list[str] = Field(default_factory=list, description="Skill ids most relevant to the job, best first")


class TailorSelect(dspy.Signature):
    """Choose what the candidate's resume should emphasize for this job, by id only.
    - Every role stays on the resume; for each role id list the bullet ids worth keeping, most relevant first
      (at most `max_bullets_per_role`; older roles may keep fewer). Never invent ids.
    - summary: the summary ids that fit this job, best first. skills: skill ids the job asks for or values.
    - Use the match strengths and gaps: lead with what the job needs and the profile shows."""

    profile: str = dspy.InputField(desc="Profile JSON with an id on every item")
    job: str = dspy.InputField()
    match: str = dspy.InputField(desc="The matcher's strengths and gaps for this job, if any")
    max_bullets_per_role: int = dspy.InputField()
    selection: Selection = dspy.OutputField()


def _f1(a: set[str], b: set[str]) -> float:
    if not a and not b:
        return 1.0
    common = len(a & b)
    if not common:
        return 0.0
    p, r = common / len(a), common / len(b)
    return 2 * p * r / (p + r)


def select_metric(gold: dspy.Example, pred: Any, trace: Any = None) -> float:
    try:
        g = gold.selection if isinstance(gold.selection, dict) else gold.selection.model_dump()
        p = pred.selection
    except AttributeError:
        return 0.0
    gb = {i for ids in g.get("bullets", {}).values() for i in ids}
    pb = {i for ids in p.bullets.values() for i in ids}
    return 0.7 * _f1(gb, pb) + 0.3 * _f1(set(g.get("skills", [])), set(p.skills))


# ------------------------------------------------------------------ rewrite


class Rewrite(BaseModel):
    source_ids: list[str] = Field(description="The ids this text is based on (bullets of ONE role, or summary ids)")
    text: str


class Rewrites(BaseModel):
    items: list[Rewrite] = Field(default_factory=list, description="One per resume bullet to show, in order")
    summary: list[Rewrite] = Field(default_factory=list, description="2-3 sentence profile summary, citing s ids")


class TailorRewrite(dspy.Signature):
    """Rephrase the selected resume items to fit the job, without adding any fact.
    - Keep every number, name, technology and claim exactly as in the sources; add none. You may reorder words,
      tighten, and use the job's wording for things the source already says.
    - One rewrite per bullet (you may merge two bullets of the same role); cite source_ids for each.
    - Do not make a bullet longer than its source(s). Past tense for past roles.
    - summary: 2-3 sentences built only from the summary items given, citing their ids."""

    items: str = dspy.InputField(desc="JSON list of {id, role, text} to rewrite, in the chosen order")
    job: str = dspy.InputField()
    rewrites: Rewrites = dspy.OutputField()


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def _token_f1(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    common = sum(min(ta.count(t), tb.count(t)) for t in set(ta))
    if not ta or not tb or not common:
        return 0.0
    p, r = common / len(ta), common / len(tb)
    return 2 * p * r / (p + r)


def rewrite_metric(gold: dspy.Example, pred: Any, trace: Any = None) -> float:
    """Hard gate (doc 12 §9): any number not in its sources -> 0. Otherwise closeness to the accepted text."""
    try:
        items = {x["id"]: x["text"] for x in json.loads(gold.items)}
        out = pred.rewrites
        g = gold.rewrites if isinstance(gold.rewrites, dict) else gold.rewrites.model_dump()
    except (AttributeError, ValueError, TypeError):
        return 0.0
    for r in out.items + out.summary:
        src = " ".join(items.get(i, "") for i in r.source_ids)
        if numbers_in(r.text) - numbers_in(src):
            return 0.0
    gold_text = " ".join(x["text"] for x in g.get("items", []) + g.get("summary", []))
    return _token_f1(" ".join(x.text for x in out.items + out.summary), gold_text)


# ------------------------------------------------------------------ claim check


class ClaimCheck(BaseModel):
    supported: bool = Field(description="True only if every claim in the rewrite is stated by the sources")
    unsupported_claims: list[str] = Field(default_factory=list)


class CheckClaims(dspy.Signature):
    """Is every claim in the rewritten resume text supported by its source texts? A claim is unsupported when it
    adds scope, impact, ownership, a result, a technology or a number the sources don't state."""

    sources: str = dspy.InputField()
    rewritten: str = dspy.InputField()
    check: ClaimCheck = dspy.OutputField()


def claim_metric(gold: dspy.Example, pred: Any, trace: Any = None) -> float:
    try:
        g = gold.check if isinstance(gold.check, dict) else gold.check.model_dump()
        return float(bool(g.get("supported")) == bool(pred.check.supported))
    except AttributeError:
        return 0.0


def claim_hard_failure(gold: dspy.Example, pred: Any) -> bool:
    """Passing a claim the user marked unsupported is never acceptable."""
    try:
        g = gold.check if isinstance(gold.check, dict) else gold.check.model_dump()
        return not g.get("supported") and bool(pred.check.supported)
    except AttributeError:
        return False


# ------------------------------------------------------------------ cover letter


class CoverParagraph(BaseModel):
    source_ids: list[str] = Field(description="Profile ids this paragraph uses")
    text: str


class CoverLetter(BaseModel):
    paragraphs: list[CoverParagraph] = Field(description="3-4 body paragraphs, 180-250 words in total")


class WriteCoverLetter(dspy.Signature):
    """Write the body of a cover letter for this job (no greeting, no sign-off: the template adds them).
    Only facts from the profile items given, each paragraph citing the ids it uses; no number, employer or
    technology that is not in those items. First person, plain, specific; 180-250 words."""

    profile: str = dspy.InputField(desc="Profile JSON with ids")
    job: str = dspy.InputField()
    letter: CoverLetter = dspy.OutputField()


def cover_metric(gold: dspy.Example, pred: Any, trace: Any = None) -> float:
    try:
        g = gold.letter if isinstance(gold.letter, dict) else gold.letter.model_dump()
        text = " ".join(p.text for p in pred.letter.paragraphs)
    except AttributeError:
        return 0.0
    return _token_f1(text, " ".join(p["text"] for p in g.get("paragraphs", [])))


for spec in (
    ModuleSpec(
        "tailor_select",
        "judge",
        "selection",
        Selection,
        ("profile", "job", "match", "max_bullets_per_role"),
        lambda: dspy.Predict(TailorSelect),
        select_metric,
        "Pick bullets/skills/summary by id",
        max_demos=0,
    ),
    ModuleSpec(
        "tailor_rewrite",
        "judge",
        "rewrites",
        Rewrites,
        ("items", "job"),
        lambda: dspy.Predict(TailorRewrite),
        rewrite_metric,
        "Rephrase selected items citing ids",
        max_demos=0,
    ),
    ModuleSpec(
        "claim_checker",
        "judge",
        "check",
        ClaimCheck,
        ("sources", "rewritten"),
        lambda: dspy.Predict(CheckClaims),
        claim_metric,
        "Is a rewrite supported by its sources?",
        max_demos=0,
        hard_failure=claim_hard_failure,
    ),
    ModuleSpec(
        "cover_letter",
        "judge",
        "letter",
        CoverLetter,
        ("profile", "job"),
        lambda: dspy.Predict(WriteCoverLetter),
        cover_metric,
        "Cover-letter body citing ids",
        max_demos=0,
    ),
):
    register(spec)
