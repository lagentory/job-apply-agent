from __future__ import annotations

from pathlib import Path

import pytest

from jobagent.config import ConfigError, load_app_settings, load_preferences, validate_user_id
from jobagent.core.user_context import load_user_context
from jobagent.llm.roles import build_lm, check_roles


def test_project_env_is_loaded(root: Path) -> None:
    ctx = load_user_context("default", root)
    assert ctx.llm.model_for("judge") == "anthropic/claude-opus-5-5"
    assert ctx.llm.model_for("teacher") == "anthropic/claude-opus-5-5"  # defaults to judge
    assert ctx.secrets.get("ANTHROPIC_API_KEY") == "test-key-project"
    assert ctx.data_dir == (root / "data").resolve()


def test_precedence_env_var_over_user_env_over_project_env(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_env = root / "data" / "users" / "alice" / ".env"
    user_env.parent.mkdir(parents=True)
    user_env.write_text("JOBAGENT_LLM_FAST=openai/gpt-x\nOPENAI_API_KEY=alice-key\n", encoding="utf-8")

    alice = load_user_context("alice", root)
    assert alice.llm.model_for("fast") == "openai/gpt-x"  # user .env beats project .env
    assert alice.llm.model_for("judge") == "anthropic/claude-opus-5-5"
    assert alice.secrets.get("OPENAI_API_KEY") == "alice-key"

    bob = load_user_context("bob", root)
    assert bob.llm.model_for("fast") == "anthropic/claude-haiku-5-5"  # alice's .env doesn't leak
    assert bob.secrets.get("OPENAI_API_KEY") is None

    monkeypatch.setenv("JOBAGENT_LLM_FAST", "gemini/g-1")
    assert load_user_context("alice", root).llm.model_for("fast") == "gemini/g-1"  # real env wins


def test_switch_provider_by_env_only(root: Path) -> None:
    """Exit criterion: the same code builds a different provider's LM when only .env changes."""
    lm = build_lm(load_user_context("default", root), "judge")
    assert lm.model == "anthropic/claude-opus-5-5"
    assert lm.kwargs["api_key"] == "test-key-project"

    (root / ".env").write_text(
        "JOBAGENT_LLM_JUDGE=openai/gpt-test\nJOBAGENT_LLM_FAST=ollama/llama-test\nOPENAI_API_KEY=k2\n",
        encoding="utf-8",
    )
    ctx = load_user_context("default", root)
    judge = build_lm(ctx, "judge")
    assert judge.model == "openai/gpt-test" and judge.kwargs["api_key"] == "k2"
    fast = build_lm(ctx, "fast")  # keyless local provider
    assert fast.model == "ollama/llama-test" and "api_key" not in fast.kwargs
    assert check_roles(ctx) == []


def test_missing_key_fails_fast(root: Path) -> None:
    (root / ".env").write_text("JOBAGENT_LLM_JUDGE=openai/x\nJOBAGENT_LLM_FAST=openai/y\n", encoding="utf-8")
    ctx = load_user_context("default", root)
    problems = check_roles(ctx)
    assert len(problems) == 3 and all("OPENAI_API_KEY" in p for p in problems)
    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        build_lm(ctx, "judge")


def test_the_app_starts_without_models_and_says_where_to_set_them(root: Path) -> None:
    (root / ".env").unlink()
    ctx = load_user_context("default", root)  # no .env at all: first setup happens on the Settings page
    assert ctx.llm.missing() == ["Main model", "Fast model"]
    assert check_roles(ctx) and "Settings" in check_roles(ctx)[0]
    with pytest.raises(ConfigError, match="Settings"):
        build_lm(ctx, "judge")


def test_model_string_must_have_provider(root: Path) -> None:
    (root / ".env").write_text("JOBAGENT_LLM_JUDGE=claude\nJOBAGENT_LLM_FAST=a/b\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="provider/model"):
        load_user_context("default", root)


@pytest.mark.parametrize("bad", ["../etc", "Alice", "", "a/b", "a" * 65, "-x"])
def test_user_id_validation(bad: str) -> None:
    with pytest.raises(ConfigError):
        validate_user_id(bad)


def test_app_settings_and_preferences(root: Path, make_user) -> None:
    app = load_app_settings(root, user_overrides={"run": {"daily_application_cap": 5}})
    assert app.run.mode == "dry_run" and app.run.daily_application_cap == 5
    assert app.pricing["anthropic/claude-opus-5-5"].input == 4.0
    ctx, _ = make_user("default")
    prefs = load_preferences(ctx.paths.preferences)
    assert prefs.targets[0].linkedin.easy_apply_only is True and prefs.never_apply_to == []
    assert prefs.fixed_answers["gender"] == "Decline to answer"


def test_build_lm_model_override_uses_that_providers_key(root, monkeypatch) -> None:
    from jobagent.core.user_context import load_user_context
    from jobagent.llm.roles import build_lm

    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test")
    ctx = load_user_context("default", root)
    lm = build_lm(ctx, "judge", model="deepseek/deepseek-v4-pro")
    assert lm.model == "deepseek/deepseek-v4-pro" and lm.kwargs["api_key"] == "ds-test"
