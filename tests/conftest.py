from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from dspy.utils import DummyLM

import jobagent.programs  # noqa: F401  (registers modules)
from jobagent.core.user_context import UserContext, create_user_files, load_user_context
from jobagent.llm.usage import Usage
from jobagent.memory.db import connect
from jobagent.memory.repos import UsersRepo

ENV_VARS = [
    "JOBAGENT_LLM_JUDGE",
    "JOBAGENT_LLM_FAST",
    "JOBAGENT_LLM_TEACHER",
    "JOBAGENT_DATA_DIR",
    "JOBAGENT_OPTIMIZER_MAX_BUDGET_USD",
    "JOBAGENT_EMBEDDINGS",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ENV_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A throwaway project root with a .env (the settings and preferences templates ship with the code)."""
    (tmp_path / ".env").write_text(
        "JOBAGENT_LLM_JUDGE=anthropic/claude-opus-5-5\n"
        "JOBAGENT_LLM_FAST=anthropic/claude-haiku-5-5\n"
        "ANTHROPIC_API_KEY=test-key-project\n",
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def make_user(root: Path) -> Callable[[str], tuple[UserContext, object]]:
    conns = []

    def _make(user_id: str):
        ctx = load_user_context(user_id, root)
        conn = connect(ctx.db_path)
        conns.append(conn)
        UsersRepo(conn).ensure(user_id)
        create_user_files(ctx, root)
        return ctx, conn

    yield _make
    for c in conns:
        c.close()


def metered_dummy(answers, **kwargs) -> DummyLM:
    """DummyLM with the attributes the harness reads from a MeteredLM."""
    lm = DummyLM(answers, **kwargs)
    lm.usage = Usage()
    lm._lock = threading.Lock()
    lm.budget_usd = None
    return lm


def category_answers(mapping: dict[str, str]) -> dict[str, dict[str, str]]:
    """DummyLM dict mode: question text -> output fields."""
    return {q: {"result": json.dumps({"category": c})} for q, c in mapping.items()}
