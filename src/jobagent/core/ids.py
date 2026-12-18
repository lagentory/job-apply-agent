"""Identifiers that must always include the user (design §9.1)."""

from __future__ import annotations

import re
import uuid

_SAFE = re.compile(r"[^a-zA-Z0-9._-]+")


def new_id() -> str:
    return uuid.uuid4().hex


def thread_id(user_id: str, run_id: str, job_id: str) -> str:
    """LangGraph thread id: one thread per user, run and job."""
    return f"{user_id}:{run_id}:{job_id}"


def model_slug(model: str) -> str:
    """Filesystem-safe form of "provider/model" for compiled-program paths."""
    return _SAFE.sub("_", model.replace("/", "__"))
