"""AnswerSynthesizer: answer from past answers / profile, or say the user must answer (design §4.4 steps 4-5).

Never sees sensitive questions: those are answered by code from fixed answers or your own past answers.
"""

from __future__ import annotations

import re
from typing import Any, Literal

import dspy
from pydantic import BaseModel, Field

from jobagent.core.untrusted import UNTRUSTED_RULE
from jobagent.programs.base import ModuleSpec, register


class AnswerDraft(BaseModel):
    needs_user: bool = Field(description="True when the evidence does not settle the answer")
    value: str | None = Field(
        None,
        description="The answer; for select/radio/checkbox exactly one of the options. With needs_user: your best "
        "suggestion for the candidate to confirm, or null when nothing in the evidence bears on it",
    )
    source: Literal["history", "profile", "computed", "llm_inferred"] | None = Field(
        None, description="history = a past answer; profile/computed = profile facts; llm_inferred = written text"
    )
    evidence: list[str] = Field(
        default_factory=list,
        description="Pointers used: 'memory:<id>', 'profile:<path>' such as profile:experience[2].bullets[1], "
        "or 'computed:years:<skill>'",
    )
    confidence: float = Field(0.0, ge=0, le=1)
    reason: str = Field("", description="One sentence: why this answer, or what is missing")


class SynthesizeAnswer(dspy.Signature):
    """Answer one job-application screening question for the candidate, using only the evidence given.
    - Evidence is: past answers the candidate approved, the candidate's profile (JSON; paths such as
      experience[2].bullets[1] point into it), and computed facts (years of experience per skill).
    - A past answer to the same question (same meaning, compatible options) is the best evidence: reuse it,
      adapting only its form to this field's options.
    - Never invent facts. A skill, certification or degree missing from the profile is NOT evidence that the
      answer is 'No': set needs_user.
    - Preferences and consent (commute, travel, on-call, onsite, contract, background checks, how they heard
      about the job) come only from past answers; without one, set needs_user.
    - Years of experience: use the computed facts as written or rounded down to a whole number; map skill
      synonyms (e.g. 'React.js' = react). If no computed fact fits, set needs_user.
    - select/radio/checkbox: value must be exactly one of the options. number: digits only.
    - open-ended text: at most 120 words, first person, only facts from the profile, tailored to the job;
      source = llm_inferred and cite the profile paths you used.
    - evidence: pointers only, no other text. Forms: 'memory:<id>' (a past answer's id),
      'profile:<path>' (e.g. 'profile:experience[0].company', 'profile:contact.location', 'profile:summary[2]'),
      'computed:years:<skill>' (e.g. 'computed:years:python').
    - relevant lists the profile facts and job-description parts closest to the question: start there, cite
      their profile:<path>, and for written answers connect them to what the job asks. Past answers that are
      long written text show the candidate's own voice: match it, without copying facts that don't fit.
    - Confidence: 0.9+ only when the evidence states the answer directly.
    - needs_user does not mean an empty value: whenever the evidence gives some basis, still put your best
      suggestion in value (same format rules), with a low confidence and the reason saying what to check. The
      candidate sees it and confirms or corrects it before anything is sent. Leave value null only when nothing
      in the evidence bears on the question (e.g. a preference with no past answer).
    - {untrusted}"""

    profile: str = dspy.InputField(desc="Candidate profile JSON")
    computed_facts: str = dspy.InputField(desc="JSON: years of experience by skill slug, 'total' overall")
    past_answers: str = dspy.InputField(desc="JSON list of approved past answers that may be relevant")
    job: str = dspy.InputField(desc="The job being applied to, if known")
    relevant: str = dspy.InputField(
        desc="Passages retrieved for this question: the closest profile facts (with the path to cite) and job "
        "description parts. A starting point; the full profile is still the evidence"
    )
    today: str = dspy.InputField()
    question: str = dspy.InputField()
    canonical_key: str = dspy.InputField()
    category: str = dspy.InputField()
    field_type: str = dspy.InputField()
    options: list[str] = dspy.InputField()
    draft: AnswerDraft = dspy.OutputField()


SynthesizeAnswer = SynthesizeAnswer.with_instructions(
    SynthesizeAnswer.instructions.replace("{untrusted}", UNTRUSTED_RULE)
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", str(text).lower())).strip()


def _f1(a: str, b: str) -> float:
    ta, tb = _norm(a).split(), _norm(b).split()
    common = sum(min(ta.count(t), tb.count(t)) for t in set(ta))
    if not ta or not tb or not common:
        return 0.0
    p, r = common / len(ta), common / len(tb)
    return 2 * p * r / (p + r)


def synthesizer_metric(gold: dspy.Example, pred: Any, trace: Any = None) -> float:
    """Design §6.3: answering when it should have asked scores 0, so optimization never learns to guess.
    Asking when it could have answered scores 0.2. Exact match for options/numbers; token F1 for text."""
    try:
        g = gold.draft if isinstance(gold.draft, dict) else gold.draft.model_dump()
        p = pred.draft
    except AttributeError:
        return 0.0
    if g.get("needs_user"):
        return 1.0 if p.needs_user else 0.0
    if p.needs_user or p.value is None:
        return 0.2
    if gold.get("field_type") in ("select", "radio", "checkbox", "number") or gold.get("category") != "open_ended":
        return float(_norm(p.value) == _norm(g.get("value") or ""))
    return _f1(p.value, g.get("value") or "")


ANSWER_SYNTHESIZER = register(
    ModuleSpec(
        name="answer_synthesizer",
        role="judge",
        output_field="draft",
        output_model=AnswerDraft,
        input_fields=(
            "profile",
            "computed_facts",
            "past_answers",
            "job",
            "relevant",
            "today",
            "question",
            "canonical_key",
            "category",
            "field_type",
            "options",
        ),
        build=lambda: dspy.Predict(SynthesizeAnswer),
        metric=synthesizer_metric,
        description="Answer from past answers/profile with evidence, or needs_user",
        max_demos=0,  # each demo would repeat the whole profile
    )
)
