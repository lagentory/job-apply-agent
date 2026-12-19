"""Token and cost accounting, a hard budget cap (design §6.6), and a per-call log (doc 16 §6).

Every provider call (and every DSPy cache hit) is written as one JSON line to
data/users/<id>/logs/llm_calls.jsonl with its tags (command, run, module, phase), tokens
(input, cached, output, reasoning), cost and duration. Never prompt or answer text.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import dspy

from jobagent.config import Price
from jobagent.observability import telemetry


class BudgetExceededError(RuntimeError):
    pass


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float = 0.0
    unpriced_calls: int = 0  # calls with no provider cost and no price-table entry
    cache_hits: int = 0  # answered from DSPy's local cache: no provider call, no cost
    reasoning_tokens: int = 0  # part of output_tokens: hidden "thinking", billed at the output rate
    by_model: dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_tokens": self.cached_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "unpriced_calls": self.unpriced_calls,
            "cache_hits": self.cache_hits,
            "by_model": {k: round(v, 6) for k, v in self.by_model.items()},
        }


def _cached_tokens(usage: dict[str, Any]) -> int:
    details = usage.get("prompt_tokens_details") or {}
    return int((details.get("cached_tokens") if isinstance(details, dict) else 0) or usage.get("cached_tokens") or 0)


def _reasoning_tokens(usage: dict[str, Any]) -> int:
    details = usage.get("completion_tokens_details") or {}
    return int((details.get("reasoning_tokens") if isinstance(details, dict) else 0) or 0)


# ------------------------------------------------------------------ tags

# Process-wide tags (the CLI command, the current run); call_tags() adds per-call ones on top.
# Per-call tags travel in dspy.context, which DSPy copies into its worker threads.
_DEFAULT_TAGS: dict[str, Any] = {}
_TAGS_KEY = "jobagent_tags"


def set_default_tags(**tags: Any) -> None:
    """Tags for every later call in this process (None removes a tag)."""
    for k, v in tags.items():
        if v is None:
            _DEFAULT_TAGS.pop(k, None)
        else:
            _DEFAULT_TAGS[k] = v


@contextlib.contextmanager
def call_tags(**tags: Any) -> Iterator[None]:
    """Tag the model calls made inside this block, e.g. call_tags(module="matcher", phase="run")."""
    merged = {**(dspy.settings.get(_TAGS_KEY) or {}), **{k: v for k, v in tags.items() if v is not None}}
    with dspy.context(**{_TAGS_KEY: merged}):
        yield


def current_tags() -> dict[str, Any]:
    return {**_DEFAULT_TAGS, **(dspy.settings.get(_TAGS_KEY) or {})}


class CallLog:
    """Append-only JSON-lines log of model calls for one user. Thread-safe."""

    def __init__(self, path: Path, user_id: str):
        self.path, self.user_id = path, user_id
        self._lock = threading.Lock()

    def write(self, record: dict[str, Any]) -> None:
        line = json.dumps({"user_id": self.user_id, **record}, default=str)
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")


# path -> (bytes parsed so far, records). The call log is only ever appended to, so a page load parses only the
# lines added since the last read instead of the whole file (it holds every model call ever made).
_CALLS: dict[str, tuple[int, list[dict[str, Any]]]] = {}
_CALLS_LOCK = threading.Lock()


def read_calls(path: Path) -> list[dict[str, Any]]:
    """Every record in the call log, oldest first (callers get their own copies)."""
    try:
        size = path.stat().st_size
    except OSError:
        return []
    key = str(path.resolve())
    with _CALLS_LOCK:
        done, records = _CALLS.get(key, (0, []))
        if size < done:  # replaced or cut short: start again
            done, records = 0, []
        if size > done:
            with path.open("rb") as f:
                f.seek(done)
                chunk = f.read(size - done)
            end = chunk.rfind(b"\n") + 1  # a line still being written waits for the next read
            records = records + [
                r for line in chunk[:end].decode("utf-8", errors="replace").splitlines() if (r := _parse(line))
            ]
            done += end
            _CALLS[key] = (done, records)
        return [dict(r) for r in records]


def _parse(line: str) -> dict[str, Any] | None:
    with contextlib.suppress(json.JSONDecodeError):
        r = json.loads(line)
        return r if isinstance(r, dict) else None
    return None


def _prompt_chars(entry: dict[str, Any]) -> int:
    total = 0
    for m in entry.get("messages") or []:
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, str):
            total += len(content)
        elif isinstance(content, list):
            total += sum(len(str(part.get("text", ""))) for part in content if isinstance(part, dict))
    return total


def is_cache_hit(entry: dict[str, Any]) -> bool:
    return not entry.get("usage")


def cost_of(entry: dict[str, Any], pricing: dict[str, Price]) -> tuple[float, bool]:
    """Cost of one DSPy history entry: provider-reported cost, else our price table.

    Returns (cost, priced). priced=False means neither source knew the price.
    A DSPy cache hit has empty usage but carries the original call's cost: it costs nothing now.
    """
    if is_cache_hit(entry):
        return 0.0, True
    if entry.get("cost") is not None:
        return float(entry["cost"]), True
    usage = entry.get("usage") or {}
    price = pricing.get(str(entry.get("model")))
    if price is None:
        return 0.0, not (usage.get("prompt_tokens") or usage.get("completion_tokens"))
    cached = _cached_tokens(usage)
    prompt = int(usage.get("prompt_tokens") or 0)
    fresh = max(prompt - cached, 0)
    cached_rate = price.cache_read if price.cache_read is not None else price.input
    cost = fresh * price.input + cached * cached_rate + int(usage.get("completion_tokens") or 0) * price.output
    return cost / 1_000_000, True


class MeteredLM(dspy.LM):
    """dspy.LM that totals usage and cost per instance and refuses calls past a budget."""

    def __init__(
        self,
        model: str,
        *,
        pricing: dict[str, Price] | None = None,
        budget_usd: float | None = None,
        call_log: CallLog | None = None,
        role: str | None = None,
        **kwargs: Any,
    ):
        super().__init__(model, **kwargs)
        self.pricing = pricing or {}
        self.budget_usd = budget_usd
        self.usage = Usage()
        self._lock = threading.Lock()
        self.call_log = call_log
        self.role = role
        self._started = threading.local()

    # DSPy copies LMs (e.g. per-thread during optimization); keep sharing one meter and log.
    def copy(self, **kwargs: Any) -> MeteredLM:
        new = super().copy(**kwargs)
        new.pricing, new.budget_usd, new.usage, new._lock = self.pricing, self.budget_usd, self.usage, self._lock
        new.call_log, new.role, new._started = self.call_log, self.role, threading.local()
        return new

    def _check_budget(self) -> None:
        if self.budget_usd is not None and self.usage.cost_usd >= self.budget_usd:
            raise BudgetExceededError(
                f"LLM budget of ${self.budget_usd:.2f} reached (spent ${self.usage.cost_usd:.4f})."
            )

    def update_history(self, entry: dict[str, Any]) -> None:
        """DSPy calls this exactly once per finished call (cache hits included), on the calling thread.

        Counting here instead of diffing self.history keeps parallel calls (optimizer threads) from
        being counted twice or missed."""
        super().update_history(entry)
        self.record(entry)

    def record(self, entry: dict[str, Any]) -> None:
        cost, priced = cost_of(entry, self.pricing)
        u = entry.get("usage") or {}
        hit = is_cache_hit(entry)
        inp, out = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
        cached, reasoning = _cached_tokens(u), _reasoning_tokens(u)
        with self._lock:
            if hit:
                self.usage.cache_hits += 1
            else:
                self.usage.calls += 1
                self.usage.input_tokens += inp
                self.usage.output_tokens += out
                self.usage.cached_tokens += cached
                self.usage.reasoning_tokens += reasoning
                self.usage.cost_usd += cost
                self.usage.unpriced_calls += 0 if priced else 1
                key = str(entry.get("model"))
                self.usage.by_model[key] = self.usage.by_model.get(key, 0.0) + cost
        started = getattr(self._started, "t", None)
        rec = {
            "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
            **current_tags(),
            "role": self.role,
            "model": entry.get("model"),
            "cache_hit": hit,
            "input_tokens": inp,
            "cached_tokens": cached,
            "output_tokens": out,
            "reasoning_tokens": reasoning,
            "cost_usd": round(cost, 6),
            "priced": priced,
            "duration_ms": round((time.perf_counter() - started) * 1000) if started else None,
            "messages": len(entry.get("messages") or []),
            "prompt_chars": _prompt_chars(entry),
            "kwargs": {k: v for k, v in (entry.get("kwargs") or {}).items() if k in _LOGGED_KWARGS},
        }
        if self.call_log is not None:
            self.call_log.write(rec)
        telemetry.llm_call({"user_id": self.call_log.user_id if self.call_log else None, **rec})

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self._check_budget()
        self._started.t = time.perf_counter()
        return super().__call__(*args, **kwargs)

    async def acall(self, *args: Any, **kwargs: Any) -> Any:
        self._check_budget()
        self._started.t = time.perf_counter()
        return await super().acall(*args, **kwargs)


_LOGGED_KWARGS = ("temperature", "max_tokens", "max_completion_tokens", "reasoning_effort", "n", "rollout_id")
