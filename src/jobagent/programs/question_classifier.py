"""QuestionClassifier: screening question -> canonical key + category (design §4.4 step 1, `fast` role)."""

from __future__ import annotations

from typing import Any

import dspy
from pydantic import BaseModel, Field

from jobagent.programs.base import ModuleSpec, register
from jobagent.qa.types import Category


class QuestionClass(BaseModel):
    canonical_key: str = Field(description="A known key with the same meaning, else a new key in the same form")
    category: Category


class ClassifyQuestion(dspy.Signature):
    """Map a job-application screening question to a canonical key and a category.
    Reuse a known key whenever the question asks the same thing, even if worded differently.
    Otherwise create a key in the same form: snake_case root, optional ':qualifier'
    (country = ISO-2 lowercase such as us/ca/gb; skill = lowercase slug such as python, csharp, dotnet, spring_boot).
    Patterns: years_experience:<skill>, has_skill:<skill>, certification:<name>, education_level:<level>,
    language_proficiency:<iso639>, workplace_ok:<onsite|hybrid|remote>, employment_type_ok:<type>.
    Categories:
    sensitive: work authorization, visa sponsorship, relocation, notice period / start date, salary,
      demographics (gender, race, veteran, disability, pronouns), age, criminal record, security clearance.
    factual_profile: answerable from the candidate's work history, skills, education, contact details.
    preference: the candidate's choices or consent: commute, travel, on-call, onsite/hybrid, contract work,
      background checks, how they heard about the job.
    open_ended: free-text answers such as motivation, cover letter, 'anything else', describe a project."""

    known_keys: str = dspy.InputField(desc="One per line: key | category | example phrasing")
    question: str = dspy.InputField()
    field_type: str = dspy.InputField(desc="text, textarea, number, select, radio or checkbox")
    options: list[str] = dspy.InputField(desc="Choices for select/radio/checkbox; empty otherwise")
    result: QuestionClass = dspy.OutputField()


def classifier_metric(gold: dspy.Example, pred: Any, trace: Any = None) -> float:
    """Half for the exact key, half for the category."""
    try:
        g, p = gold.result, pred.result
        g_key, g_cat = (g["canonical_key"], g["category"]) if isinstance(g, dict) else (g.canonical_key, g.category)
        return 0.5 * (p.canonical_key.strip().lower() == g_key) + 0.5 * (p.category == g_cat)
    except (AttributeError, KeyError, TypeError):
        return 0.0


QUESTION_CLASSIFIER = register(
    ModuleSpec(
        name="question_classifier",
        role="fast",
        output_field="result",
        output_model=QuestionClass,
        input_fields=("known_keys", "question", "field_type", "options"),
        build=lambda: dspy.Predict(ClassifyQuestion),
        metric=classifier_metric,
        description="Screening question -> canonical key + category",
    )
)
