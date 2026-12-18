"""Jobs found by search, per user (tech-design 11 §3, 03)."""

from __future__ import annotations

import json
from typing import Any

from jobagent.memory.repos import _Scoped
from jobagent.search.models import JobCard, JobPosting

DISCOVERED = "DISCOVERED"
FILTERED_OUT = "FILTERED_OUT"


def job_target(job: dict[str, Any]) -> str | None:
    """The job target whose search found this job (None for jobs found before targets existed)."""
    try:
        return (json.loads(job.get("search_json") or "{}") or {}).get("target")
    except (TypeError, ValueError):
        return None


class JobsRepo(_Scoped):
    def known_ids(self) -> set[str]:
        rows = self.conn.execute("SELECT job_id FROM jobs WHERE user_id = ?", (self.user_id,))
        return {r["job_id"] for r in rows}

    def workplace_filtered(self) -> dict[str, str | None]:
        """Jobs left out only for their workplace type (job id -> that type). Another place's search may allow
        it (a hybrid job in Vancouver that the remote-only Canada search found first), so searches look at them
        again instead of treating them as known."""
        rows = self.conn.execute(
            "SELECT job_id, workplace_type FROM jobs WHERE user_id = ? AND status = ? "
            "AND json_extract(match_json, '$.filtered_reason') LIKE 'workplace %'",
            (self.user_id, FILTERED_OUT),
        )
        return {r["job_id"]: r["workplace_type"] for r in rows}

    def save(
        self,
        job: JobCard,
        *,
        status: str,
        reason: str | None = None,
        search: dict[str, Any] | None = None,
    ) -> None:
        """Insert or refresh one job. A job already past search (matched, applied...) keeps its status."""
        posting = job if isinstance(job, JobPosting) else None
        values = {
            "url": job.url,
            "title": job.title,
            "company": job.company,
            "location": job.location,
            "workplace_type": job.workplace_type,
            "posted_at": job.posted,
            "description": posting.description if posting else None,
            "easy_apply": int(job.easy_apply),
            "salary_text": job.salary_text,
            "employment_type": posting.employment_type if posting else None,
            "applicants": posting.applicants if posting else None,
            "seniority": posting.seniority if posting else None,
            "already_applied": int(job.already_applied),
            "card_json": job.model_dump_json(),
            "search_json": json.dumps(search or {}),
            "match_json": json.dumps({"filtered_reason": reason}) if reason else None,
        }
        cols = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        updates = ", ".join(f"{c} = COALESCE(excluded.{c}, jobs.{c})" for c in values)
        with self.conn:
            self.conn.execute(
                f"INSERT INTO jobs (user_id, job_id, status, {cols}) VALUES (?, ?, ?, {marks}) "
                f"ON CONFLICT(user_id, job_id) DO UPDATE SET {updates}, updated_at = datetime('now'), "
                f"status = CASE WHEN jobs.status IN ('{DISCOVERED}', '{FILTERED_OUT}') THEN excluded.status "
                f"ELSE jobs.status END",
                (self.user_id, job.job_id, status, *values.values()),
            )

    def set_match(self, job_id: str, status: str, score: float | None, match: dict[str, Any]) -> None:
        """Store a pre-filter or Matcher outcome (replaces the previous one, keeps a user label)."""
        row = self.get(job_id)
        if row is None:
            raise KeyError(job_id)
        old = json.loads(row["match_json"]) if row["match_json"] else {}
        if "user_label" in old:
            match = {**match, "user_label": old["user_label"]}
        with self.conn:
            self.conn.execute(
                "UPDATE jobs SET status = ?, match_score = ?, match_json = ?, updated_at = datetime('now') "
                "WHERE user_id = ? AND job_id = ?",
                (status, score, json.dumps(match, ensure_ascii=False), self.user_id, job_id),
            )

    def set_label(self, job_id: str, status: str | None, label: dict[str, Any]) -> None:
        """The user's own decision: it sets the status (None: keep it) and is never overwritten by a re-match."""
        row = self.get(job_id)
        if row is None:
            raise KeyError(job_id)
        match = json.loads(row["match_json"]) if row["match_json"] else {}
        match["user_label"] = label
        with self.conn:
            self.conn.execute(
                "UPDATE jobs SET status = COALESCE(?, status), match_json = ?, updated_at = datetime('now') "
                "WHERE user_id = ? AND job_id = ?",
                (status, json.dumps(match, ensure_ascii=False), self.user_id, job_id),
            )

    def get(self, job_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM jobs WHERE user_id = ? AND job_id = ?", (self.user_id, job_id)
        ).fetchone()
        return dict(row) if row else None

    def list(self, status: str | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM jobs WHERE user_id = ?"
        args: list[Any] = [self.user_id]
        if status:
            sql += " AND status = ?"
            args.append(status)
        sql += " ORDER BY created_at DESC, job_id DESC"
        if limit:
            sql += " LIMIT ?"
            args.append(limit)
        return [dict(r) for r in self.conn.execute(sql, args)]

    def counts(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM jobs WHERE user_id = ? GROUP BY status", (self.user_id,)
        )
        return {r["status"]: r["n"] for r in rows}
