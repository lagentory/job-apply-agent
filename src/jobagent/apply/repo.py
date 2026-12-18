"""Job status transitions, the applications table and parked questions (tech-design 10 §4, 13 §3)."""

from __future__ import annotations

import json
from typing import Any

from jobagent.core.ids import new_id
from jobagent.memory.repos import _Scoped

# Status machine (doc 10 §4). Matching statuses come from doc 11; apply statuses are set here.
TRANSITIONS: dict[str, set[str]] = {
    "DISCOVERED": {"FILTERED_OUT", "MATCHING", "MATCHED", "NEEDS_REVIEW", "SKIPPED"},
    "MATCHING": {"MATCHED", "NEEDS_REVIEW", "SKIPPED"},
    "MATCHED": {"QUEUED", "APPLYING", "SKIPPED", "NEEDS_REVIEW"},
    "NEEDS_REVIEW": {"QUEUED", "APPLYING", "MATCHED", "SKIPPED"},
    "QUEUED": {"TAILORING", "APPLYING"},
    "TAILORING": {"APPLYING", "FAILED"},
    "APPLYING": {"WAITING_FOR_USER", "READY_TO_SUBMIT", "FAILED", "ABANDONED", "APPLIED_ELSEWHERE", "SKIPPED"},
    "WAITING_FOR_USER": {"APPLYING", "ABANDONED", "NEEDS_REVIEW"},  # NEEDS_REVIEW: you're not sure after all
    "READY_TO_SUBMIT": {"HELD", "SUBMITTED", "FAILED", "AWAITING_APPROVAL", "APPROVED", "SKIPPED"},
    # prepared: a review packet waits for you (SKIPPED: you declined it in the web UI)
    "AWAITING_APPROVAL": {"APPROVED", "HELD", "APPLYING", "ABANDONED", "SKIPPED"},
    "APPROVED": {"APPLYING", "HELD", "AWAITING_APPROVAL", "ABANDONED"},  # the submit pass picks these up
    "HELD": {"APPLYING", "ABANDONED"},  # dry-run result or declined at the gate: may be tried again
    "FAILED": {"APPLYING", "ABANDONED", "NEEDS_REVIEW", "SKIPPED"},
    "SUBMITTED": set(),
    "APPLIED_ELSEWHERE": set(),  # LinkedIn says you already applied
    "ABANDONED": set(),
    "FILTERED_OUT": {"MATCHED", "NEEDS_REVIEW", "SKIPPED"},
    "SKIPPED": {"MATCHED", "NEEDS_REVIEW", "APPLYING"},  # your label can still send it to apply
}
APPLYABLE = ("MATCHED", "QUEUED", "HELD", "WAITING_FOR_USER", "FAILED")


class InvalidTransitionError(ValueError):
    pass


class ApplyRepo(_Scoped):
    """Job status changes for applying, `applications` rows and `pending_questions`, for one user."""

    # ------------------------------------------------------------ status

    def status(self, job_id: str) -> str | None:
        row = self.conn.execute(
            "SELECT status FROM jobs WHERE user_id = ? AND job_id = ?", (self.user_id, job_id)
        ).fetchone()
        return row["status"] if row else None

    def set_status(self, job_id: str, new: str) -> str:
        old = self.status(job_id)
        if old is None:
            raise KeyError(job_id)
        if old != new and new not in TRANSITIONS.get(old, set()):
            raise InvalidTransitionError(f"job {job_id}: {old} -> {new} is not allowed")
        with self.conn:
            self.conn.execute(
                "UPDATE jobs SET status = ?, updated_at = datetime('now') WHERE user_id = ? AND job_id = ?",
                (new, self.user_id, job_id),
            )
        return old

    # ------------------------------------------------------------ applications

    def mark_no_easy_apply(self, job_id: str) -> None:
        """LinkedIn shows no Easy Apply button any more (company-site only, or closed)."""
        with self.conn:
            self.conn.execute(
                "UPDATE jobs SET easy_apply = 0, updated_at = datetime('now') WHERE user_id = ? AND job_id = ?",
                (self.user_id, job_id),
            )

    def mark_applied_by_you(self, job_ids: list[str]) -> list[str]:
        """Jobs LinkedIn lists as applied that the agent didn't send: APPLIED_ELSEWHERE ("applied by you"), from any
        status but SUBMITTED. Their parked questions close and their live review packets are superseded, so nothing
        prepares, asks about or sends them again. Returns the job ids that changed."""
        changed = []
        for job_id in dict.fromkeys(job_ids):
            old = self.status(job_id)
            if old is None or old in ("SUBMITTED", "APPLIED_ELSEWHERE", "APPLYING"):
                continue
            with self.conn:
                self.conn.execute(
                    "UPDATE jobs SET status = 'APPLIED_ELSEWHERE', already_applied = 1, updated_at = datetime('now') "
                    "WHERE user_id = ? AND job_id = ?",
                    (self.user_id, job_id),
                )
                self.conn.execute(
                    "UPDATE reviews SET status = 'superseded' WHERE user_id = ? AND job_id = ? "
                    "AND status IN ('pending', 'approved')",
                    (self.user_id, job_id),
                )
            self.resolve_job(job_id)
            changed.append(job_id)
        return changed

    def start(self, job_id: str, mode: str) -> str:
        app_id = new_id()
        with self.conn:
            self.conn.execute(
                "INSERT INTO applications (id, user_id, job_id, mode) VALUES (?, ?, ?, ?)",
                (app_id, self.user_id, job_id, mode),
            )
        return app_id

    def finish(
        self,
        app_id: str,
        *,
        result: str,
        answers: list[dict[str, Any]],
        screenshot: str | None = None,
        resume_path: str | None = None,
        submitted: bool = False,
    ) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE applications SET result = ?, answers_json = ?, screenshot_path = ?, resume_path = ?, "
                "submitted_at = CASE WHEN ? THEN datetime('now') ELSE submitted_at END "
                "WHERE user_id = ? AND id = ?",
                (
                    result,
                    json.dumps(answers, ensure_ascii=False),
                    screenshot,
                    resume_path,
                    submitted,
                    self.user_id,
                    app_id,
                ),
            )

    def applications(self, job_id: str | None = None) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM applications WHERE user_id = ?", [self.user_id]
        if job_id:
            sql += " AND job_id = ?"
            args.append(job_id)
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY started_at DESC, id", args)]

    # ------------------------------------------------------------ pending questions

    def park(self, job_id: str, field: dict[str, Any], best_guess: str | None, note: str | None = None) -> str:
        pid = new_id()
        with self.conn:
            self.conn.execute(
                "INSERT INTO pending_questions (id, user_id, job_id, field_json, best_guess_json, guess_note) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (pid, self.user_id, job_id, json.dumps(field, ensure_ascii=False), json.dumps(best_guess), note),
            )
        return pid

    def resolve(self, pending_id: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE pending_questions SET resolved_at = datetime('now') WHERE user_id = ? AND id = ?",
                (self.user_id, pending_id),
            )

    def resolve_job(self, job_id: str) -> None:
        """Every parked question of a job that got through (answered since, from memory or by you)."""
        with self.conn:
            self.conn.execute(
                "UPDATE pending_questions SET resolved_at = datetime('now') "
                "WHERE user_id = ? AND job_id = ? AND resolved_at IS NULL",
                (self.user_id, job_id),
            )

    def set_guess(self, pending_id: str, guess: str, note: str | None = None) -> None:
        """A suggested answer for a waiting question (shown pre-filled; you still confirm it)."""
        with self.conn:
            self.conn.execute(
                "UPDATE pending_questions SET best_guess_json = ?, guess_note = ? "
                "WHERE user_id = ? AND id = ? AND resolved_at IS NULL",
                (json.dumps(guess, ensure_ascii=False), note, self.user_id, pending_id),
            )

    def pending(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM pending_questions WHERE user_id = ? AND resolved_at IS NULL ORDER BY created_at, id",
            (self.user_id,),
        )
        return [dict(r) for r in rows]
