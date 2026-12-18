"""Role -> dspy.LM, built from the user's .env (design §6.2).

DSPy 3.5 calls providers through its built-in `lm15` engine (LiteLLM is optional), using
"provider/model" strings. Keys are passed explicitly from the user's SecretStore, so a
per-user .env works without touching process-wide environment variables.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import dspy

from jobagent.config import ROLES, ConfigError, Role
from jobagent.core.user_context import UserContext
from jobagent.llm.usage import CallLog, MeteredLM

# provider prefix -> env var holding its key. Providers missing here are passed through
# unchanged and resolve credentials themselves.
PROVIDER_KEY_VARS: dict[str, tuple[str, ...]] = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "google": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "groq": ("GROQ_API_KEY",),
    "openrouter": ("OPENROUTER_API_KEY",),
    "xai": ("XAI_API_KEY",),
    "deepseek": ("DEEPSEEK_API_KEY",),
    "together": ("TOGETHER_API_KEY",),
    "fireworks": ("FIREWORKS_API_KEY",),
}
KEYLESS_PROVIDERS = frozenset({"ollama", "vllm", "sglang", "lmstudio"})


def provider_of(model: str) -> str:
    return model.split("/", 1)[0].lower()


def api_key_for(ctx: UserContext, model: str) -> str | None:
    for var in PROVIDER_KEY_VARS.get(provider_of(model), ()):
        if value := ctx.secrets.get(var):
            return value
    return None


def check_roles(ctx: UserContext) -> list[str]:
    """Problems that would stop an LLM call. Empty list = every role is usable."""
    if missing := ctx.llm.missing():
        return [f"{', '.join(missing)} not set (Settings → Models and keys, or .env)"]
    problems: list[str] = []
    for role in ROLES:
        model = ctx.llm.model_for(role)
        provider = provider_of(model)
        if provider in KEYLESS_PROVIDERS:
            continue
        if provider in PROVIDER_KEY_VARS and api_key_for(ctx, model) is None:
            names = " or ".join(PROVIDER_KEY_VARS[provider])
            problems.append(f"role '{role}' uses {model}, but {names} is not set (Settings → Models and keys, or .env)")
    return problems


def build_lm(
    ctx: UserContext, role: Role, *, budget_usd: float | None = None, model: str | None = None, **kwargs: Any
) -> MeteredLM:
    """A metered dspy.LM for one role of one user. Fails fast if its key is missing.

    `model` overrides the role's model (e.g. to evaluate another provider); the key is looked up for it."""
    model = model or ctx.llm.model_for(role)
    provider = provider_of(model)
    key = api_key_for(ctx, model)
    if provider in PROVIDER_KEY_VARS and key is None:
        names = " or ".join(PROVIDER_KEY_VARS[provider])
        raise ConfigError(f"Role '{role}' uses {model}, but {names} is not set. Add it on Settings → Models and keys.")
    if key is not None:
        kwargs["api_key"] = key
    return MeteredLM(
        model, pricing=ctx.app.pricing, budget_usd=budget_usd, call_log=call_log_for(ctx), role=role, **kwargs
    )


def call_log_path(ctx: UserContext) -> Path:
    return ctx.paths.root / "logs" / "llm_calls.jsonl"


def call_log_for(ctx: UserContext) -> CallLog:
    return CallLog(call_log_path(ctx), ctx.user_id)


def configure_default(ctx: UserContext, role: Role = "judge") -> dspy.LM:
    lm = build_lm(ctx, role)
    dspy.configure(lm=lm)
    return lm
