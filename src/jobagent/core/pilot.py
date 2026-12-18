"""Pilot (single machine) implementations of the core interfaces."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

from jobagent.core.interfaces import BrowserSessionSpec, Question


class EnvSecretStore:
    """Secrets from env files, overridden by real environment variables.

    `files` are in increasing precedence (project .env, then the user's .env).
    """

    def __init__(self, files: Iterable[Path], top: Path | None = None):
        merged: dict[str, str] = {}
        for f in files:
            if f.is_file():
                merged.update({k: v for k, v in dotenv_values(f).items() if v})
        self._values = merged
        # values saved on the web UI's Settings page win over everything (core/user_settings.py)
        self._top = {k: v for k, v in dotenv_values(top).items() if v} if top is not None and top.is_file() else {}

    def get(self, name: str) -> str | None:
        return self._top.get(name) or os.environ.get(name) or self._values.get(name) or None

    def source(self, name: str) -> str | None:
        """Where a value comes from: 'settings page', 'environment', 'env file' or None (not set)."""
        if self._top.get(name):
            return "settings page"
        if os.environ.get(name):
            return "environment"
        return "env file" if self._values.get(name) else None


class TerminalChannel:
    """Asks questions in the terminal (confirmed v1 channel)."""

    def __init__(self, input_fn: Callable[[str], str] = input, print_fn: Callable[[str], None] = print):
        self._input = input_fn
        self._print = print_fn

    def ask(self, question: Question) -> str | None:
        lines = ["", "The agent needs your answer:"]
        if question.job_id:
            lines.append(f"  Job: {question.job_id}")
        lines.append(f"  Q: {question.prompt}")
        if question.options:
            lines.append("  Options: " + " | ".join(question.options))
        if question.best_guess:
            lines.append(
                f"  Best guess: {question.best_guess}" + (f"  ({question.evidence})" if question.evidence else "")
            )
        self._print("\n".join(lines))
        try:
            answer = self._input("  Your answer (Enter to skip): ").strip()
        except EOFError:  # no terminal attached (background run): skip, the question is parked
            self._print("  (no terminal input: skipped)")
            return None
        return answer or None

    def notify(self, message: str) -> None:
        self._print(message)


class LocalBrowserSessionProvider:
    """Each user gets their own Chrome profile directory under their data folder.

    Connecting Playwright to it is Phase 1; this only fixes where each user's session lives.
    """

    def __init__(self, data_dir: Path, cdp_url: str | None = None):
        self._data_dir = data_dir
        self._cdp_url = cdp_url

    def session_for(self, user_id: str) -> BrowserSessionSpec:
        return BrowserSessionSpec(
            user_id=user_id,
            profile_dir=self._data_dir / "users" / user_id / "browser-profile",
            cdp_url=self._cdp_url,
        )


class RunAlreadyActiveError(RuntimeError):
    pass


class InlineScheduler:
    """Runs work immediately, refusing a second concurrent run for the same user."""

    def __init__(self) -> None:
        self._active: set[str] = set()
        self._lock = threading.Lock()

    def submit(self, user_id: str, name: str, fn: Callable[[], Any]) -> Any:
        with self._lock:
            if user_id in self._active:
                raise RunAlreadyActiveError(f"User {user_id!r} already has an active run; wait for it to finish.")
            self._active.add(user_id)
        try:
            return fn()
        finally:
            with self._lock:
                self._active.discard(user_id)
