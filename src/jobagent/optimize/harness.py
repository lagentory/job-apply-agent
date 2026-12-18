"""Prompt optimization from day 1 (design §6.3).

Flow: examples -> train/dev split -> baseline dev score -> optimizer (chosen by data size)
-> candidate dev score -> gate -> save (always) and activate (only if it passes the gate).
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

import dspy

from jobagent.config import ConfigError
from jobagent.core.ids import model_slug
from jobagent.core.user_context import UserContext
from jobagent.llm.roles import build_lm
from jobagent.llm.usage import BudgetExceededError, MeteredLM, call_tags
from jobagent.memory.repos import ExampleRow, ExamplesRepo, ProgramsRepo, RunsRepo, stable_hash
from jobagent.programs.base import ModuleSpec, coerce_output, compact_demos, get_spec, load_program

OptimizerName = Literal["labeled_fewshot", "bootstrap_fewshot", "miprov2", "gepa"]

# Gate thresholds (design §6.3 "Safety gate").
MIN_IMPROVEMENT = 1e-9  # candidate must be strictly better than the current program
MIN_SCHEMA_VALID_RATE = 0.95  # share of dev predictions that parse into the output model


# --------------------------------------------------------------------- data


def split(rows: list[ExampleRow], dev_fraction: float) -> tuple[list[ExampleRow], list[ExampleRow]]:
    """Deterministic split: pinned rows keep their split, the rest go by a stable hash of their id.

    With 2+ examples, dev always gets at least one and train keeps at least one.
    """
    pinned_train = [r for r in rows if r.split == "train"]
    pinned_dev = [r for r in rows if r.split == "dev"]
    free = sorted((r for r in rows if r.split is None), key=lambda r: stable_hash(r.id))
    n_dev_target = max(math.ceil(len(rows) * dev_fraction) - len(pinned_dev), 0)
    if len(rows) >= 2 and not pinned_dev:
        n_dev_target = max(n_dev_target, 1)
    n_dev_target = min(n_dev_target, max(len(free) - (0 if pinned_train else 1), 0))
    return pinned_train + free[n_dev_target:], pinned_dev + free[:n_dev_target]


def to_examples(spec: ModuleSpec, rows: list[ExampleRow]) -> list[dspy.Example]:
    out = []
    for r in rows:
        gold = coerce_output(spec, r.gold)
        inputs = {f: r.inputs.get(f, "") for f in spec.input_fields}  # inputs added later default to empty
        out.append(dspy.Example(**inputs, **{spec.output_field: gold}).with_inputs(*spec.input_fields))
    return out


def choose_optimizer(n_train: int, *, demos_allowed: bool = True) -> OptimizerName | None:
    """Optimizer ladder by number of training examples. None = keep the zero-shot baseline.

    Without demos, only instruction search helps, so MIPROv2 (instructions only) is used at any size."""
    if n_train == 0:
        return None
    if not demos_allowed:
        return "miprov2"
    if n_train < 5:
        return "labeled_fewshot"
    if n_train < 20:
        return "bootstrap_fewshot"
    return "miprov2"


# --------------------------------------------------------------- evaluation


@dataclass
class EvalResult:
    score: float  # mean metric over dev, 0..1
    schema_valid_rate: float  # share of predictions that parsed into the output model
    n: int
    errors: list[str] = field(default_factory=list)
    hard_failures: int = 0  # predictions the spec marks as never acceptable (ModuleSpec.hard_failure)


def evaluate(
    spec: ModuleSpec, program: dspy.Module, devset: list[dspy.Example], lm: dspy.LM, phase: str = "eval"
) -> EvalResult:
    if not devset:
        return EvalResult(0.0, 0.0, 0)
    total, valid, errors, hard = 0.0, 0, [], 0
    for ex in devset:
        try:
            with dspy.context(lm=lm), call_tags(module=spec.name, phase=phase):
                pred = program(**ex.inputs())
            coerce_output(spec, getattr(pred, spec.output_field))
            valid += 1
            total += float(spec.metric(ex, pred))
            if spec.hard_failure is not None and spec.hard_failure(ex, pred):
                hard += 1
        except BudgetExceededError:
            raise
        except Exception as exc:  # a failed prediction scores 0 and counts as invalid
            errors.append(f"{type(exc).__name__}: {exc}"[:200])
    return EvalResult(total / len(devset), valid / len(devset), len(devset), errors, hard)


def gate(candidate: EvalResult, baseline: EvalResult, budget_exceeded: bool) -> tuple[bool, str]:
    if budget_exceeded:
        return False, "budget exceeded during optimization"
    if candidate.n == 0:
        return False, "no dev examples to compare on (add more examples)"
    if candidate.schema_valid_rate < MIN_SCHEMA_VALID_RATE:
        return False, f"schema-valid rate {candidate.schema_valid_rate:.0%} is below {MIN_SCHEMA_VALID_RATE:.0%}"
    if candidate.hard_failures:
        return False, f"{candidate.hard_failures} hard failure(s) on dev (never allowed)"
    if candidate.score <= baseline.score + MIN_IMPROVEMENT:
        return False, f"dev score {candidate.score:.3f} does not beat current {baseline.score:.3f}"
    return True, f"dev score {candidate.score:.3f} beats current {baseline.score:.3f}"


# ------------------------------------------------------------- optimization


def _gepa_metric(spec: ModuleSpec) -> Callable[..., float]:
    def metric(gold: Any, pred: Any, trace: Any = None, pred_name: Any = None, pred_trace: Any = None) -> float:
        return float(spec.metric(gold, pred, trace))

    return metric


def _check_optimizer_installed(name: OptimizerName | None) -> None:
    if name == "miprov2":
        try:
            import optuna  # noqa: F401
        except ImportError:
            raise ConfigError("MIPROv2 needs the 'optuna' package: run `uv sync`.") from None


def compile_program(
    spec: ModuleSpec, name: OptimizerName, trainset: list[dspy.Example], task_lm: dspy.LM, teacher_lm: dspy.LM
) -> dspy.Module:
    student = spec.build()
    with dspy.context(lm=task_lm), call_tags(module=spec.name, phase=f"optimize:{name}"):
        cap = 8 if spec.max_demos is None else spec.max_demos
        if name == "labeled_fewshot":
            k = min(len(trainset), cap)
            return compact_demos(spec, dspy.LabeledFewShot(k=k).compile(student, trainset=trainset))
        if name == "bootstrap_fewshot":
            opt = dspy.BootstrapFewShot(
                metric=spec.metric,
                max_bootstrapped_demos=min(4, cap),
                max_labeled_demos=cap,
                teacher_settings={"lm": teacher_lm},
            )
            return compact_demos(spec, opt.compile(student, trainset=trainset))
        if name == "miprov2":
            demo_kwargs = {}
            if spec.max_demos is not None:
                demo_kwargs = {"max_bootstrapped_demos": spec.max_demos, "max_labeled_demos": spec.max_demos}
            opt = dspy.MIPROv2(
                metric=spec.metric, prompt_model=teacher_lm, task_model=task_lm, auto="light", num_threads=1
            )
            return opt.compile(student, trainset=trainset, requires_permission_to_run=False, **demo_kwargs)
        if name == "gepa":
            opt = dspy.GEPA(metric=_gepa_metric(spec), auto="light", reflection_lm=teacher_lm, num_threads=1)
            return opt.compile(student, trainset=trainset)
    raise ConfigError(f"Unknown optimizer {name!r}")


@dataclass
class OptimizeReport:
    module: str
    model: str
    n_train: int
    n_dev: int
    optimizer: str | None
    baseline: EvalResult
    candidate: EvalResult | None
    activated: bool
    reason: str
    program_id: str | None = None
    version: int | None = None
    path: str | None = None
    cost_usd: float = 0.0
    run_id: str | None = None


def optimize(
    ctx: UserContext,
    conn: sqlite3.Connection,
    module: str,
    *,
    optimizer: OptimizerName | None = None,
    task_lm: MeteredLM | None = None,
    teacher_lm: MeteredLM | None = None,
) -> OptimizeReport:
    """Optimize one module for this user and the role's configured model.

    LMs can be injected (tests); otherwise they are built from .env with a shared budget cap.
    """
    spec = get_spec(module)
    budget = ctx.llm.optimizer_max_budget_usd
    task_lm = task_lm or build_lm(ctx, spec.role, budget_usd=budget)
    teacher_lm = teacher_lm or build_lm(ctx, "teacher", budget_usd=budget)
    # One budget for the whole run: both LMs charge the same meter.
    teacher_lm.usage, teacher_lm._lock, teacher_lm.budget_usd = task_lm.usage, task_lm._lock, task_lm.budget_usd

    programs = ProgramsRepo(ctx, conn)
    rows = ExamplesRepo(ctx, conn).list(module)
    train_rows, dev_rows = split(rows, ctx.app.optimizer.dev_fraction)
    trainset, devset = to_examples(spec, train_rows), to_examples(spec, dev_rows)
    name = optimizer or choose_optimizer(len(trainset), demos_allowed=spec.max_demos != 0)
    _check_optimizer_installed(name)  # fail before any paid call
    runs = RunsRepo(ctx, conn)
    run_id = runs.start(f"optimize:{module}")

    report = OptimizeReport(
        module, task_lm.model, len(trainset), len(devset), name, EvalResult(0.0, 0.0, 0), None, False, "", run_id=run_id
    )
    status = "failed"
    try:
        try:
            current = load_program(spec, programs, task_lm.model)
            report.baseline = evaluate(spec, current.program, devset, task_lm, "eval:baseline")
            if name is None:
                report.reason = "no training examples yet; keeping the zero-shot baseline"
                status = "skipped"
                return report
            candidate = compile_program(spec, name, trainset, task_lm, teacher_lm)
            report.candidate = evaluate(spec, candidate, devset, task_lm, "eval:candidate")
        except BudgetExceededError as exc:
            report.reason = f"{exc} Nothing was activated."
            status = "budget_exceeded"
            return report

        ok, reason = gate(report.candidate, report.baseline, budget_exceeded=False)
        version = programs.next_version(module, task_lm.model)
        path = ctx.paths.compiled / module / model_slug(task_lm.model) / f"v{version}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        candidate.save(str(path))
        report.program_id = programs.add(
            module=module,
            model=task_lm.model,
            version=version,
            path=path,
            optimizer=name,
            dev_score=report.candidate.score,
            baseline_dev_score=report.baseline.score,
            cost_usd=task_lm.usage.cost_usd,
            activate=ok,
        )
        report.activated, report.reason, report.version, report.path = ok, reason, version, str(path)
        status = "activated" if ok else "rejected"
        return report
    finally:
        report.cost_usd = task_lm.usage.cost_usd
        runs.finish(
            run_id,
            status,
            report.cost_usd,
            {
                "module": module,
                "optimizer": name,
                "n_train": report.n_train,
                "n_dev": report.n_dev,
                "baseline": report.baseline.score,
                "candidate": report.candidate.score if report.candidate else None,
                "reason": report.reason,
                "usage": task_lm.usage.as_dict(),
            },
        )
        from jobagent.observability import mlflow_log

        mlflow_log.log_optimize(ctx, report, status)  # no-op unless [mlflow] is on


def eval_active(
    ctx: UserContext, conn: sqlite3.Connection, module: str, lm: dspy.LM, *, all_examples: bool = False
) -> tuple[EvalResult, str]:
    """Score the program currently used for `lm.model` on this user's dev split (or every example).

    `all_examples` is fair only for a zero-shot program (no demos chosen from the train split)."""
    spec = get_spec(module)
    rows = ExamplesRepo(ctx, conn).list(module)
    _, dev_rows = split(rows, ctx.app.optimizer.dev_fraction)
    if all_examples:
        dev_rows = rows
    loaded = load_program(spec, ProgramsRepo(ctx, conn), lm.model)
    label = f"v{loaded.version} ({loaded.scope})" if loaded.version else "zero-shot baseline"
    return evaluate(spec, loaded.program, to_examples(spec, dev_rows), lm), label
