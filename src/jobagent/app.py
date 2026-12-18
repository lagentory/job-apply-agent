"""Wiring: one place that turns a user id into a context, a DB connection and pilot services."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import jobagent.programs  # noqa: F401  (registers modules)
from jobagent.config import PROJECT_ROOT, ConfigError
from jobagent.core.pilot import InlineScheduler, LocalBrowserSessionProvider, TerminalChannel
from jobagent.core.user_context import UserContext, load_user_context
from jobagent.memory.db import connect
from jobagent.memory.repos import UsersRepo


@dataclass
class Services:
    ctx: UserContext
    conn: sqlite3.Connection
    channel: TerminalChannel
    browser: LocalBrowserSessionProvider
    scheduler: InlineScheduler


@contextmanager
def open_services(user_id: str, *, root: Path = PROJECT_ROOT, require_user: bool = True) -> Iterator[Services]:
    ctx = load_user_context(user_id, root)
    _start_telemetry(ctx)
    conn = connect(ctx.db_path)
    try:
        if require_user and not UsersRepo(conn).exists(user_id):
            raise ConfigError(f"User {user_id!r} does not exist yet. Run `jobagent --user {user_id} init`.")
        browser = LocalBrowserSessionProvider(ctx.data_dir, ctx.app.browser.cdp_url)
        yield Services(ctx, conn, TerminalChannel(), browser, InlineScheduler())
    finally:
        conn.close()


def _start_telemetry(ctx) -> None:
    """Export traces/metrics/logs if JOBAGENT_OTEL=on (doc 16 §6.1). Once per process; flushed at exit."""
    from jobagent.llm.usage import current_tags
    from jobagent.observability import telemetry

    telemetry.setup(ctx.secrets.get, user_id=ctx.user_id, command=current_tags().get("command"))


def build_qa(s: Services, *, embeddings: bool = True):
    """Everything the question-answering pipeline needs for this user (design §4.4)."""
    from jobagent.config import load_preferences
    from jobagent.llm.embeddings import make_embedder
    from jobagent.llm.roles import build_lm
    from jobagent.profile.store import load_profile
    from jobagent.qa.pipeline import QAContext

    return QAContext(
        ctx=s.ctx,
        conn=s.conn,
        preferences=load_preferences(s.ctx.paths.preferences),
        profile=load_profile(s.ctx),
        fast_lm=build_lm(s.ctx, "fast"),
        judge_lm=build_lm(s.ctx, "judge"),
        embedder=make_embedder(s.ctx.llm.embeddings) if embeddings else None,
    )
