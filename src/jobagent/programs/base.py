"""Typed DSPy modules behind plain Python wrappers (design §6.1).

Graph nodes call `run_module(...)` and get a validated Pydantic object back. They never touch
DSPy directly, so a module's implementation can change without touching the workflow.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Generic, TypeVar

import dspy
from dspy.utils.exceptions import DSPyError
from pydantic import BaseModel, ValidationError

from jobagent.config import ConfigError, Role
from jobagent.core.untrusted import UNTRUSTED_INPUTS, neutralize
from jobagent.core.user_context import UserContext
from jobagent.llm.usage import BudgetExceededError, call_tags
from jobagent.memory.repos import ProgramsRepo

T = TypeVar("T", bound=BaseModel)

# metric(gold_example, prediction, trace=None) -> score in [0, 1]
Metric = Callable[..., float]


@dataclass(frozen=True)
class ModuleSpec:
    name: str
    role: Role
    output_field: str
    output_model: type[BaseModel]
    input_fields: tuple[str, ...]
    build: Callable[[], dspy.Module]  # the zero-shot baseline program
    metric: Metric
    description: str = ""
    # Max few-shot demos an optimizer may add. None = optimizer default; 0 = instructions only
    # (for modules whose inputs are large, e.g. the whole profile, so demos would multiply prompt size).
    max_demos: int | None = None
    # A prediction the gate must never accept on dev, whatever the score (e.g. the matcher saying "apply" on a
    # job the user marked "skip"). hard_failure(gold_example, prediction) -> True when it is one.
    hard_failure: Callable[..., bool] | None = None
    # Inputs that are the same in every call (e.g. your profile). In few-shot demos they're replaced by a short
    # pointer, so each demo doesn't repeat them: a demo then carries only the job, preferences and your decision.
    demo_shared_fields: tuple[str, ...] = ()


SHARED_NOTE = "(the same as in the request below)"


def compact_demos(spec: ModuleSpec, program: dspy.Module) -> dspy.Module:
    """Replace `spec.demo_shared_fields` in every few-shot demo with a short pointer. Safe to call twice."""
    if not spec.demo_shared_fields:
        return program
    for predictor in program.predictors():
        for demo in getattr(predictor, "demos", None) or []:
            for name in spec.demo_shared_fields:
                if name in demo:
                    demo[name] = SHARED_NOTE
    return program


REGISTRY: dict[str, ModuleSpec] = {}


def register(spec: ModuleSpec) -> ModuleSpec:
    REGISTRY[spec.name] = spec
    return spec


def get_spec(name: str) -> ModuleSpec:
    try:
        return REGISTRY[name]
    except KeyError:
        raise ConfigError(f"Unknown module {name!r}. Known: {', '.join(sorted(REGISTRY)) or 'none'}") from None


class NeedsReviewError(RuntimeError):
    """The model did not produce a valid result after a retry. The job goes to NEEDS_REVIEW."""


@dataclass
class Result(Generic[T]):
    value: T
    module: str
    model: str
    program_version: int | None  # None = zero-shot baseline
    usage: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LoadedProgram:
    program: dspy.Module
    version: int | None
    scope: str  # "user" | "shared" | "baseline"
    path: Path | None


def load_program(spec: ModuleSpec, programs: ProgramsRepo, model: str) -> LoadedProgram:
    """The active compiled program for this user and model, else a shared one, else the baseline."""
    program = spec.build()
    row = programs.active(spec.name, model)
    if row is None:
        return LoadedProgram(program, None, "baseline", None)
    program.load(row.path)
    compact_demos(spec, program)  # programs saved before compacting still carry the full inputs
    return LoadedProgram(program, row.version, row.scope, Path(row.path))


def coerce_output(spec: ModuleSpec, value: Any) -> BaseModel:
    if isinstance(value, spec.output_model):
        return value
    if isinstance(value, BaseModel):
        value = value.model_dump()
    return spec.output_model.model_validate(value)


def run_module(ctx: UserContext, conn: sqlite3.Connection, name: str, *, lm: dspy.LM, **inputs: Any) -> Result[Any]:
    """Run one module for one user: validate output, retry once, else NeedsReviewError."""
    spec = get_spec(name)
    missing = set(spec.input_fields) - set(inputs)
    if missing:
        raise ValueError(f"Module {name} is missing inputs: {', '.join(sorted(missing))}")
    # Instructions aimed at AI tools are cut out of job text before the model reads it (core.untrusted).
    inputs = {k: neutralize(v) if k in UNTRUSTED_INPUTS and isinstance(v, str) else v for k, v in inputs.items()}
    loaded = load_program(spec, ProgramsRepo(ctx, conn), lm.model)
    calls_before = getattr(getattr(lm, "usage", None), "calls", 0)
    last_error: Exception | None = None
    for attempt in range(2):
        try:
            with dspy.context(lm=lm), call_tags(module=name, attempt=attempt + 1, program=loaded.version):
                prediction = loaded.program(**inputs)
            value = coerce_output(spec, getattr(prediction, spec.output_field))
            usage = getattr(lm, "usage", None)
            return Result(
                value=value,
                module=name,
                model=lm.model,
                program_version=loaded.version,
                usage={
                    "calls": (usage.calls - calls_before) if usage else None,
                    "cost_usd_total": usage.cost_usd if usage else None,
                },
            )
        except (BudgetExceededError, ConfigError):
            raise
        except (DSPyError, ValidationError, ValueError, AttributeError, RuntimeError) as exc:
            last_error = exc
    raise NeedsReviewError(f"{name}: no valid output after retry ({last_error})")
