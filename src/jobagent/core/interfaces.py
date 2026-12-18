"""Seams that differ between the single-user pilot and a multi-user deployment (design §9.1).

Pilot implementations live next to this module; multi-user ones (Postgres, web inbox,
vault, job queue, remote runners) implement the same protocols later.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable


class SecretStore(Protocol):
    """Read-only access to one user's secrets (API keys). Values never go to logs or the DB."""

    def get(self, name: str) -> str | None: ...


@dataclass(frozen=True)
class Question:
    """Something the agent needs the user to answer (design §4.4 step 7)."""

    prompt: str
    job_id: str | None = None
    options: Sequence[str] = ()
    best_guess: str | None = None
    evidence: str | None = None


class UserChannel(Protocol):
    """How the agent reaches the user. Pilot: terminal. Later: web inbox, push, email, chat."""

    def ask(self, question: Question) -> str | None:
        """Return the answer, or None if the user skipped it (the job stays parked)."""
        ...

    def notify(self, message: str) -> None: ...


@dataclass(frozen=True)
class BrowserSessionSpec:
    """Where a user's logged-in browser lives. Pilot: local Chrome. Later: that user's own runner."""

    user_id: str
    profile_dir: Path | None = None
    cdp_url: str | None = None


class BrowserSessionProvider(Protocol):
    def session_for(self, user_id: str) -> BrowserSessionSpec: ...


@dataclass(frozen=True)
class VectorHit:
    key: str
    score: float
    payload: dict[str, Any] = field(default_factory=dict)


class VectorStore(Protocol):
    """Similarity search, always scoped to one user and one namespace (e.g. 'answers')."""

    def upsert(
        self, namespace: str, key: str, vector: Sequence[float], model: str, payload: dict[str, Any] | None = None
    ) -> None: ...

    def search(self, namespace: str, vector: Sequence[float], model: str, k: int = 5) -> list[VectorHit]: ...

    def delete_all(self) -> int: ...


@runtime_checkable
class RunScheduler(Protocol):
    """Starts work for a user. Pilot: run now in-process, one active run per user. Later: a job queue."""

    def submit(self, user_id: str, name: str, fn: Callable[[], Any]) -> Any: ...
