"""Seed data for Phase 1 (plan: "seed dataset ... you review once").

- Classifier examples come free from the catalog phrasings (key + category are known).
- Seed answers: `draft_answers` runs the pipeline over the catalog and writes a YAML file of
  proposed answers. You edit it, then `import_answers` saves your answers to memory and turns
  them into labeled examples for the AnswerSynthesizer (including "should ask you" cases).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from jobagent.core.user_context import UserContext
from jobagent.memory.repos import ExamplesRepo
from jobagent.qa.memory import CatalogRepo
from jobagent.qa.pipeline import QAContext, answer_question, classify, synth_inputs
from jobagent.qa.types import FormField, JobContext

_YES_NO = re.compile(r"^(are|do|did|have|has|will|would|can|is)\b", re.I)


def guess_field(question: str) -> FormField:
    """A plausible LinkedIn field for a catalog question (Yes/No radio, number, or text)."""
    if re.match(r"how many years", question, re.I):
        return FormField(question, "number")
    if _YES_NO.match(question):
        return FormField(question, "radio", ("Yes", "No"))
    return FormField(question, "text")


def seed_classifier_examples(ctx: UserContext, conn, known_keys: str) -> int:
    repo = ExamplesRepo(ctx, conn)
    have = {r.inputs.get("question") for r in repo.list("question_classifier")}
    n = 0
    for key, category, phrasings in CatalogRepo(conn).all():
        for q in phrasings:
            if q in have:
                continue
            fld = FormField(q, "textarea") if category == "open_ended" else guess_field(q)
            inputs = {
                "known_keys": known_keys,
                "question": q,
                "field_type": fld.field_type,
                "options": list(fld.options),
            }
            repo.add("question_classifier", inputs, {"canonical_key": key, "category": category}, "seed")
            n += 1
    return n


HEADER = """\
# Proposed answers to common screening questions. Edit, then run:
#   jobagent answers import <this file>
# For each entry:
#   answer:     your answer (leave empty to skip the entry). It is saved to your answer memory.
#   should_ask: true if the agent should ask you rather than answer this from your profile
#               (e.g. preferences or anything your profile doesn't show). Used to train the model.
# status/proposed/source/evidence/reason are information only.
"""


def draft_answers(qa: QAContext) -> list[dict[str, Any]]:
    entries = []
    for key, category, phrasings in qa.catalog.all():
        fld = guess_field(phrasings[0])
        if category == "open_ended":
            fld = FormField(fld.question, "textarea")
        res = answer_question(qa, fld, classified=(key, category))
        proposed = res.value if res.value is not None else res.best_guess
        entries.append(
            {
                "question": fld.question,
                "key": key,
                "category": res.category or category,
                "field_type": fld.field_type,
                "options": list(fld.options),
                "status": "auto" if res.value is not None else "needs_you",
                "proposed": proposed,
                "source": res.source,
                "evidence": res.evidence,
                "reason": res.reason,
                "answer": proposed,
                "should_ask": bool((res.trace.get("draft") or {}).get("needs_user")),
            }
        )
    return entries


def write_draft(entries: list[dict[str, Any]], path: Path) -> None:
    path.write_text(HEADER + yaml.safe_dump(entries, sort_keys=False, allow_unicode=True, width=110), encoding="utf-8")


def import_answers(qa: QAContext, path: Path) -> dict[str, int]:
    """Save each answered entry to memory (approved, source=user) and as a synthesizer example."""
    entries = yaml.safe_load(path.read_text(encoding="utf-8")) or []
    counts = {"saved": 0, "skipped": 0, "examples": 0}
    examples = ExamplesRepo(qa.ctx, qa.conn)
    for e in entries:
        answer = e.get("answer")
        if answer is None or str(answer).strip() == "":
            counts["skipped"] += 1
            continue
        answer = str(answer).strip() if not isinstance(answer, bool) else ("Yes" if answer else "No")
        fld = FormField(e["question"], e.get("field_type", "text"), tuple(e.get("options") or ()))
        if e.get("key") and e.get("category"):
            key, category = e["key"], e["category"]
        else:
            key, category = classify(qa, fld)
        if category != "sensitive":  # the model never answers sensitive questions, so no example
            inputs = synth_inputs(qa, fld, key, category, JobContext(), [])
            should_ask = bool(e.get("should_ask"))
            gold = {
                "needs_user": should_ask,
                "value": None if should_ask else answer,
                "source": None if should_ask else (e.get("source") if e.get("source") != "fixed" else None),
                "evidence": [] if should_ask else list(e.get("evidence") or []),
                "confidence": 0.0 if should_ask else 0.95,
                "reason": "Seed answer reviewed by you.",
            }
            examples.add("answer_synthesizer", inputs, gold, "seed")
            counts["examples"] += 1
        qa.answers.add(fld, key, answer, "user", approved=True, confidence=1.0, embedder=qa.embedder)
        qa.catalog.learn(key, category, fld.question)
        counts["saved"] += 1
    return counts
