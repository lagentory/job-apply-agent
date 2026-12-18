"""Retrieval for the answer model (RAG): the profile and job-description passages closest to the question.

The full profile still goes to the model (it cites paths into it as evidence); these passages are a focused
shortcut on top, so a question like "Proficiency with cloud platforms" starts from the right bullets instead of
13,000 characters of JSON, and a long job description is searched instead of cut at 4,000 characters.
Embeddings are local and cached in the `vectors` table (namespaces `profile` and `job`), keyed by text hash.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from typing import Any

from jobagent.llm.embeddings import Embedder
from jobagent.memory.repos import SqliteVectorStore

PROFILE_K = 6
JOB_K = 4
MIN_SCORE = 0.35
_MAX_CHUNK = 400


def profile_passages(profile: dict[str, Any]) -> list[tuple[str, str]]:
    """(path, text) for every citable fact: summary lines, role summaries and bullets (with company and title),
    skills, certifications, education, activities."""
    out: list[tuple[str, str]] = []
    for i, line in enumerate(profile.get("summary") or []):
        out.append((f"summary[{i}]", str(line)))
    for i, e in enumerate(profile.get("experience") or []):
        who = f"{e.get('title') or ''} at {e.get('company') or ''} ({e.get('start') or '?'}-{e.get('end') or 'now'})"
        if e.get("summary"):
            out.append((f"experience[{i}].summary", f"{who}: {e['summary']}"))
        for j, b in enumerate(e.get("bullets") or []):
            out.append((f"experience[{i}].bullets[{j}]", f"{who}: {b}"))
        if e.get("skills"):
            out.append((f"experience[{i}].skills", f"{who} skills: {', '.join(map(str, e['skills']))}"))
    if profile.get("skills"):
        out.append(("skills", "Skills: " + ", ".join(map(str, profile["skills"]))))
    for i, c in enumerate(profile.get("certifications") or []):
        out.append((f"certifications[{i}]", f"Certification: {c}"))
    for i, ed in enumerate(profile.get("education") or []):
        out.append((f"education[{i}]", f"Education: {ed.get('degree') or ''}, {ed.get('school') or ''}"))
    for i, a in enumerate(profile.get("activities") or []):
        org = f"{a.get('role') or ''} at {a.get('organization') or ''}"
        out.append((f"activities[{i}]", f"{org}: {a.get('description') or ''}"))
    return [(p, t) for p, t in out if t.strip()]


def job_passages(description: str | None) -> list[str]:
    """The job description in short passages (bullets and paragraphs, merged up to ~400 characters)."""
    lines = [ln.strip(" \t-•*·") for ln in re.split(r"\n+|(?<=[.!?])\s{2,}", description or "")]
    out: list[str] = []
    buf = ""
    for ln in filter(None, lines):
        if buf and len(buf) + len(ln) > _MAX_CHUNK:
            out.append(buf)
            buf = ""
        buf = f"{buf} {ln}".strip() if buf else ln
    if buf:
        out.append(buf)
    return out


def _key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def _cos(a: Sequence[float], b: Sequence[float]) -> float:
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(x * x for x in b)) or 1.0
    return sum(x * y for x, y in zip(a, b, strict=False)) / (na * nb)


def top_passages(
    store: SqliteVectorStore, embedder: Embedder, namespace: str, query_vec: Sequence[float], texts: list[str], k: int
) -> list[tuple[int, float]]:
    """Indexes of the k texts closest to the query (cached embeddings), best first, above MIN_SCORE."""
    if not texts:
        return []
    keys = [_key(t) for t in texts]
    have = store.get_many(namespace, keys, embedder.model)
    missing = [i for i, key in enumerate(keys) if key not in have]
    if missing:
        for i, vec in zip(missing, embedder.embed([texts[i] for i in missing]), strict=True):
            store.upsert(namespace, keys[i], vec, embedder.model)
            have[keys[i]] = vec
    scored = sorted(((i, _cos(query_vec, have[key])) for i, key in enumerate(keys)), key=lambda x: -x[1])
    return [(i, s) for i, s in scored[:k] if s >= MIN_SCORE]


def relevant_context(
    store: SqliteVectorStore, embedder: Embedder | None, question: str, profile: dict[str, Any], description: str | None
) -> str:
    """The text for the answer model's `relevant` input; empty without an embedder."""
    if embedder is None or not question.strip():
        return ""
    q = embedder.embed([question])[0]
    parts: list[str] = []
    prof = profile_passages(profile)
    hits = top_passages(store, embedder, "profile", q, [t for _p, t in prof], PROFILE_K)
    if hits:
        parts.append("Profile passages (cite as profile:<path>):")
        parts += [f"- profile:{prof[i][0]}: {prof[i][1]}" for i, _s in hits]
    jd = job_passages(description)
    hits = top_passages(store, embedder, "job", q, jd, JOB_K)
    if hits:
        parts.append("Job description passages:")
        parts += [f"- {jd[i]}" for i, _s in hits]
    return "\n".join(parts)
