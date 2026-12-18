"""Suggested answers for questions waiting on you: from your own earlier answers first, looser than auto-fill.

Auto-fill only reuses an earlier answer when it clearly fits (the same question, or the model citing it). A
suggestion is shown pre-filled on the Questions page and used only after you save it, so it may come from a
question that is merely similar: the note says which earlier question it came from.
"""

from __future__ import annotations

from difflib import SequenceMatcher
from typing import TYPE_CHECKING

from jobagent.qa.types import FormField, map_to_field, norm_text

if TYPE_CHECKING:
    from jobagent.qa.pipeline import QAContext

MIN_EMBED_SCORE = 0.6  # cosine; auto-fill shows candidates from qa.memory_similarity (0.75)
MIN_TEXT_RATIO = 0.6  # word-sequence similarity when there is no embedder


def history_suggestion(qa: QAContext, fld: FormField) -> tuple[str, str] | None:
    """(value, note) from the closest earlier answer that fits this field, or None."""
    want = norm_text(fld.question)
    if not want:
        return None
    candidates: list[tuple[float, object]] = []
    for a in qa.answers.by_question(fld.question):
        candidates.append((1.0, a))
    if qa.embedder is not None:
        try:
            k = max(qa.ctx.app.qa.memory_top_k, 8)
            candidates += [(s, a) for a, s in qa.answers.similar(fld.question, qa.embedder, MIN_EMBED_SCORE, k)]
        except Exception:  # noqa: BLE001  no vectors yet or the model can't load: fall back to text
            pass
    words = want.split()
    for a in qa.answers.list(approved_only=True):
        ratio = SequenceMatcher(None, words, norm_text(a.question_raw).split()).ratio()
        if ratio >= MIN_TEXT_RATIO:
            candidates.append((ratio, a))
    for score, a in sorted(candidates, key=lambda c: -c[0]):
        value = map_to_field(a.answer, fld)  # type: ignore[attr-defined]
        if value is None:
            continue
        same = norm_text(a.question_raw) == want  # type: ignore[attr-defined]
        note = (
            "Your earlier answer to this question."
            if same
            else (
                f'From your earlier answer to "{a.question_raw}"'  # type: ignore[attr-defined]
                + (f" ({a.company})" if getattr(a, "company", None) else "")
                + f": a {score:.0%} match, check it fits."
            )
        )
        return value, note
    return None
