"""Retrieval suite (no model calls, free): does retrieval find what an answer needs? See docs/workflow/06-rag.md.

- Past answers: for each question type you have an answer for, its other known phrasings are used as queries.
  recall@5 = your answer of that type is among the 5 closest; "at threshold" = it also clears
  qa.memory_similarity, the cut-off the answer model actually sees.
- Profile passages: for answer cases whose gold cites profile facts, the share of cited facts that are among the
  passages retrieved for the question (PROFILE_K of them).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from jobagent.bench.sets import TestSet
from jobagent.memory.repos import SqliteVectorStore
from jobagent.qa.retrieve import PROFILE_K, profile_passages, top_passages
from jobagent.qa.types import norm_text

K = 5


@dataclass
class RetrievalResult:
    answers_n: int = 0
    answers_recall_at_5: float | None = None
    answers_recall_at_threshold: float | None = None
    threshold: float = 0.0
    answers_misses: list[str] = field(default_factory=list)
    profile_n: int = 0
    profile_recall: float | None = None
    profile_not_indexed: int = 0
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def _phrasings_by_key(qa: Any, classifier_set: TestSet | None) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {}
    for key, _cat, ps in qa.catalog.all():
        out.setdefault(key, set()).update(ps)
    for c in classifier_set.cases if classifier_set else []:
        key, q = c.gold.get("canonical_key"), c.inputs.get("question")
        if key and q:
            out.setdefault(key, set()).add(q)
    return out


def answer_recall(qa: Any, classifier_set: TestSet | None, res: RetrievalResult) -> None:
    rows = qa.conn.execute(
        "SELECT question_canonical, question_raw FROM answers WHERE user_id = ? AND approved_by_user = 1 "
        "AND question_canonical IS NOT NULL",
        (qa.ctx.user_id,),
    ).fetchall()
    answered: dict[str, set[str]] = {}
    for r in rows:
        answered.setdefault(r["question_canonical"], set()).add(norm_text(r["question_raw"]))
    threshold = qa.ctx.app.qa.memory_similarity
    res.threshold = threshold
    hits5 = hits_t = n = 0
    for key, phrasings in sorted(_phrasings_by_key(qa, classifier_set).items()):
        if key not in answered:
            continue
        for q in sorted(phrasings):
            if norm_text(q) in answered[key]:
                continue  # the same words: found without retrieval
            n += 1
            found = qa.answers.similar(q, qa.embedder, 0.0, K)
            mine = [s for a, s in found if a.canonical_key == key]
            hits5 += bool(mine)
            hits_t += bool(mine and max(mine) >= threshold)
            if not mine:
                res.answers_misses.append(f"{q[:70]} (wanted {key})")
    res.answers_n = n
    if n:
        res.answers_recall_at_5, res.answers_recall_at_threshold = hits5 / n, hits_t / n
    untyped = qa.conn.execute(
        "SELECT COUNT(*) FROM answers WHERE user_id = ? AND question_canonical IS NULL", (qa.ctx.user_id,)
    ).fetchone()[0]
    if untyped:
        res.notes.append(f"{untyped} answers have no question type (saved on the Questions page) and aren't scored")


def _entry(path: str) -> str:
    m = re.match(r"experience\[\d+\]", path)
    return m.group(0) if m else path


def _covered(cited: str, retrieved: list[str]) -> bool:
    return any(
        r == cited or cited.startswith(r) or r.startswith(cited) or _entry(r) == _entry(cited) != cited
        for r in retrieved
    )


def profile_recall(qa: Any, answer_set: TestSet | None, res: RetrievalResult) -> None:
    store = SqliteVectorStore(qa.ctx, qa.conn)
    got = want = not_indexed = 0
    for c in answer_set.cases if answer_set else []:
        cited = [e.removeprefix("profile:") for e in c.gold.get("evidence") or [] if str(e).startswith("profile:")]
        question = c.inputs.get("question") or ""
        if not cited or not question:
            continue
        try:
            profile = json.loads(c.inputs.get("profile") or "{}")
        except ValueError:
            continue
        passages = profile_passages(profile)
        paths = [p for p, _t in passages]
        q = qa.embedder.embed([question])[0]
        hits = top_passages(store, qa.embedder, "profile", q, [t for _p, t in passages], PROFILE_K)
        retrieved = [paths[i] for i, _s in hits]
        for path in cited:
            if not any(_covered(path, [p]) for p in paths):
                not_indexed += 1  # e.g. contact.location: not a passage, the model reads it from the full profile
                continue
            want += 1
            got += _covered(path, retrieved)
    res.profile_n, res.profile_not_indexed = want, not_indexed
    if want:
        res.profile_recall = got / want


def run_retrieval(qa: Any, classifier_set: TestSet | None, answer_set: TestSet | None) -> RetrievalResult:
    res = RetrievalResult()
    if qa.embedder is None:
        res.notes.append("no embedding model (JOBAGENT_EMBEDDINGS): retrieval by meaning is off")
        return res
    answer_recall(qa, classifier_set, res)
    profile_recall(qa, answer_set, res)
    return res
