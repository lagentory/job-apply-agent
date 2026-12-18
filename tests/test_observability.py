"""Per-call model log and the `usage` report: every call is logged once with its tags, tokens and cost."""

from __future__ import annotations

from datetime import UTC, datetime

import dspy
from dspy.utils.parallelizer import ParallelExecutor

from jobagent.config import Price
from jobagent.llm import report
from jobagent.llm.roles import build_lm, call_log_path
from jobagent.llm.usage import CallLog, MeteredLM, call_tags, read_calls, set_default_tags
from jobagent.memory.repos import RunsRepo


def _entry(inp=1000, out=200, reasoning=150, cached=0, cost=0.01, model="openai/gpt-5.5"):
    return {
        "model": model,
        "cost": cost,
        "messages": [{"role": "system", "content": "x" * 40}, {"role": "user", "content": "y" * 60}],
        "kwargs": {"temperature": 1.0, "max_tokens": 16000, "api_key": "secret"},
        "usage": {
            "prompt_tokens": inp,
            "completion_tokens": out,
            "prompt_tokens_details": {"cached_tokens": cached},
            "completion_tokens_details": {"reasoning_tokens": reasoning},
        },
    }


def test_each_call_is_logged_once_with_tags_and_no_text(tmp_path):
    log = CallLog(tmp_path / "calls.jsonl", "alice")
    lm = MeteredLM("openai/gpt-5.5", pricing={"openai/gpt-5.5": Price(input=5, output=30)}, call_log=log, role="judge")
    set_default_tags(command="match", run_id="r1")
    try:
        with call_tags(module="matcher", attempt=1):
            lm.update_history(_entry())  # what DSPy calls once per finished call
            with call_tags(attempt=2):
                lm.update_history(_entry(cached=800))
        lm.update_history({"model": "openai/gpt-5.5", "cost": 0.01, "usage": {}})  # DSPy cache hit
    finally:
        set_default_tags(command=None, run_id=None)
    calls = read_calls(log.path)
    assert len(calls) == 3 and len(lm.history) == 3
    a, b, hit = calls
    assert (a["user_id"], a["command"], a["run_id"], a["module"], a["attempt"], a["role"]) == (
        "alice",
        "match",
        "r1",
        "matcher",
        1,
        "judge",
    )
    assert b["attempt"] == 2 and b["cached_tokens"] == 800 and a["reasoning_tokens"] == 150
    assert a["prompt_chars"] == 100 and a["messages"] == 2
    assert "api_key" not in a["kwargs"] and a["kwargs"]["max_tokens"] == 16000
    assert "xxxx" not in log.path.read_text(encoding="utf-8")  # no prompt text
    assert hit["cache_hit"] and hit["cost_usd"] == 0 and "module" not in hit
    assert lm.usage.calls == 2 and lm.usage.cache_hits == 1 and lm.usage.reasoning_tokens == 300
    assert abs(lm.usage.cost_usd - 0.02) < 1e-9


def test_tags_reach_dspy_worker_threads_and_copies(tmp_path):
    log = CallLog(tmp_path / "calls.jsonl", "alice")
    lm = MeteredLM("openai/gpt-5.5", call_log=log)
    clone = lm.copy(temperature=0.5)
    with call_tags(module="answer_synthesizer", phase="optimize:miprov2"):
        ParallelExecutor(num_threads=4, disable_progress_bar=True).execute(
            lambda i: (clone if i % 2 else lm).update_history(_entry()), list(range(8))
        )
    calls = read_calls(log.path)
    assert len(calls) == 8 and {c["phase"] for c in calls} == {"optimize:miprov2"}
    assert lm.usage.calls == 8 and clone.usage is lm.usage


def test_build_lm_logs_to_the_user_folder_and_runs_tag_calls(make_user):
    ctx, conn = make_user("alice")
    lm = build_lm(ctx, "fast")
    assert lm.call_log.path == call_log_path(ctx) and lm.role == "fast"
    assert call_log_path(ctx).is_relative_to(ctx.paths.root)
    runs = RunsRepo(ctx, conn)
    run_id = runs.start("match")
    lm.update_history(_entry())
    runs.finish(run_id, "done", 0.01)
    lm.update_history(_entry())
    first, second = read_calls(call_log_path(ctx))
    assert first["run_id"] == run_id and first["run_kind"] == "match" and "run_id" not in second


def _calls():
    base = {"ts": "2026-12-07T18:00:00+00:00", "model": "openai/gpt-5.5", "cache_hit": False, "priced": True}
    return [
        base
        | {
            "module": "answer_synthesizer",
            "phase": "optimize:miprov2",
            "input_tokens": 5000,
            "cached_tokens": 4000,
            "output_tokens": 3000,
            "reasoning_tokens": 2500,
            "cost_usd": 0.10,
            "attempt": 1,
        },
        base
        | {
            "module": "answer_synthesizer",
            "phase": "optimize:miprov2",
            "input_tokens": 5000,
            "output_tokens": 3000,
            "reasoning_tokens": 2500,
            "cost_usd": 0.10,
            "attempt": 1,
        },
        base
        | {
            "ts": "2026-12-08T09:00:00+00:00",
            "module": "matcher",
            "input_tokens": 3000,
            "output_tokens": 800,
            "reasoning_tokens": 500,
            "cost_usd": 0.04,
            "attempt": 2,
            "run_id": "r9",
        },
        base | {"module": "matcher", "cache_hit": True, "cost_usd": 0},
    ]


def test_report_groups_filters_and_explains():
    calls = _calls()
    groups = report.group(calls, "module")
    assert [g.key for g in groups] == ["answer_synthesizer", "matcher"]
    assert groups[0].calls == 2 and groups[0].cost_usd == 0.2 and groups[1].cache_hits == 1
    assert report.total(calls).reasoning_tokens == 5500
    assert [g.key for g in report.group(calls, "day")] == ["2026-12-07", "2026-12-08"]
    assert len(report.select(calls, run_id="r9")) == 1
    since = report.parse_since("12h", now=datetime(2026, 12, 8, 12, tzinfo=UTC))
    assert len(report.select(calls, since=since)) == 1
    text = "\n".join(report.findings(calls))
    assert "Optimization/evaluation: $0.20" in text
    assert "Reasoning tokens on openai/gpt-5.5" in text
    assert "Retries after an invalid answer: 1 calls" in text
    assert "Most expensive module: answer_synthesizer" in text
    assert report.findings([]) == []


def test_dspy_calls_update_history_on_the_lm():
    """The hook MeteredLM relies on: DSPy's finalize() calls lm.update_history(entry) once per call."""
    import inspect

    from dspy.clients import execution

    assert "lm.update_history(entry)" in inspect.getsource(execution.finalize)
    assert issubclass(MeteredLM, dspy.LM)
