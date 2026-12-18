"""Frozen test sets: a snapshot of each module's gold examples, so scores from different dates compare.

The live `examples` table grows and changes as you use the app; a bench run scores a frozen file instead:
data/users/<id>/evals/<module>-<YYYYMMDD>-<hash>.json. The id includes a hash of the cases, so two runs on the
same id scored the same questions. These files hold your profile and answers: they stay in data/, never the repo.

Sources of gold cases:
- matcher: your Apply/Skip labels and approve/decline decisions (examples table);
- question_classifier: the labelled classifier examples (examples table);
- answer_synthesizer: the examples table (seed, and answers corrected through the pipeline), plus every answer
  you saved on the Questions page, rebuilt with today's inputs. For those, your own answer to the same question is
  left out of the model's past answers, so the case asks "would the model have got your answer?".
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from jobagent.core.user_context import UserContext
from jobagent.memory.repos import ExamplesRepo
from jobagent.qa.types import SENSITIVE_ROOTS, FormField, JobContext, norm_text, root_of

MODULES = ("matcher", "question_classifier", "answer_synthesizer")
QUESTIONS_PAGE = "questions_page"  # source of answer cases rebuilt from answers you saved
LONG_ANSWER = 80  # a text answer this long is a written (open_ended) answer


@dataclass
class Case:
    id: str
    inputs: dict[str, Any]
    gold: dict[str, Any]
    source: str


@dataclass
class TestSet:
    id: str
    module: str
    created: str
    cases: list[Case] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "module": self.module,
            "created": self.created,
            "notes": self.notes,
            "cases": [c.__dict__ for c in self.cases],
        }

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> TestSet:
        return cls(d["id"], d["module"], d["created"], [Case(**c) for c in d["cases"]], d.get("notes", []))


def evals_dir(ctx: UserContext) -> Path:
    return ctx.paths.root / "evals"


def _digest(cases: list[Case]) -> str:
    blob = json.dumps([[c.id, c.inputs, c.gold] for c in cases], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:8]


def make_set(module: str, cases: list[Case], today: date, notes: list[str] | None = None) -> TestSet:
    return TestSet(f"{module}-{today:%Y%m%d}-{_digest(cases)}", module, today.isoformat(), cases, notes or [])


def save_set(ctx: UserContext, ts: TestSet) -> Path:
    folder = evals_dir(ctx)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{ts.id}.json"
    path.write_text(json.dumps(ts.to_json(), ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def load_set(path: Path) -> TestSet:
    return TestSet.from_json(json.loads(path.read_text(encoding="utf-8")))


def latest_set(ctx: UserContext, module: str) -> TestSet | None:
    """The newest frozen set of a module (by date in the name, then file time), or None."""
    files = sorted(evals_dir(ctx).glob(f"{module}-*.json"), key=lambda p: (p.stem.split("-")[-2], p.stat().st_mtime))
    return load_set(files[-1]) if files else None


def find_set(ctx: UserContext, set_id: str) -> TestSet | None:
    path = evals_dir(ctx) / f"{set_id}.json"
    return load_set(path) if path.is_file() else None


# ----------------------------------------------------------------- export


def example_cases(ctx: UserContext, conn: sqlite3.Connection, module: str) -> list[Case]:
    return [Case(r.id, r.inputs, r.gold, r.source) for r in ExamplesRepo(ctx, conn).list(module)]


def _category(qa: Any, fld: FormField, answer: str) -> tuple[str, str] | None:
    """(key, category) without a model call: a catalog phrasing, else from the field. None = sensitive."""
    from jobagent.qa.pipeline import catalog_match

    hit = catalog_match(qa, fld)
    if hit:
        key, category = hit
    elif fld.field_type in ("text", "textarea") and len(answer) >= LONG_ANSWER:
        key, category = "", "open_ended"
    else:
        key, category = "", "factual_profile"
    if category == "sensitive" or root_of(key) in SENSITIVE_ROOTS:
        return None  # answered from your fixed answers, never by the model: not an answer-model case
    return key, category


def questions_page_cases(qa: Any) -> tuple[list[Case], int]:
    """Answer cases from the answers you saved on the Questions page. -> (cases, sensitive ones left out)."""
    from jobagent.qa.pipeline import synth_inputs

    rows = qa.conn.execute(
        "SELECT a.id, a.question_raw, a.field_type, a.options_json, a.answer, a.job_id, "
        "j.company, j.title, j.description FROM answers a "
        "LEFT JOIN jobs j ON j.user_id = a.user_id AND j.job_id = a.job_id "
        "WHERE a.user_id = ? AND a.source = 'user' AND a.approved_by_user = 1 ORDER BY a.created_at",
        (qa.ctx.user_id,),
    ).fetchall()
    cases, sensitive, seen = [], 0, set()
    for r in rows:
        ftype = r["field_type"] or "text"
        if ftype in ("file", "resume") or norm_text(r["question_raw"]) in seen:
            continue
        seen.add(norm_text(r["question_raw"]))
        fld = FormField(r["question_raw"], ftype, tuple(json.loads(r["options_json"] or "[]")), True)
        kc = _category(qa, fld, r["answer"])
        if kc is None:
            sensitive += 1
            continue
        key, category = kc
        past = _past_without(qa, fld, key, category)
        job = JobContext(r["company"], r["title"], r["description"], r["job_id"])
        inputs = synth_inputs(qa, fld, key, category, job, past)
        gold = {
            "needs_user": False,
            "value": r["answer"],
            "source": None,
            "evidence": [],
            "confidence": 1.0,
            "reason": "your answer",
        }
        cases.append(Case(f"answer:{r['id']}", inputs, gold, QUESTIONS_PAGE))
    return cases, sensitive


def _past_without(qa: Any, fld: FormField, key: str, category: str) -> list[Any]:
    """The past answers the pipeline would show, minus your answers to this same question."""
    from jobagent.qa.pipeline import WRITTEN_MIN_CHARS, WRITTEN_SIMILARITY

    same = norm_text(fld.question)
    found: dict[str, Any] = {a.id: a for a in (qa.answers.by_key(key) if key else [])}
    if qa.embedder is not None:
        s = qa.ctx.app.qa
        for a, _ in qa.answers.similar(fld.question, qa.embedder, s.memory_similarity, s.memory_top_k + 1):
            found.setdefault(a.id, a)
        if category == "open_ended":
            for a, _ in qa.answers.similar(fld.question, qa.embedder, WRITTEN_SIMILARITY, s.memory_top_k + 1):
                if len(a.answer) >= WRITTEN_MIN_CHARS:
                    found.setdefault(a.id, a)
    return [a for a in found.values() if norm_text(a.question_raw) != same]


def export_sets(ctx: UserContext, conn: sqlite3.Connection, qa: Any, today: date) -> list[tuple[TestSet, Path]]:
    """Freeze every module's cases into a new set file (an unchanged set keeps its id: no duplicate file)."""
    out = []
    for module in MODULES:
        cases = example_cases(ctx, conn, module)
        notes = []
        if module == "answer_synthesizer" and qa is not None:
            extra, sensitive = questions_page_cases(qa)
            have = {norm_text(str(c.inputs.get("question", ""))) for c in cases}
            extra = [c for c in extra if norm_text(c.inputs["question"]) not in have]
            cases += extra
            notes.append(f"{len(extra)} cases from answers you saved on the Questions page")
            if sensitive:
                notes.append(f"{sensitive} sensitive answers left out (never answered by the model)")
        if not cases:
            continue
        ts = make_set(module, cases, today, notes)
        existing = [p for p in evals_dir(ctx).glob(f"{module}-*-{ts.id.rsplit('-', 1)[1]}.json")]
        if existing:
            out.append((load_set(existing[0]), existing[0]))
            continue
        out.append((ts, save_set(ctx, ts)))
    return out
