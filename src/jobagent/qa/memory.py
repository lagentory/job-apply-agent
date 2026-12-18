"""Question catalog (shared, questions only) and answer memory (per user)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from jobagent.core.ids import new_id
from jobagent.llm.embeddings import Embedder
from jobagent.memory.repos import SqliteVectorStore, _Scoped
from jobagent.qa.types import FormField, norm_text

CATALOG_FILE = Path(__file__).with_name("catalog.yaml")


def load_catalog_seed() -> list[dict[str, Any]]:
    return yaml.safe_load(CATALOG_FILE.read_text(encoding="utf-8"))


class CatalogRepo:
    """Shared across users: canonical keys and example phrasings. Never holds answers."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def ensure_seeded(self) -> None:
        if self.conn.execute("SELECT 1 FROM question_catalog LIMIT 1").fetchone():
            return
        with self.conn:
            for entry in load_catalog_seed():
                self.conn.execute(
                    "INSERT OR IGNORE INTO question_catalog(canonical_key, category, example_phrasings_json) "
                    "VALUES (?, ?, ?)",
                    (entry["key"], entry["category"], json.dumps(entry["phrasings"])),
                )

    def all(self) -> list[tuple[str, str, list[str]]]:
        self.ensure_seeded()
        return [
            (r["canonical_key"], r["category"], json.loads(r["example_phrasings_json"]))
            for r in self.conn.execute("SELECT * FROM question_catalog ORDER BY canonical_key")
        ]

    def category_of(self, key: str) -> str | None:
        row = self.conn.execute("SELECT category FROM question_catalog WHERE canonical_key = ?", (key,)).fetchone()
        return row[0] if row else None

    def learn(self, key: str, category: str, phrasing: str) -> None:
        """Record a new key or phrasing. Only the question text is shared, never the answer."""
        with self.conn:
            row = self.conn.execute(
                "SELECT example_phrasings_json FROM question_catalog WHERE canonical_key = ?", (key,)
            ).fetchone()
            if row is None:
                self.conn.execute(
                    "INSERT INTO question_catalog(canonical_key, category, example_phrasings_json) VALUES (?, ?, ?)",
                    (key, category, json.dumps([phrasing])),
                )
                return
            phrasings = json.loads(row[0])
            if phrasing not in phrasings and len(phrasings) < 20:
                phrasings.append(phrasing)
                self.conn.execute(
                    "UPDATE question_catalog SET example_phrasings_json = ? WHERE canonical_key = ?",
                    (json.dumps(phrasings), key),
                )


@dataclass(frozen=True)
class StoredAnswer:
    id: str
    question_raw: str
    canonical_key: str | None
    field_type: str | None
    options: tuple[str, ...]
    answer: str
    source: str
    confidence: float | None
    approved: bool
    company: str | None
    created_at: str
    job_id: str | None = None
    job_only: bool = False

    def as_candidate(self) -> dict[str, Any]:
        return {
            "id": f"memory:{self.id}",
            "question": self.question_raw,
            "key": self.canonical_key,
            "options": list(self.options),
            "answer": self.answer,
        }


# Our answer sources -> the answers.source column (design §4.2).
_DB_SOURCE = {"fixed": "user", "user": "user", "history": "history", "profile": "profile", "computed": "profile"}


def _row(r: sqlite3.Row) -> StoredAnswer:
    return StoredAnswer(
        id=r["id"],
        question_raw=r["question_raw"],
        canonical_key=r["question_canonical"],
        field_type=r["field_type"],
        options=tuple(json.loads(r["options_json"] or "[]")),
        answer=r["answer"],
        source=r["source"],
        confidence=r["confidence"],
        approved=bool(r["approved_by_user"]),
        company=r["company"],
        created_at=r["created_at"],
        job_id=r["job_id"],
        job_only=bool(r["job_only"]) if "job_only" in r.keys() else False,  # noqa: SIM118  sqlite Row
    )


class AnswersRepo(_Scoped):
    """One user's answer memory. Only answers you approved are reused automatically."""

    NAMESPACE = "answers"

    def add(
        self,
        fld: FormField,
        canonical_key: str | None,
        answer: str,
        source: str,
        *,
        approved: bool,
        confidence: float | None = None,
        company: str | None = None,
        job_id: str | None = None,
        embedder: Embedder | None = None,
        job_only: bool = False,
    ) -> str:
        ans_id = new_id()
        with self.conn:
            self.conn.execute(
                "INSERT INTO answers(id, user_id, question_raw, question_canonical, field_type, options_json, answer, "
                "source, confidence, job_id, company, approved_by_user, job_only) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ans_id,
                    self.user_id,
                    fld.question,
                    canonical_key,
                    fld.field_type,
                    json.dumps(list(fld.options)),
                    answer,
                    _DB_SOURCE.get(source, "llm_inferred"),
                    confidence,
                    job_id,
                    company,
                    int(approved),
                    int(job_only),
                ),
            )
        if embedder is not None and not job_only:
            vec = embedder.embed([fld.question])[0]
            SqliteVectorStore(self.ctx, self.conn).upsert(
                self.NAMESPACE, ans_id, vec, embedder.model, {"key": canonical_key}
            )
        return ans_id

    def get(self, ans_id: str) -> StoredAnswer | None:
        r = self.conn.execute("SELECT * FROM answers WHERE id = ? AND user_id = ?", (ans_id, self.user_id)).fetchone()
        return _row(r) if r else None

    def list(self, approved_only: bool = False, *, include_job_only: bool = False) -> list[StoredAnswer]:
        """Your reusable answers; `include_job_only` adds those kept with one job (about that company or posting)."""
        sql = "SELECT * FROM answers WHERE user_id = ?" + (" AND approved_by_user = 1" if approved_only else "")
        sql += "" if include_job_only else " AND job_only = 0"
        return [_row(r) for r in self.conn.execute(sql + " ORDER BY created_at, id", (self.user_id,))]

    def by_question(self, question: str) -> list[StoredAnswer]:
        """Approved answers to exactly this question text (ignoring case and punctuation), newest first."""
        want = norm_text(question)
        return [a for a in reversed(self.list(approved_only=True)) if norm_text(a.question_raw) == want]

    def by_key(self, key: str) -> list[StoredAnswer]:
        cur = self.conn.execute(
            "SELECT * FROM answers WHERE user_id = ? AND question_canonical = ? AND approved_by_user = 1 "
            "AND job_only = 0 ORDER BY created_at DESC, id DESC",
            (self.user_id, key),
        )
        return [_row(r) for r in cur]

    def index_missing(self, embedder: Embedder) -> int:
        """Embed approved answers that have no vector for this model yet (saved from the web UI, or before the
        model changed). Runs before every search, so retrieval always sees your whole history."""
        store = SqliteVectorStore(self.ctx, self.conn)
        have = store.keys(self.NAMESPACE, embedder.model)
        todo = [a for a in self.list(approved_only=True) if a.id not in have]
        if not todo:
            return 0
        vecs = embedder.embed([a.question_raw for a in todo])
        for a, vec in zip(todo, vecs, strict=True):
            store.upsert(self.NAMESPACE, a.id, vec, embedder.model, {"key": a.canonical_key})
        return len(todo)

    def similar(self, question: str, embedder: Embedder, min_score: float, k: int) -> list[tuple[StoredAnswer, float]]:
        store = SqliteVectorStore(self.ctx, self.conn)
        self.index_missing(embedder)
        hits = store.search(self.NAMESPACE, embedder.embed([question])[0], embedder.model, k=k)
        out = []
        for h in hits:
            if h.score >= min_score and (a := self.get(h.key)) is not None and a.approved and not a.job_only:
                out.append((a, h.score))
        return out

    def unkeyed(self) -> list[StoredAnswer]:
        """Approved answers saved without a question type (e.g. answered on the Questions page)."""
        cur = self.conn.execute(
            "SELECT * FROM answers WHERE user_id = ? AND approved_by_user = 1 AND question_canonical IS NULL "
            "AND job_only = 0 ORDER BY created_at, id",
            (self.user_id,),
        )
        return [_row(r) for r in cur]

    def for_job(self, job_id: str | None, question: str) -> list[StoredAnswer]:
        """Answers kept with this one job for exactly this question, newest first."""
        if not job_id:
            return []
        want = norm_text(question)
        cur = self.conn.execute(
            "SELECT * FROM answers WHERE user_id = ? AND job_id = ? AND job_only = 1 AND approved_by_user = 1 "
            "ORDER BY created_at DESC, id DESC",
            (self.user_id, job_id),
        )
        return [a for a in map(_row, cur) if norm_text(a.question_raw) == want]

    def set_job_only(self, ans_id: str, job_only: bool = True) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE answers SET job_only = ? WHERE id = ? AND user_id = ?", (int(job_only), ans_id, self.user_id)
            )

    def set_key(self, ans_id: str, key: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE answers SET question_canonical = ? WHERE id = ? AND user_id = ?", (key, ans_id, self.user_id)
            )

    def touch(self, ans_id: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE answers SET use_count = use_count + 1, last_used_at = datetime('now') "
                "WHERE id = ? AND user_id = ?",
                (ans_id, self.user_id),
            )

    def update(self, ans_id: str, *, answer: str | None = None, job_only: bool | None = None) -> bool:
        """Change your saved answer's text or whether it is kept with its job only."""
        sets, args = [], []
        if answer is not None:
            sets.append("answer = ?")
            args.append(answer)
        if job_only is not None:
            sets.append("job_only = ?")
            args.append(int(job_only))
        if not sets:
            return False
        with self.conn:
            n = self.conn.execute(
                f"UPDATE answers SET {', '.join(sets)} WHERE id = ? AND user_id = ?",  # noqa: S608  fixed columns
                (*args, ans_id, self.user_id),
            ).rowcount
        return n == 1

    def delete(self, ans_id: str) -> bool:
        with self.conn:
            n = self.conn.execute("DELETE FROM answers WHERE id = ? AND user_id = ?", (ans_id, self.user_id)).rowcount
            self.conn.execute(
                "DELETE FROM vectors WHERE user_id = ? AND namespace = ? AND key = ?",
                (self.user_id, self.NAMESPACE, ans_id),
            )
        return n == 1
