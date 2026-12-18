"""Prepare now, submit later (tech-design 17 §3): review packets and the approval they carry.

- A `prepare` run fills a form to the review page and saves a **packet** (job, resume, every answer with its source,
  what needs a look, screenshot) plus its `answers_hash`, then discards the draft: AWAITING_APPROVAL.
- You approve (job APPROVED, the approval expires after `apply.approval_expiry_days`) or decline (HELD).
- The submit pass refills the form with your approved values pinned, recomputes the hash and submits only when it
  equals the approved one; anything else becomes a new packet with the changes listed (back to AWAITING_APPROVAL).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from jobagent.apply.repo import ApplyRepo
from jobagent.core.ids import new_id
from jobagent.memory.repos import _Scoped

FILE_TYPES = ("resume", "file")


def _norm(text: Any) -> str:
    return " ".join(str(text or "").split()).casefold()


def _file_fingerprint(value: Any) -> str:
    """A file answer is the same when its bytes are, wherever it was read from."""
    path = Path(str(value or ""))
    if path.is_file():
        return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return "name:" + _norm(path.name)


def answer_key(a: dict[str, Any]) -> str:
    return f"{_norm(a.get('question'))}|{a.get('type')}"


def answers_hash(answers: list[dict[str, Any]]) -> str:
    """What will be sent: (question, type, value) for every field filled or kept; order and sources don't count."""
    items = []
    for a in answers:
        if a.get("action") not in (None, "fill", "upload", "keep"):
            continue
        value = _file_fingerprint(a.get("value")) if a.get("type") in FILE_TYPES else _norm(a.get("value"))
        items.append([answer_key(a), value])
    items.sort()
    return hashlib.sha256(json.dumps(items, ensure_ascii=False).encode()).hexdigest()[:16]


def changes(old: list[dict[str, Any]], new: list[dict[str, Any]]) -> list[str]:
    """Human-readable differences between two answer lists (by question)."""

    def by_key(xs):
        out = {}
        for a in xs:
            v = _file_fingerprint(a.get("value")) if a.get("type") in FILE_TYPES else _norm(a.get("value"))
            out[answer_key(a)] = (a.get("question") or a.get("type"), v, a.get("value"))
        return out

    o, n = by_key(old), by_key(new)
    diff = []
    for k in n.keys() - o.keys():
        diff.append(f"new question: {n[k][0]} = {n[k][2]}")
    for k in o.keys() - n.keys():
        diff.append(f"question gone: {o[k][0]}")
    for k in o.keys() & n.keys():
        if o[k][1] != n[k][1]:
            diff.append(f"changed: {n[k][0]}: {o[k][2]} -> {n[k][2]}")
    return sorted(diff)


TRUSTED_SOURCES = ("linkedin", "resume", "user", "approved", "fixed")


def flagged(a: dict[str, Any]) -> bool:
    """An answer worth a second look: written by the model, or a low-confidence guess."""
    if a.get("source") == "llm_inferred":
        return True
    conf = a.get("confidence")
    return conf is not None and conf < 0.8 and a.get("source") not in TRUSTED_SOURCES


def is_safe(packet: dict[str, Any]) -> bool:
    """Nothing to check: no warnings, no changes since a past approval, no flagged answer."""
    return (
        not packet.get("needs_review")
        and not packet.get("changes")
        and not any(flagged(a) for a in packet.get("answers", []))
    )


def pinned_values(packet: dict[str, Any]) -> dict[str, str]:
    """Approved values by question (files excluded: the resume choice is made the same way every time)."""
    return {
        answer_key(a): str(a["value"])
        for a in packet.get("answers", [])
        if a.get("type") not in FILE_TYPES and a.get("value") not in (None, "")
    }


def build_packet(
    state: dict[str, Any],
    *,
    resume: Path | None,
    tailored: bool,
    needs_review: list[str],
    screenshot: str | None,
    changed: list[str] | None = None,
) -> dict[str, Any]:
    answers = state.get("answers", [])
    return {
        "job": {"job_id": state["job_id"], **state.get("job", {})},
        "resume": str(resume) if resume else None,
        "tailored": tailored,
        "answers": answers,
        "needs_review": needs_review,
        "changes": changed or [],
        "screenshot": screenshot,
        "answers_hash": answers_hash(answers),
    }


def format_packet(packet: dict[str, Any], *, review_id: str | None = None, status: str | None = None) -> str:
    j = packet.get("job", {})
    lines = [
        f"{j.get('title')} - {j.get('company')}" + (f"   [review {review_id}, {status}]" if review_id else ""),
        f"  {j.get('url')}",
        f"  Resume: {packet.get('resume') or 'the one LinkedIn has on file'}"
        + ("  (tailored: `jobagent tailored show " + str(j.get("job_id")) + "`)" if packet.get("tailored") else ""),
    ]
    if packet.get("changes"):
        lines.append("  Changed since you last approved:")
        lines.extend(f"    * {c}" for c in packet["changes"])
    lines.append("  Answers:")
    for a in packet.get("answers", []):
        tag = a.get("source") or "?"
        if a.get("confidence") is not None and a.get("source") not in ("linkedin", "resume", "user", "approved"):
            tag += f" {a['confidence']:.2f}"
        value = str(a.get("value"))
        if a.get("source") == "llm_inferred":
            lines.append(f"    - {a.get('question')} [{tag}]:")
            lines.extend(f"        {ln}" for ln in value.splitlines() or [""])
        else:
            lines.append(f"    - {a.get('question')}: {value[:120]} [{tag}]")
    if packet.get("needs_review"):
        lines.append("  Check these:")
        lines.extend(f"    ! {r}" for r in packet["needs_review"])
    if packet.get("screenshot"):
        lines.append(f"  Review-page screenshot: {packet['screenshot']}")
    return "\n".join(lines)


class ReviewsRepo(_Scoped):
    """Review packets, one live (pending or approved) per job."""

    def create(self, job_id: str, app_id: str | None, packet: dict[str, Any]) -> str:
        rid = new_id()
        with self.conn:
            self.conn.execute(
                "UPDATE reviews SET status = 'superseded' WHERE user_id = ? AND job_id = ? "
                "AND status IN ('pending', 'approved')",
                (self.user_id, job_id),
            )
            self.conn.execute(
                "INSERT INTO reviews (id, user_id, job_id, app_id, packet_json, answers_hash) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (rid, self.user_id, job_id, app_id, json.dumps(packet, ensure_ascii=False), packet["answers_hash"]),
            )
        return rid

    def _row(self, r) -> dict[str, Any]:
        d = dict(r)
        d["packet"] = json.loads(d.pop("packet_json"))
        return d

    def get(self, review_id: str) -> dict[str, Any] | None:
        r = self.conn.execute(
            "SELECT * FROM reviews WHERE user_id = ? AND (id = ? OR id LIKE ?)",
            (self.user_id, review_id, review_id + "%"),
        ).fetchall()
        if len(r) > 1:
            raise ValueError(f"review id {review_id!r} is ambiguous: give more characters")
        return self._row(r[0]) if r else None

    def list(self, status: str | None = None) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM reviews WHERE user_id = ?", [self.user_id]
        if status:
            sql += " AND status = ?"
            args.append(status)
        return [self._row(r) for r in self.conn.execute(sql + " ORDER BY created_at, rowid", args)]

    def approved_for(self, job_id: str) -> dict[str, Any] | None:
        r = self.conn.execute(
            "SELECT * FROM reviews WHERE user_id = ? AND job_id = ? AND status = 'approved' "
            "AND (expires_at IS NULL OR expires_at > datetime('now'))",
            (self.user_id, job_id),
        ).fetchone()
        return self._row(r) if r else None

    def _decide(self, review_id: str, status: str, job_status: str, note: str | None, expiry_days: float | None):
        review = self.get(review_id)
        if review is None:
            raise KeyError(f"no review {review_id}")
        if review["status"] != "pending":
            raise ValueError(f"review {review['id'][:8]} is {review['status']}, not pending")
        expires = f"+{expiry_days * 24:.0f} hours" if expiry_days else None
        with self.conn:
            self.conn.execute(
                "UPDATE reviews SET status = ?, decided_at = datetime('now'), note = ?, "
                "expires_at = CASE WHEN ? IS NULL THEN NULL ELSE datetime('now', ?) END WHERE id = ?",
                (status, note, expires, expires, review["id"]),
            )
        ApplyRepo(self.ctx, self.conn).set_status(review["job_id"], job_status)
        return review

    def approve(self, review_id: str, expiry_days: float) -> dict[str, Any]:
        return self._decide(review_id, "approved", "APPROVED", None, expiry_days)

    def decline(self, review_id: str, note: str | None = None, job_status: str = "HELD") -> dict[str, Any]:
        """Not sent. HELD may be prepared again by hand; the web UI uses SKIPPED (you don't want this job)."""
        return self._decide(review_id, "declined", job_status, note, None)

    def declined_job_ids(self) -> set[str]:
        """Jobs whose latest review you declined: runs never pick them up again by themselves."""
        rows = self.conn.execute(
            "SELECT job_id, status FROM reviews WHERE user_id = ? ORDER BY created_at",
            (self.user_id,),
        ).fetchall()
        latest = {r["job_id"]: r["status"] for r in rows}
        return {j for j, st in latest.items() if st == "declined"}

    def edit_answer(self, review_id: str, index: int, value: str) -> dict[str, Any]:
        """Change one answer of a pending packet to your value; the hash follows, so the submit pass sends it."""
        from jobagent.qa.types import FormField, map_to_field

        review = self.get(review_id)
        if review is None:
            raise KeyError(f"no review {review_id}")
        if review["status"] != "pending":
            raise ValueError(f"review {review['id'][:8]} is {review['status']}: only pending reviews can be edited")
        packet = review["packet"]
        answers = packet.get("answers", [])
        if not 0 <= index < len(answers):
            raise ValueError("no such answer")
        a = dict(answers[index])
        ftype = a.get("type") or "text"
        if ftype in FILE_TYPES:
            raise ValueError("files can't be changed here: the resume is picked the same way every time")
        options = tuple(a.get("options") or ())
        if ftype in ("select", "radio", "checkbox") and not options:
            raise ValueError("this packet doesn't list the choices: prepare the job again to edit it")
        final = map_to_field(value, FormField(a.get("question") or "", ftype, options))  # type: ignore[arg-type]
        if final is None:
            raise ValueError(f"'{value}' doesn't fit this field" + (f" ({', '.join(options)})" if options else ""))
        a.update(value=final, source="user", confidence=1.0, evidence=["edited in review"], edited=True)
        answers[index] = a
        packet["answers"] = answers
        packet["answers_hash"] = answers_hash(answers)
        with self.conn:
            self.conn.execute(
                "UPDATE reviews SET packet_json = ?, answers_hash = ? WHERE user_id = ? AND id = ?",
                (json.dumps(packet, ensure_ascii=False), packet["answers_hash"], self.user_id, review["id"]),
            )
        return {**review, "packet": packet, "answers_hash": packet["answers_hash"]}

    def mark_used(self, review_id: str) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE reviews SET status = 'used' WHERE user_id = ? AND id = ?", (self.user_id, review_id)
            )

    def auto_approve(self) -> list[str]:
        """Pending reviews whose job scored above `apply.auto_approve_above` and that have nothing flagged for you
        to check (and no answers changed since an earlier approval): approved without you. Returns their job ids."""
        above = self.ctx.app.apply.auto_approve_above
        if not above:
            return []
        from jobagent.apply.review_queue import place_check

        rows = self.conn.execute(
            "SELECT r.id, r.job_id, j.match_score, j.workplace_type, j.location, j.search_json FROM reviews r "
            "JOIN jobs j ON j.user_id = r.user_id AND j.job_id = r.job_id "
            "WHERE r.user_id = ? AND r.status = 'pending' AND j.match_score > ?",
            (self.user_id, above),
        ).fetchall()
        place_ok = place_check(self.ctx)
        done = []
        for r in rows:
            if not place_ok(r["workplace_type"], r["location"], r["search_json"]):
                continue  # e.g. a hybrid job outside Vancouver that the remote-only Canada search let through
            review = self.get(r["id"])
            packet = (review or {}).get("packet") or {}
            if not review or packet.get("needs_review") or packet.get("changes"):
                continue
            self.approve(r["id"], self.ctx.app.apply.approval_expiry_days)
            with self.conn:
                self.conn.execute(
                    "UPDATE reviews SET note = ? WHERE id = ?",
                    (
                        f"approved automatically: score {r['match_score']:.0f} (above {above}), nothing to check",
                        r["id"],
                    ),
                )
            done.append(r["job_id"])
        return done

    def close(self, review_id: str, note: str) -> None:
        """An approval that can't be sent any more (the job closed, or you applied yourself): closed."""
        with self.conn:
            self.conn.execute(
                "UPDATE reviews SET status = 'closed', note = ? WHERE user_id = ? AND id = ? AND status = 'approved'",
                (note[:300], self.user_id, review_id),
            )

    def close_unsendable(self) -> list[str]:
        """Approved reviews whose job left APPROVED some other way (skipped as closed, applied by you, failed):
        closed, so "approved, waiting to send" counts only what a send can still use."""
        rows = self.conn.execute(
            "SELECT r.id, r.job_id FROM reviews r JOIN jobs j ON j.user_id = r.user_id AND j.job_id = r.job_id "
            "WHERE r.user_id = ? AND r.status = 'approved' AND j.status <> 'APPROVED'",
            (self.user_id,),
        ).fetchall()
        for r in rows:
            self.close(r["id"], "the job is no longer waiting to be sent")
        return [r["job_id"] for r in rows]

    def expire_old(self) -> list[str]:
        """Approvals past their expiry: expired, job HELD (prepare it again to get a fresh packet). Also closes
        approvals whose job can't be sent any more (close_unsendable)."""
        self.close_unsendable()
        rows = self.conn.execute(
            "SELECT id, job_id FROM reviews WHERE user_id = ? AND status = 'approved' "
            "AND expires_at <= datetime('now')",
            (self.user_id,),
        ).fetchall()
        repo = ApplyRepo(self.ctx, self.conn)
        for r in rows:
            with self.conn:
                self.conn.execute("UPDATE reviews SET status = 'expired' WHERE id = ?", (r["id"],))
            if repo.status(r["job_id"]) == "APPROVED":
                repo.set_status(r["job_id"], "HELD")
        return [r["job_id"] for r in rows]
