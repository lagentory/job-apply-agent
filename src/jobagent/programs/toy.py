"""Toy module used to prove the LLM + optimization pipeline end to end in Phase 0.

It sorts a screening question into a category, a small precursor of Phase 1's
QuestionClassifier. Not used by the real workflow.
"""

from __future__ import annotations

from typing import Any, Literal

import dspy
from pydantic import BaseModel

from jobagent.programs.base import ModuleSpec, register

Category = Literal["sensitive", "factual_profile", "preference", "open_ended"]


class QuestionCategory(BaseModel):
    category: Category


class CategorizeQuestion(dspy.Signature):
    """Sort a job-application screening question into one category.
    sensitive: work authorization, sponsorship, salary, demographics, disability, veteran status.
    factual_profile: answerable from the candidate's work history, skills or education.
    preference: the candidate's choices, such as relocation, start date or work arrangement.
    open_ended: free-text answers such as motivation or cover-letter style questions."""

    question: str = dspy.InputField()
    result: QuestionCategory = dspy.OutputField()


def exact_category(gold: dspy.Example, pred: Any, trace: Any = None) -> float:
    try:
        return float(pred.result.category == gold.result.category)
    except AttributeError:
        return 0.0


TOY = register(
    ModuleSpec(
        name="toy_question_category",
        role="fast",
        output_field="result",
        output_model=QuestionCategory,
        input_fields=("question",),
        build=lambda: dspy.Predict(CategorizeQuestion),
        metric=exact_category,
        description="Phase 0 toy: categorize a screening question",
    )
)
