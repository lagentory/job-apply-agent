from __future__ import annotations

import json

import pytest

from jobagent.config import Price
from jobagent.core.interfaces import Question
from jobagent.core.pilot import InlineScheduler, RunAlreadyActiveError, TerminalChannel
from jobagent.llm.embeddings import HashEmbedder
from jobagent.llm.usage import BudgetExceededError, MeteredLM, cost_of
from jobagent.programs.base import NeedsReviewError, run_module
from jobagent.programs.toy import QuestionCategory
from tests.conftest import category_answers, metered_dummy


def test_run_module_returns_validated_pydantic(make_user) -> None:
    ctx, conn = make_user("alice")
    lm = metered_dummy(category_answers({"relocate": "preference"}))
    res = run_module(ctx, conn, "toy_question_category", lm=lm, question="Are you willing to relocate?")
    assert isinstance(res.value, QuestionCategory) and res.value.category == "preference"
    assert res.program_version is None  # zero-shot baseline


def test_invalid_output_retries_then_needs_review(make_user) -> None:
    ctx, conn = make_user("alice")
    bad = {"result": json.dumps({"category": "not-a-category"})}
    lm = metered_dummy([bad, bad])
    with pytest.raises(NeedsReviewError):
        run_module(ctx, conn, "toy_question_category", lm=lm, question="Q?")


def test_missing_input_is_rejected(make_user) -> None:
    ctx, conn = make_user("alice")
    with pytest.raises(ValueError, match="question"):
        run_module(ctx, conn, "toy_question_category", lm=metered_dummy([]))


def test_cost_prefers_provider_cost_then_price_table() -> None:
    pricing = {"p/m": Price(input=4.0, output=20.0, cache_read=0.2)}
    assert cost_of({"cost": 0.5, "model": "p/m", "usage": {"prompt_tokens": 3}}, pricing) == (0.5, True)
    entry = {
        "cost": None,
        "model": "p/m",
        "usage": {
            "prompt_tokens": 1_000_000,
            "completion_tokens": 100_000,
            "prompt_tokens_details": {"cached_tokens": 500_000},
        },
    }
    cost, priced = cost_of(entry, pricing)
    assert priced and cost == pytest.approx(500_000 * 4 / 1e6 + 500_000 * 0.2 / 1e6 + 100_000 * 20 / 1e6)
    assert cost_of({"cost": None, "model": "x/y", "usage": {"prompt_tokens": 5}}, pricing) == (0.0, False)


def test_budget_cap_refuses_calls() -> None:
    lm = MeteredLM("anthropic/claude-haiku-5-5", budget_usd=0.0, api_key="unused")
    with pytest.raises(BudgetExceededError):
        lm("hello")
    assert lm.usage.calls == 0  # refused before any request was sent


def test_metered_copy_shares_the_meter() -> None:
    lm = MeteredLM("anthropic/claude-haiku-5-5", budget_usd=1.0, api_key="unused")
    clone = lm.copy(temperature=0.5)
    assert clone.usage is lm.usage and clone.budget_usd == 1.0


def test_terminal_channel_and_scheduler() -> None:
    printed: list[str] = []
    ch = TerminalChannel(input_fn=lambda _: "  yes ", print_fn=printed.append)
    assert ch.ask(Question("Relocate?", job_id="j1", options=("Yes", "No"), best_guess="Yes")) == "yes"
    assert "Relocate?" in printed[0] and "j1" in printed[0]
    assert TerminalChannel(input_fn=lambda _: "", print_fn=printed.append).ask(Question("x")) is None

    sched = InlineScheduler()
    with pytest.raises(RunAlreadyActiveError):
        sched.submit("alice", "outer", lambda: sched.submit("alice", "inner", lambda: 1))
    assert sched.submit("alice", "a", lambda: sched.submit("bob", "b", lambda: 42)) == 42


def test_hash_embedder_is_normalized_and_deterministic() -> None:
    e = HashEmbedder(32)
    v1, v2 = e.embed(["Work authorization?", "work AUTHORIZATION"])
    assert v1 == v2 and abs(sum(x * x for x in v1) - 1) < 1e-9


def test_cache_hits_are_free_and_counted() -> None:
    from jobagent.config import Price
    from jobagent.llm.usage import MeteredLM, cost_of

    pricing = {"p/m": Price(input=1.0, output=1.0)}
    paid = {"model": "p/m", "cost": 0.5, "usage": {"prompt_tokens": 10, "completion_tokens": 5}}
    cached = {"model": "p/m", "cost": 0.5, "usage": {}}  # DSPy cache hit: original cost copied, no usage
    assert cost_of(paid, pricing) == (0.5, True)
    assert cost_of(cached, pricing) == (0.0, True)

    lm = MeteredLM("p/m", pricing=pricing)
    lm.record(paid)
    lm.record(cached)
    assert lm.usage.calls == 1 and lm.usage.cache_hits == 1 and lm.usage.cost_usd == 0.5
