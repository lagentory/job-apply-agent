"""Modules suite: each model module on its frozen test set, scored with the module's own metric.

Per module: mean score, hard failures (e.g. the Matcher saying "apply" on a job you skipped), how often the output
was valid, cost and time, and a score per case source. With a program that has few-shot demos active, cases it
could have learned from (the train split) are left out, so the score is never inflated.
"""

from __future__ import annotations

import sqlite3
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import dspy

from jobagent.bench.sets import Case, TestSet
from jobagent.core.user_context import UserContext
from jobagent.llm.usage import BudgetExceededError, call_tags
from jobagent.memory.repos import ExampleRow, ExamplesRepo, ProgramsRepo
from jobagent.optimize.harness import split
from jobagent.programs.base import coerce_output, get_spec, load_program

WORKERS = 4


@dataclass
class CaseResult:
    id: str
    source: str
    score: float
    valid: bool
    hard: bool = False
    got: str = ""
    error: str = ""


@dataclass
class ModuleResult:
    module: str
    set_id: str
    model: str
    program: str
    n: int = 0
    score: float = 0.0
    valid_rate: float = 0.0
    hard_failures: int = 0
    asked_rate: float | None = None  # answer model: share of cases where it asked you instead of answering
    by_source: dict[str, float] = field(default_factory=dict)
    cost_usd: float = 0.0
    seconds: float = 0.0
    skipped: int = 0  # cases left out (train split of an active few-shot program)
    stopped: str = ""  # budget ran out
    cases: list[CaseResult] = field(default_factory=list)

    def as_dict(self, with_cases: bool = True) -> dict[str, Any]:
        d = {k: v for k, v in self.__dict__.items() if k != "cases"}
        if with_cases:
            d["cases"] = [c.__dict__ for c in self.cases]
        return d


def _example(spec: Any, case: Case) -> dspy.Example:
    gold = coerce_output(spec, case.gold)
    inputs = {f: case.inputs.get(f, "") for f in spec.input_fields}
    return dspy.Example(**inputs, **{spec.output_field: gold}).with_inputs(*spec.input_fields)


def _short(spec: Any, pred: Any) -> str:
    value = getattr(pred, spec.output_field, None)
    if value is None:
        return ""
    for attr in ("decision", "canonical_key", "value"):
        if hasattr(value, attr):
            extra = f" ({value.score})" if attr == "decision" and hasattr(value, "score") else ""
            if attr == "value" and getattr(value, "needs_user", False):
                return f"asked you (suggested: {str(value.value)[:60]})"
            return f"{str(getattr(value, attr))[:80]}{extra}"
    return str(value)[:80]


def _train_ids(ctx: UserContext, conn: sqlite3.Connection, module: str) -> set[str]:
    rows: list[ExampleRow] = ExamplesRepo(ctx, conn).list(module)
    train, _dev = split(rows, ctx.app.optimizer.dev_fraction)
    return {r.id for r in train}


def run_module_set(
    ctx: UserContext, conn: sqlite3.Connection, ts: TestSet, lm: dspy.LM, *, workers: int = WORKERS
) -> ModuleResult:
    spec = get_spec(ts.module)
    loaded = load_program(spec, ProgramsRepo(ctx, conn), lm.model)
    label = f"v{loaded.version} ({loaded.scope})" if loaded.version else "zero-shot baseline"
    res = ModuleResult(ts.module, ts.id, lm.model, label)
    cases = ts.cases
    if loaded.version and any(getattr(p, "demos", None) for p in loaded.program.predictors()):
        train = _train_ids(ctx, conn, ts.module)
        res.skipped = sum(c.id in train for c in cases)
        cases = [c for c in cases if c.id not in train]
    usage = getattr(lm, "usage", None)
    cost0 = usage.cost_usd if usage else 0.0
    t0 = time.monotonic()

    def one(case: Case) -> CaseResult:
        if res.stopped:
            return CaseResult(case.id, case.source, 0.0, False, error="not run: budget")
        ex = _example(spec, case)
        try:
            with dspy.context(lm=lm), call_tags(module=spec.name, phase="bench"):
                pred = loaded.program(**ex.inputs())
            coerce_output(spec, getattr(pred, spec.output_field))
        except BudgetExceededError as exc:
            res.stopped = str(exc)
            return CaseResult(case.id, case.source, 0.0, False, error="not run: budget")
        except Exception as exc:  # noqa: BLE001  any model or parse failure counts as an invalid output
            return CaseResult(case.id, case.source, 0.0, False, error=f"{type(exc).__name__}: {exc}"[:200])
        hard = bool(spec.hard_failure and spec.hard_failure(ex, pred))
        return CaseResult(case.id, case.source, float(spec.metric(ex, pred)), True, hard, _short(spec, pred))

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        res.cases = list(pool.map(one, cases))
    ran = [c for c in res.cases if c.error != "not run: budget"]
    res.n = len(ran)
    if ran:
        res.score = sum(c.score for c in ran) / len(ran)
        res.valid_rate = sum(c.valid for c in ran) / len(ran)
        res.hard_failures = sum(c.hard for c in ran)
        by: dict[str, list[float]] = defaultdict(list)
        for c in ran:
            by[c.source].append(c.score)
        res.by_source = {k: sum(v) / len(v) for k, v in sorted(by.items())}
        if ts.module == "answer_synthesizer":
            res.asked_rate = sum(c.got.startswith("asked you") for c in ran) / len(ran)
    res.cost_usd = (usage.cost_usd if usage else 0.0) - cost0
    res.seconds = time.monotonic() - t0
    return res
