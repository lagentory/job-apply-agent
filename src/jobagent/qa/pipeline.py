"""Screening-question answering (design §4.4).

    0. same question answered before (approved)      -> reuse
    1. QuestionClassifier                             -> canonical key + category
    2. sensitive -> fixed answer / your past answer   -> else ask you (no model ever answers these)
    3. same canonical key answered before (approved)  -> reuse
    4. years of experience computed from your dates   -> best guess, you confirm it once
    5. AnswerSynthesizer over past answers + profile  -> answer with evidence, or needs_user
    6. code checks: options, numbers, evidence exists, confidence and category policy
    7. anything not safe to fill automatically        -> needs_user, with the best guess for you to confirm

Before 1: "have you ever worked for <Company>?" is answered from your work history in code (qa/employers.py).

A result with `value` set may be filled without asking. Otherwise `needs_user` is True.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import dspy

from jobagent.config import Preferences
from jobagent.core.untrusted import suspicious
from jobagent.core.user_context import UserContext
from jobagent.llm.embeddings import Embedder
from jobagent.memory.repos import ExamplesRepo
from jobagent.profile.schema import Profile
from jobagent.programs.base import NeedsReviewError, run_module
from jobagent.qa.employers import KEY as EMPLOYER_KEY
from jobagent.qa.employers import answer_from_history
from jobagent.qa.experience import evidence_roles, years_by_skill
from jobagent.qa.memory import AnswersRepo, CatalogRepo, StoredAnswer
from jobagent.qa.types import (
    COUNTRY_SPECIFIC_ROOTS,
    SENSITIVE_ROOTS,
    AnswerResult,
    FormField,
    JobContext,
    company_specific,
    job_specific,
    map_to_field,
    norm_text,
    normalize_key,
    root_of,
)

WRITTEN_SIMILARITY = 0.5  # looser than reuse: these are examples of your writing, cited only if they fit
WRITTEN_MIN_CHARS = 80


@dataclass
class QAContext:
    ctx: UserContext
    conn: sqlite3.Connection
    preferences: Preferences
    profile: Profile | None
    fast_lm: dspy.LM
    judge_lm: dspy.LM
    embedder: Embedder | None = None
    today: date = field(default_factory=date.today)

    def __post_init__(self) -> None:
        self.answers = AnswersRepo(self.ctx, self.conn)
        self.catalog = CatalogRepo(self.conn)
        self.years = years_by_skill(self.profile, self.today) if self.profile else {}


def _from_memory(
    fld: FormField, stored: list[StoredAnswer], *, this_job: bool = False
) -> tuple[StoredAnswer, str] | None:
    for a in stored:
        if not this_job and company_specific(a.canonical_key):
            continue  # "worked here before?" for one employer says nothing about another
        if (v := map_to_field(a.answer, fld)) is not None:
            return a, v
    return None


def _known_keys(qa: QAContext) -> str:
    return "\n".join(f"{k} | {c} | {p[0] if p else ''}" for k, c, p in qa.catalog.all())


def catalog_match(qa: QAContext, fld: FormField) -> tuple[str, str] | None:
    """The question is word for word a catalog phrasing: its key, with no model call."""
    want = norm_text(fld.question)
    for key, category, phrasings in qa.catalog.all():
        if any(norm_text(p) == want for p in phrasings):
            return key, "sensitive" if root_of(key) in SENSITIVE_ROOTS else category
    return None


def classify(qa: QAContext, fld: FormField) -> tuple[str, str]:
    if hit := catalog_match(qa, fld):
        return hit
    res = run_module(
        qa.ctx,
        qa.conn,
        "question_classifier",
        lm=qa.fast_lm,
        known_keys=_known_keys(qa),
        question=fld.question,
        field_type=fld.field_type,
        options=list(fld.options),
    )
    key = normalize_key(res.value.canonical_key)
    category = qa.catalog.category_of(key) or res.value.category
    if root_of(key) in SENSITIVE_ROOTS:
        category = "sensitive"  # code decides what is sensitive, not the model
    return key, category


def _sensitive(qa: QAContext, fld: FormField, key: str, out: AnswerResult) -> AnswerResult:
    fixed = qa.preferences.fixed_answers
    root = root_of(key)
    if key in fixed:
        fixed_key = key
    elif root in fixed and not (root in COUNTRY_SPECIFIC_ROOTS and ":" in key):
        fixed_key = root
    else:
        fixed_key = None
    if fixed_key is not None and fixed[fixed_key] is not None:
        value = map_to_field(fixed[fixed_key], fld)
        if value is not None:
            out.value, out.source, out.confidence = value, "fixed", 1.0
            out.evidence = [f"preferences:fixed_answers.{fixed_key}"]
            out.reason = "Your fixed answer."
            return out
        out.best_guess = str(fixed[fixed_key])
        out.reason = f"Your fixed answer for {fixed_key} doesn't fit this field's options."
    hit = _from_memory(fld, qa.answers.by_key(key))
    if hit:
        a, value = hit
        qa.answers.touch(a.id)
        out.value, out.source, out.confidence, out.evidence = value, "history", 1.0, [f"memory:{a.id}"]
        out.reason = "Your earlier answer to this question."
        out.best_guess = None
        return out
    out.needs_user = True
    out.reason = out.reason or "Sensitive question with no fixed answer: only you can answer it."
    return out


def _resolve_profile_path(profile: dict[str, Any], path: str) -> bool:
    node: Any = profile
    for name, idx in re.findall(r"([A-Za-z_]+)|\[(\d+)\]", path):
        try:
            node = node[name] if name else node[int(idx)]
        except (KeyError, IndexError, TypeError):
            return False
    return node not in (None, "", [], {})


_POINTER = re.compile(
    r"^\s*(?:(memory|profile|computed(?:_facts)?)\s*[:.]\s*)?"
    r"([A-Za-z_][A-Za-z0-9_]*(?:\[\d+\])?(?:[.:][A-Za-z0-9_]+(?:\[\d+\])?)*)"
)


_MEMORY = re.compile(r"^\s*memory\s*[:.]\s*([0-9A-Za-z_-]+)")
_BARE_ID = re.compile(r"^\s*([0-9a-f]{8,})\b")


def canonical_evidence(qa: QAContext, pointers: list[str], memory_ids: set[str]) -> tuple[list[str], list[str]]:
    """Read the leading pointer of each evidence item (models add text after it) and check it exists.

    Returns (valid pointers in canonical form, invalid items)."""
    profile = qa.profile.content() if qa.profile else {}
    valid, bad = [], []
    for item in pointers:
        mem = _MEMORY.match(item) or _BARE_ID.match(item)
        if mem and (item.lstrip().startswith("memory") or f"memory:{mem.group(1)}" in memory_ids):
            # saved answer ids are hex and may start with a digit; a bare id counts if it is one of them
            canon = f"memory:{mem.group(1)}"
            (valid if canon in memory_ids else bad).append(canon if canon in memory_ids else item)
            continue
        m = _POINTER.match(item)
        if not m:
            bad.append(item)
            continue
        kind, path = m.group(1) or "", m.group(2)
        if kind == "memory" or (not kind and f"memory:{path}" in memory_ids):
            ok, canon = f"memory:{path}" in memory_ids, f"memory:{path}"
        elif kind.startswith("computed") or path.startswith(("years:", "years_experience.", "years_experience:")):
            skill = re.split(r"[.:]", path, maxsplit=1)[-1]
            ok, canon = skill in qa.years, f"computed:years:{skill}"
        else:
            ok, canon = _resolve_profile_path(profile, path), f"profile:{path}"
        (valid if ok else bad).append(canon if ok else item)
    return list(dict.fromkeys(valid)), bad


def _relevant(qa: QAContext, fld: FormField, job: JobContext) -> str:
    """Retrieved profile and job passages for this question (RAG); empty without embeddings or on any error."""
    from jobagent.memory.repos import SqliteVectorStore
    from jobagent.qa.retrieve import relevant_context

    if qa.embedder is None or qa.profile is None:
        return ""
    try:
        store = SqliteVectorStore(qa.ctx, qa.conn)
        return relevant_context(store, qa.embedder, fld.question, qa.profile.content(), job.description)
    except Exception:  # noqa: BLE001  retrieval only helps; the answer must not depend on it working
        return ""


def synth_inputs(
    qa: QAContext, fld: FormField, key: str, category: str, job: JobContext, past: list[StoredAnswer]
) -> dict[str, Any]:
    return {
        "profile": json.dumps(qa.profile.content(), ensure_ascii=False) if qa.profile else "{}",
        "computed_facts": json.dumps({"years_experience": qa.years}),
        "past_answers": json.dumps([a.as_candidate() for a in past], ensure_ascii=False),
        "job": job.as_text(),
        "relevant": _relevant(qa, fld, job),
        "today": qa.today.isoformat(),
        "question": fld.question,
        "canonical_key": key,
        "category": category,
        "field_type": fld.field_type,
        "options": list(fld.options),
    }


def _synthesize(qa: QAContext, fld: FormField, key: str, category: str, job: JobContext, out: AnswerResult):
    candidates: dict[str, StoredAnswer] = {a.id: a for a in qa.answers.by_key(key)}
    if qa.embedder is not None:
        s = qa.ctx.app.qa
        for a, _score in qa.answers.similar(fld.question, qa.embedder, s.memory_similarity, s.memory_top_k):
            candidates.setdefault(a.id, a)
        if category == "open_ended":  # your own written answers to related questions: your voice and facts
            for a, _score in qa.answers.similar(fld.question, qa.embedder, WRITTEN_SIMILARITY, s.memory_top_k):
                if len(a.answer) >= WRITTEN_MIN_CHARS and len(candidates) < s.memory_top_k + 3:
                    candidates.setdefault(a.id, a)
    inputs = synth_inputs(qa, fld, key, category, job, list(candidates.values()))
    out.trace["synth_inputs"] = inputs
    try:
        draft = run_module(qa.ctx, qa.conn, "answer_synthesizer", lm=qa.judge_lm, **inputs).value
    except NeedsReviewError as exc:
        out.needs_user, out.reason = True, f"The model gave no valid answer ({exc})."
        return out
    out.trace["draft"] = draft.model_dump()
    out.source, out.evidence, out.confidence = draft.source, list(draft.evidence), float(draft.confidence)
    out.reason, out.best_guess = draft.reason, draft.value
    if draft.needs_user or draft.value is None:
        out.needs_user = True
        return out

    value = map_to_field(draft.value, fld)
    problems = []
    if value is None:
        problems.append("the answer doesn't fit the field (options or number)")
    out.evidence, bad = canonical_evidence(qa, out.evidence, {f"memory:{i}" for i in candidates})
    if bad:
        problems.append(f"it cites evidence that doesn't exist: {', '.join(bad)}")
    if not out.evidence and out.source != "llm_inferred":
        problems.append("it cites no evidence")
    if out.confidence < qa.ctx.app.qa.auto_confidence:
        problems.append(f"confidence {out.confidence:.2f} is below {qa.ctx.app.qa.auto_confidence}")
    if category == "open_ended" or out.source == "llm_inferred":
        problems.append("written answers are always reviewed by you in v1")
    if out.source == "computed" or any(e.startswith("computed:") for e in out.evidence):
        problems.append("computed years are estimates from role dates, so you confirm them once")
    if category == "preference" and out.source != "history":
        problems.append("preferences are only filled from your own earlier answers")
    if found := suspicious(job.description):
        problems.append(f"the posting has text aimed at AI tools ({found[0]})")
    if problems:
        out.needs_user = True
        out.reason = f"{draft.reason} Needs you because {'; '.join(problems)}."
        return out
    out.value = value
    for p in out.evidence:
        if p.startswith("memory:"):
            qa.answers.touch(p.removeprefix("memory:"))
    return out


def answer_question(
    qa: QAContext, fld: FormField, job: JobContext | None = None, *, classified: tuple[str, str] | None = None
) -> AnswerResult:
    """Answer one field. `classified` = (key, category) skips the classifier when already known."""
    job = job or JobContext()
    out = AnswerResult(question=fld.question, canonical_key=None, category=None, value=None, source=None)

    # 0. the exact question: first your answer kept with this very job (questions about this company or posting),
    #    then your reusable answers
    if hit := _from_memory(fld, qa.answers.for_job(job.job_id, fld.question), this_job=True):
        a, value = hit
        out.canonical_key, out.category = a.canonical_key, qa.catalog.category_of(a.canonical_key or "")
        out.value, out.source, out.confidence, out.evidence = value, "history", 1.0, [f"memory:{a.id}"]
        out.reason, out.trace["step"] = "You answered this for this job before.", "this_job"
        return out
    hit = _from_memory(fld, qa.answers.by_question(fld.question))
    if hit and (qa.catalog.category_of(hit[0].canonical_key or "") != "open_ended"):
        a, value = hit
        qa.answers.touch(a.id)
        out.canonical_key, out.category = a.canonical_key, qa.catalog.category_of(a.canonical_key or "")
        out.value, out.source, out.confidence, out.evidence = value, "history", 1.0, [f"memory:{a.id}"]
        out.reason, out.trace["step"] = "You answered this exact question before.", "exact_question"
        return out

    # 0b. "have you ever worked for <Company>?": your work history decides, no model (qa/employers.py)
    if hit := answer_from_history(fld, qa.profile.content() if qa.profile else None, job.company):
        out.canonical_key, out.category = EMPLOYER_KEY, "factual_profile"
        out.value, out.source, out.confidence, out.evidence = hit.value, "profile", 1.0, hit.evidence
        out.reason, out.trace["step"] = hit.reason, "work_history"
        return out

    # 1. classify
    try:
        key, category = classified or classify(qa, fld)
        if root_of(key) in SENSITIVE_ROOTS:
            category = "sensitive"
    except NeedsReviewError as exc:
        out.needs_user, out.reason = True, f"Could not classify the question ({exc})."
        return out
    out.canonical_key, out.category = key, category

    # 2. sensitive: code only
    if category == "sensitive":
        out.trace["step"] = "sensitive"
        return _sensitive(qa, fld, key, out)

    # 3. same key answered before (not for written answers, which depend on the job)
    if category != "open_ended":
        hit = _from_memory(fld, qa.answers.by_key(key))
        if hit:
            a, value = hit
            qa.answers.touch(a.id)
            out.value, out.source, out.confidence, out.evidence = value, "history", 0.95, [f"memory:{a.id}"]
            out.reason, out.trace["step"] = "Your earlier answer to the same question.", "same_key"
            return out

    # 4. years of experience: computed, then confirmed by you once
    root, _, skill = key.partition(":")
    if root == "years_experience" and skill in qa.years and qa.profile and not fld.has_options:
        out.trace["step"] = "computed_years"
        out.needs_user = True
        out.best_guess = str(math.floor(qa.years[skill]))
        out.source, out.confidence = "computed", 0.7
        out.evidence = [f"computed:years:{skill}", *evidence_roles(qa.profile, skill, qa.today)]
        out.reason = (
            f"Computed {qa.years[skill]} years from the dates of roles that mention it. "
            "A role counts in full when it mentions the skill, so please confirm once."
        )
        return out

    # 5-7. model over past answers and profile, then code checks
    out.trace["step"] = "synthesizer"
    return _synthesize(qa, fld, key, category, job, out)


def key_answers(qa: QAContext, *, max_calls: int = 300) -> dict[str, int]:
    """Give a question type to your saved answers that have none (answered on the Questions page), so a
    differently worded copy of the same question is recognised without a model call. The catalog is tried
    first (free); otherwise the classifier, at most `max_calls` times. Failures are left for next time."""
    done = calls = failed = 0
    for a in qa.answers.list(approved_only=True, include_job_only=True):
        if a.job_only and not job_specific(a.question_raw, a.company, a.canonical_key):
            qa.answers.set_job_only(a.id, False)  # the rule got stricter: a general question after all
    for a in qa.answers.unkeyed():
        if job_specific(a.question_raw, a.company):
            qa.answers.set_job_only(a.id)  # about one company or posting: kept with its job, not reused
            continue
        fld = FormField(a.question_raw, a.field_type or "text", a.options)  # type: ignore[arg-type]
        hit = catalog_match(qa, fld)
        if hit is None:
            if calls >= max_calls:
                break
            calls += 1
            try:
                hit = classify(qa, fld)
            except Exception:  # noqa: BLE001  a missing type only means less reuse
                failed += 1
                continue
        qa.answers.set_key(a.id, hit[0])
        if company_specific(hit[0]):
            qa.answers.set_job_only(a.id)
        done += 1
    return {"keyed": done, "model_calls": calls, "failed": failed}


def record_user_answer(
    qa: QAContext, fld: FormField, result: AnswerResult, final: str, *, job: JobContext | None = None
) -> str:
    """Save the answer you gave or confirmed, learn the phrasing, and keep a training example."""
    job = job or JobContext()
    accepted_guess = result.best_guess is not None and final == result.best_guess
    source = result.source if accepted_guess and result.source else "user"
    ans_id = qa.answers.add(
        fld,
        result.canonical_key,
        final,
        source,
        approved=True,
        confidence=1.0,
        company=job.company,
        job_id=job.job_id,
        embedder=qa.embedder,
        job_only=job_specific(fld.question, job.company, result.canonical_key),
    )
    if result.canonical_key and result.category:
        qa.catalog.learn(result.canonical_key, result.category, fld.question)
    inputs = result.trace.get("synth_inputs")
    draft = result.trace.get("draft")
    if inputs and draft is not None:
        if draft.get("needs_user"):
            gold, label = {**draft, "value": None}, "user_label"  # asking was right: it lacked the evidence
        else:
            gold = {**draft, "needs_user": False, "value": final}
            label = "user_label" if draft.get("value") == final else "user_correction"
        ExamplesRepo(qa.ctx, qa.conn).add("answer_synthesizer", inputs, gold, label)
    return ans_id
