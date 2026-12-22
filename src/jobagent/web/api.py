"""JSON API for the React web app (docs/workflow/14-ui-redesign-plan.md §3).

Same data and the same actions as the server-rendered pages in app.py: it calls the same `actions`, `queries` and
repositories, so nothing in the agent changes. Every change (POST) needs the session's CSRF token in the
`X-CSRF-Token` header and, when the browser sends one, a localhost origin. Nothing here sends an application by
itself: approving starts the same `submit-approved` command, which sends only what you approved.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Body, Depends, File, HTTPException, Request, UploadFile
from fastapi.encoders import jsonable_encoder

from jobagent.apply.review import ReviewsRepo, flagged, is_safe
from jobagent.core.user_context import UserContext
from jobagent.search.repo import JobsRepo
from jobagent.web import actions, queries
from jobagent.web.actions import Runner

Db = Callable[[], AbstractContextManager[Any]]


def _plain(x: Any) -> Any:
    """Dataclasses (and their properties the pages use) to dicts, then JSON-safe values."""
    if is_dataclass(x) and not isinstance(x, type):
        d = asdict(x)
        for name in dir(type(x)):
            if isinstance(getattr(type(x), name, None), property):
                d[name] = getattr(x, name)
        return jsonable_encoder(d)
    return jsonable_encoder(x)


# Anything shaped like an API key or token: provider keys (sk-..., AIza...), GitHub and Hugging Face tokens,
# Telegram bot tokens and bearer headers. Error texts from model providers can echo part of a key.
_SECRET = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{12,}|AIza[0-9A-Za-z_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{20,}"
    r"|\d{6,}:[A-Za-z0-9_-]{30,})|(?i:bearer\s+)[A-Za-z0-9._~+/=-]{16,}"
)


def redact(text: str) -> str:
    """`text` with anything that looks like a key or token replaced, for every message the web app returns."""
    return _SECRET.sub("[hidden]", text)


def done(message: str, kind: str = "good", **extra: Any) -> dict[str, Any]:
    """The answer to every action: ok, a kind for the toast (good / warn / bad) and a message.

    The message is shown to you as is, so it can be a validation error the app raised for you to act on
    (never a stack trace: unexpected errors are a plain 500). Keys and tokens are removed first."""
    return {"ok": kind != "bad", "kind": kind, "message": redact(str(message)), **extra}


SENDING = {
    "started": "Sending it now; the result shows on Today.",
    "queued": "It is sent as soon as the current run finishes.",
    "paused": "The agent is paused: resume on Today to send it.",
}
PREPARING = {
    "started": "preparing them now; they show up in Review (nothing is sent).",
    "queued": "queued: prepared for Review as soon as the current run finishes (nothing is sent).",
    "paused": "queued, but the agent is paused: resume on Today to prepare them.",
}
PREPARING_ONE = {
    "started": "preparing it now; it shows up in Review in a few minutes (nothing is sent).",
    "queued": "queued: it's prepared for Review as soon as the current run finishes (nothing is sent).",
    "paused": "queued, but the agent is paused: resume on Today to prepare it for Review.",
}


def build_api(
    ctx: UserContext,
    runner: Runner,
    db: Db,
    token: str,
    local_hosts: list[str],
    status_names: dict[str, str],
    status_class: dict[str, str],
    root: Path | None = None,
) -> APIRouter:
    def checked(request: Request) -> None:
        if not secrets.compare_digest(request.headers.get("x-csrf-token", ""), token):
            raise HTTPException(403, "This page is out of date: reload it and try again.")
        origin = request.headers.get("origin") or request.headers.get("referer")
        if origin and urlsplit(origin).hostname not in {h.strip("[]") for h in local_hosts}:
            raise HTTPException(403, "Changes are accepted only from this app's own pages.")
        if request.headers.get("sec-fetch-site") not in (None, "same-origin", "none"):
            raise HTTPException(403, "Changes are accepted only from this app's own pages.")

    api = APIRouter(prefix="/api")
    post = {"dependencies": [Depends(checked)]}

    def found_map(conn) -> dict[str, str]:
        return dict(conn.execute("SELECT job_id, created_at FROM jobs WHERE user_id = ?", (ctx.user_id,)))

    # ------------------------------------------------------------------ session, sidebar, status

    @api.get("/session")
    def session() -> dict[str, Any]:
        return {
            "user_id": ctx.user_id,
            "csrf": token,
            "status_names": status_names,
            "status_class": status_class,
            "cap": ctx.app.run.daily_application_cap,
        }

    @api.get("/nav")
    def nav() -> dict[str, Any]:
        """Counters for the sidebar and the agent's state (polled)."""
        with db() as conn:
            counts = JobsRepo(ctx, conn).counts()
            pending = len(ReviewsRepo(ctx, conn).list("pending"))
            questions = len(actions.pending_questions(ctx, conn))
        job = runner.status()
        from jobagent.web.setup import setup_items

        return {
            "setup": setup_items(plain_ctx()),
            "review": pending,
            "questions": questions,
            "matches": counts.get("NEEDS_REVIEW", 0),
            "stopped": ctx.paths.stop_file.exists(),
            "running": bool(job and job["running"]),
            "job": _plain(job),
        }

    @api.get("/run")
    def run_status() -> dict[str, Any]:
        return {"job": _plain(runner.status())}

    @api.post("/run/{kind}", **post)
    def run(kind: str) -> dict[str, Any]:
        try:
            job = runner.start(kind)
        except ValueError as exc:
            return done(str(exc), "bad")
        return done(f"{actions.LABELS[job.kind]} started. Watch its progress here; keep Job Agent Chrome open.")

    @api.post("/pause", **post)
    def pause() -> dict[str, Any]:
        actions.pause(ctx)
        return done("Paused. A running session stops before its next action; nothing new starts.", "warn")

    @api.post("/resume", **post)
    def resume() -> dict[str, Any]:
        actions.resume(ctx)
        if runner.agent is not None:
            runner.agent.step_now()
        return done("Resumed.")

    # ------------------------------------------------------------------ the agent loop (docs/workflow/16-agent-loop.md)

    @api.get("/agent")
    def agent_status() -> dict[str, Any]:
        if runner.agent is None:
            return {"enabled": False}
        return _plain(runner.agent.status())

    @api.post("/agent/step", **post)
    def agent_step() -> dict[str, Any]:
        if runner.agent is None or not ctx.app.agent.enabled:
            return done("The agent loop is off (turn on Work all day in Settings → General).", "warn")
        if ctx.paths.stop_file.exists():
            return done("Paused: resume first.", "bad")
        runner.agent.step_now()
        return done("The agent is taking its next step now.")

    # ------------------------------------------------------------------ Today

    @api.get("/today")
    def today() -> dict[str, Any]:
        from jobagent.apply.daily_stats import daily_stats

        with db() as conn:
            t = queries.today(ctx, conn)
            week = daily_stats(ctx, conn, 7)
            found = found_map(conn)
        t["attempts"] = [{**_plain(a), "found_at": found.get(a.job_id)} for a in reversed(t["attempts"])]
        t["daily"] = {"at": ctx.app.daily.at, "weekdays_only": ctx.app.daily.weekdays_only}
        return _plain({"t": t, "week": week, "job": runner.status()})

    # ------------------------------------------------------------------ Matches

    @api.get("/matches")
    def matches(status: str = "NEEDS_REVIEW", sort: str = "score") -> dict[str, Any]:
        from jobagent.apply import review_queue as rq
        from jobagent.matching.learn import learn_state

        if status not in actions.MATCH_STATUSES:
            raise HTTPException(404, "No such list")
        sort = sort if sort in actions.MATCH_SORTS else "score"
        with db() as conn:
            rows = actions.match_list(ctx, conn, status, sort)
            counts = {k: v for k, v in JobsRepo(ctx, conn).counts().items() if k in actions.MATCH_STATUSES}
            floor = rq.review_floor(ctx, conn)
            likely = rq.candidates(ctx, conn, floor.floor) if status == "NEEDS_REVIEW" else []
            queue = {
                "waiting": rq.waiting_in_review(ctx, conn),
                "target": rq.review_target(ctx, conn),
                "sent": rq.sent_today(ctx, conn),
                "cap": ctx.app.run.daily_application_cap,
                "slots": rq.slots(ctx, conn),
                "stock": rq.stock(ctx, conn),
            }
            learned = learn_state(ctx, conn)
        for j in rows:
            j["found_at"] = j.get("created_at")
        return _plain(
            {
                "rows": rows,
                "status": status,
                "sort": sort,
                "sorts": actions.MATCH_SORTS,
                "counts": {s: counts.get(s, 0) for s in actions.MATCH_STATUSES},
                "likely": len(likely),
                "floor": floor,
                "queue": queue,
                "now_n": min(len(likely), queue["slots"]),
                "auto": {"minutes": ctx.app.daily.auto_prepare_minutes, "hours": ctx.app.daily.auto_prepare_hours},
                "learned": learned,
                "learn_after": ctx.app.daily.learn_after_labels,
            }
        )

    @api.post("/matches/{job_id}/label", **post)
    def label(job_id: str, body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        decision, note = str(body.get("decision", "")), str(body.get("note", "")).strip()
        with db() as conn:
            try:
                name = actions.label_job(ctx, conn, job_id, decision, note)
            except KeyError:
                raise HTTPException(404, "No such job") from None
            except ValueError as exc:
                return done(str(exc), "bad")
        if decision == "apply":
            state = runner.prepare(job_id)
            return done(f"{name}: {PREPARING_ONE[state]}", "warn" if state == "paused" else "good", name=name)
        return done(f"{name}: " + {"skip": "skipped.", "review": "back to undecided."}[decision], name=name)

    @api.post("/matches/learn", **post)
    def learn_now() -> dict[str, Any]:
        try:
            runner.start("learn")
        except ValueError as exc:
            return done(str(exc), "bad")
        return done(
            "Learning from your labels (a few minutes; progress on Today). "
            "The new Matcher is used only if it agrees with you better than the current one."
        )

    @api.post("/matches/prepare-likely", **post)
    def prepare_likely() -> dict[str, Any]:
        from jobagent.apply.review_queue import SPARES, slots

        with db() as conn:
            n = slots(ctx, conn)
            ids = actions.likely_review_jobs(ctx, conn)[: n * SPARES]
        if not n:
            return done("Review already holds everything that can be sent today.", "bad")
        if not ids:
            return done("No undecided jobs score high enough to prepare.", "bad")
        n = min(n, len(ids))
        state = runner.prepare_best(ids, n)
        return done(f"{n} job(s): " + PREPARING[state], "warn" if state == "paused" else "good")

    @api.post("/matches/prepare-all", **post)
    def prepare_all() -> dict[str, Any]:
        with db() as conn:
            ids = [j["job_id"] for j in actions.match_list(ctx, conn, "MATCHED")]
        if not ids:
            return done("No jobs waiting to be prepared.", "bad")
        state = runner.prepare(*ids)
        return done(f"{len(ids)} job(s): " + PREPARING[state], "warn" if state == "paused" else "good")

    # ------------------------------------------------------------------ Review

    def review_row(r: dict[str, Any]) -> dict[str, Any]:
        p = r["packet"]
        return {
            "id": r["id"],
            "job_id": r["job_id"],
            "status": r["status"],
            "created_at": r.get("created_at"),
            "expires_at": r.get("expires_at"),
            "title": (p.get("job") or {}).get("title"),
            "company": (p.get("job") or {}).get("company"),
            "answers": len(p.get("answers") or []),
            "to_check": sum(1 for a in p.get("answers") or [] if flagged(a)),
            "safe": is_safe(p),
            "tailored": bool(p.get("tailored")),
        }

    @api.get("/reviews")
    def reviews(status: str = "pending") -> dict[str, Any]:
        with db() as conn:
            repo = ReviewsRepo(ctx, conn)
            repo.expire_old()
            rows = repo.list(None if status == "all" else status)
            found = found_map(conn)
            from jobagent.web.actions import match_for

            scores = {r["job_id"]: (match_for(ctx, conn, r["job_id"]) or {}).get("score") for r in rows}
        out = [{**review_row(r), "score": scores.get(r["job_id"]), "found_at": found.get(r["job_id"])} for r in rows]
        safe = sum(1 for r in out if r["status"] == "pending" and r["safe"])
        return _plain({"rows": list(reversed(out)), "status": status, "safe": safe})

    @api.get("/reviews/{review_id}")
    def review(review_id: str) -> dict[str, Any]:
        with db() as conn:
            try:
                r = ReviewsRepo(ctx, conn).get(review_id)
            except ValueError:
                r = None
            m = actions.match_for(ctx, conn, r["job_id"]) if r else None
        if r is None:
            raise HTTPException(404, "No such review")
        p = r["packet"]
        p["flags"] = [flagged(a) for a in p.get("answers") or []]
        shot = p.get("screenshot")
        return _plain(
            {
                "r": {k: v for k, v in r.items() if k != "packet"},
                "p": p,
                "m": m,
                "expiry_days": ctx.app.apply.approval_expiry_days,
                "screenshot": f"/files?path={shot}" if shot and queries.safe_file(ctx, shot) else None,
            }
        )

    @api.post("/reviews/{review_id}/approve", **post)
    def approve(review_id: str) -> dict[str, Any]:
        with db() as conn:
            try:
                r = ReviewsRepo(ctx, conn).approve(review_id, ctx.app.apply.approval_expiry_days)
            except (KeyError, ValueError) as exc:
                return done(str(exc), "bad")
            actions.label_from_review(ctx, conn, r["job_id"], "apply")
        state = runner.send()
        title = r["packet"]["job"].get("title")
        return done(f"Approved: {title}. " + SENDING[state], "warn" if state == "paused" else "good")

    @api.post("/reviews/{review_id}/decline", **post)
    def decline(review_id: str, body: dict = Body(default={})) -> dict[str, Any]:  # noqa: B008
        note = str(body.get("note", "")).strip() or None
        with db() as conn:
            try:
                r = ReviewsRepo(ctx, conn).decline(review_id, note, job_status="SKIPPED")
            except (KeyError, ValueError) as exc:
                return done(str(exc), "bad")
            actions.label_from_review(ctx, conn, r["job_id"], "skip")
        title = r["packet"]["job"].get("title")
        return done(f"Declined: {title}. Nothing is sent; the job is skipped and won't come back.")

    @api.post("/reviews/{review_id}/answers/{index}", **post)
    def edit_answer(review_id: str, index: int, body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        with db() as conn:
            try:
                ReviewsRepo(ctx, conn).edit_answer(review_id, index, str(body.get("value", "")))
            except (KeyError, ValueError) as exc:
                return done(str(exc), "bad")
        return done("Answer changed. Check the rest, then approve.")

    @api.post("/reviews/approve-safe", **post)
    def approve_safe() -> dict[str, Any]:
        with db() as conn:
            repo = ReviewsRepo(ctx, conn)
            repo.expire_old()
            ok = [
                repo.approve(r["id"], ctx.app.apply.approval_expiry_days)
                for r in repo.list("pending")
                if is_safe(r["packet"])
            ]
            for r in ok:
                actions.label_from_review(ctx, conn, r["job_id"], "apply")
        if not ok:
            return done("Nothing to approve: every pending review has something to check.", "warn")
        state = runner.send()
        msg = f"Approved {len(ok)} review(s) with nothing to check. " + SENDING[state].replace(" it", " them")
        return done(msg, "warn" if state == "paused" else "good")

    # ------------------------------------------------------------------ Questions

    @api.get("/questions")
    def questions() -> dict[str, Any]:
        with db() as conn:
            rows = actions.pending_questions(ctx, conn)
            jobs = actions.waiting_jobs(ctx, conn)
            ready = actions.ready_to_retry(ctx, conn)
            names = {
                r["job_id"]: dict(r)
                for r in conn.execute(
                    "SELECT job_id, title, company, created_at FROM jobs WHERE user_id = ?", (ctx.user_id,)
                )
            }
        for q in rows:
            for j in q["jobs"]:
                j["found_at"] = (names.get(j["job_id"]) or {}).get("created_at")
        return _plain(
            {
                "rows": rows,
                "jobs": jobs,
                "ready": [names[i] for i in ready if i in names],
                "unsuggested": sum(1 for q in rows if not q["best_guess"]),
            }
        )

    @api.post("/questions/suggest", **post)
    def suggest() -> dict[str, Any]:
        try:
            runner.start("suggest")
        except ValueError as exc:
            return done(str(exc), "bad")
        return done("Looking for suggestions: your earlier answers first, then your profile. They appear here.")

    @api.post("/questions/{pending_id}/answer", **post)
    def answer(pending_id: str, body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        with db() as conn:
            waiting = actions.jobs_on_question(ctx, conn, pending_id)
            try:
                final, _n = actions.answer_question(ctx, conn, pending_id, str(body.get("value", "")))
            except (KeyError, ValueError) as exc:
                return done(str(exc), "bad")
            ready = actions.ready_to_retry(ctx, conn, waiting)
        msg = f'Saved "{final}" and remembered it.'
        if ready:
            state = runner.prepare(*ready)
            msg += f" {len(ready)} job(s) have all their answers: " + PREPARING[state]
        if len(ready) < len(waiting):
            msg += f" {len(waiting) - len(ready)} job(s) still wait on other questions."
        return done(msg)

    @api.get("/answers")
    def answers() -> dict[str, Any]:
        with db() as conn:
            return {"answers": actions.answers_list(ctx, conn)}

    @api.post("/answers/{ans_id}", **post)
    def answer_edit(ans_id: str, body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        with db() as conn:
            try:
                return done(actions.answer_edit(ctx, conn, ans_id, body))
            except (KeyError, ValueError) as exc:
                return done(str(exc), "bad")

    @api.post("/answers/{ans_id}/delete", **post)
    def answer_delete(ans_id: str) -> dict[str, Any]:
        from jobagent.qa.memory import AnswersRepo

        with db() as conn:
            ok = AnswersRepo(ctx, conn).delete(ans_id)
        return done(
            "Deleted. The agent will ask you next time." if ok else "That answer doesn't exist any more.",
            "good" if ok else "bad",
        )

    @api.post("/questions/prepare-ready", **post)
    def prepare_ready() -> dict[str, Any]:
        with db() as conn:
            ready = actions.ready_to_retry(ctx, conn)
        if not ready:
            return done("No answered jobs waiting.", "bad")
        state = runner.prepare(*ready)
        return done(f"{len(ready)} answered job(s): " + PREPARING[state], "warn" if state == "paused" else "good")

    @api.post("/questions/{pending_id}/undecide", **post)
    def undecide(pending_id: str) -> dict[str, Any]:
        with db() as conn:
            try:
                n = actions.undecide_jobs(ctx, conn, pending_id)
            except (KeyError, ValueError) as exc:
                return done(str(exc), "bad")
        return done(f"{n} job(s) moved back to Matches (Needs your call); their questions are closed.")

    @api.post("/questions/job/{job_id}/give-up", **post)
    def job_give_up(job_id: str) -> dict[str, Any]:
        with db() as conn:
            try:
                actions.give_up_job(ctx, conn, job_id)
            except KeyError as exc:
                return done(str(exc), "bad")
        return done("Won't apply to that job; its questions are closed.")

    @api.post("/questions/job/{job_id}/undecide", **post)
    def job_undecide(job_id: str) -> dict[str, Any]:
        with db() as conn:
            try:
                actions.undecide_job(ctx, conn, job_id)
            except KeyError as exc:
                return done(str(exc), "bad")
        return done("Moved back to Matches (Needs your call); its questions are closed.")

    @api.post("/questions/{pending_id}/give-up", **post)
    def give_up(pending_id: str) -> dict[str, Any]:
        with db() as conn:
            try:
                n = actions.give_up_jobs(ctx, conn, pending_id)
            except KeyError as exc:
                return done(str(exc), "bad")
        return done(f"Won't apply to {n} job(s) waiting on that question.")

    # ------------------------------------------------------------------ Applications, runs, reports

    STATUSES = ["SUBMITTED", "AWAITING_APPROVAL", "APPROVED", "WAITING_FOR_USER", "FAILED", "HELD"]
    STATUSES += ["APPLIED_ELSEWHERE", "ABANDONED", "NEEDS_REVIEW"]

    @api.get("/applications")
    def applications(status: str = "", q: str = "", every: bool = False) -> dict[str, Any]:
        with db() as conn:
            rows = queries.applications(ctx, conn, status=status or None, q=q or None, every=every)
            found = found_map(conn)
        for a in rows:
            a["found_at"] = found.get(a["job_id"])
        return _plain({"rows": rows, "statuses": STATUSES})

    @api.get("/applications/{app_id}")
    def application(app_id: str) -> dict[str, Any]:
        from jobagent.apply.steps import StepsRepo, by_application

        with db() as conn:
            a = queries.application(ctx, conn, app_id)
            steps = StepsRepo(ctx, conn).for_app(app_id)
        if a is None:
            raise HTTPException(404, "No such application")
        shot = a.get("screenshot_path")
        return _plain(
            {
                "a": a,
                "steps": steps,
                "trip": by_application(steps)[0] if steps else None,
                "screenshot": f"/files?path={shot}" if shot and queries.safe_file(ctx, shot) else None,
            }
        )

    @api.get("/runs")
    def runs(kind: str = "") -> dict[str, Any]:
        with db() as conn:
            rows = queries.runs(ctx, conn, kind=kind or None)
            kinds = queries.run_kinds(ctx, conn)
        return _plain({"rows": rows, "kinds": kinds})

    @api.get("/reports")
    def reports(day: str = "", span: int = 14) -> dict[str, Any]:
        from jobagent.apply.daily_stats import COLUMNS, by_target, daily_stats, totals
        from jobagent.bench.gate import load_state

        days = queries.reports(ctx)
        day = day or (days[0] if days else "")
        span = span if span in (7, 14, 30) else 14
        with db() as conn:
            stats = daily_stats(ctx, conn, span)
            targets = by_target(ctx, conn, span)
        return _plain(
            {
                "days": days,
                "day": day,
                "body": queries.report_html(ctx, day) if day else None,
                "benches": queries.bench_reports(ctx),
                "gate": load_state(ctx),
                "stats": stats,
                "cols": COLUMNS,
                "totals": totals(stats),
                "span": span,
                "targets": targets,
            }
        )

    # ------------------------------------------------------------------ Profile

    @api.get("/profile/title-suggestions")
    def title_suggestions() -> dict[str, Any]:
        with db() as conn:
            return {"titles": actions.title_suggestions(ctx, conn)}

    @api.get("/profile")
    def profile() -> dict[str, Any]:
        from jobagent.profile.store import load_profile
        from jobagent.web import profile as pf

        error, search = None, {"targets": [], "never_apply_to": [], "sites": [], "experience_levels": []}
        try:
            search = pf.view(ctx)
        except ValueError as exc:
            error = str(exc)
        try:
            prof = load_profile(ctx)
        except ValueError as exc:
            prof, error = None, (error or "") + f" profile.json: {exc}"
        files = pf.resume_files(ctx)
        for f in files:
            f["url"] = f"/files?path={f['path']}"
        cur = runner.current
        return _plain(
            {
                "profile": prof,
                "search": search,
                "error": error,
                "resumes": files,
                "uploaded": pf.resume_names(ctx),
                "extras": pf.read_extras(ctx),
                "render": pf.render_status(ctx),
                "workplaces": pf.WORKPLACES,
                "current": {"kind": cur.kind, "started_at": cur.started_at} if cur else None,
            }
        )

    def profile_change(fn: Callable[[], Any], ok: str) -> dict[str, Any]:
        from jobagent.web.profile import ProfileFormError

        try:
            fn()
        except (ProfileFormError, ValueError) as exc:
            return done(f"Not saved: {exc}", "bad")
        return done(ok)

    @api.post("/profile/target", **post)
    def profile_target(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.web import profile as pf

        target = dict(body.get("target") or {})
        msg = f"Job target {str(target.get('name', '')).strip()!r} saved. The next search uses it."
        return profile_change(lambda: pf.save_target(ctx, str(body.get("original", "")), target), msg)

    @api.post("/profile/target/enabled", **post)
    def profile_target_enabled(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.web import profile as pf

        name, on = str(body.get("name", "")), bool(body.get("enabled"))
        msg = f"Job target {name!r} turned {'on' if on else 'off'}."
        return profile_change(lambda: pf.set_enabled(ctx, name, on), msg)

    @api.post("/profile/target/delete", **post)
    def profile_target_delete(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.web import profile as pf

        name = str(body.get("name", ""))
        return profile_change(lambda: pf.delete_target(ctx, name), f"Job target {name!r} removed.")

    @api.post("/profile/never-apply", **post)
    def profile_never_apply(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.web import profile as pf

        companies = body.get("companies") or []
        return profile_change(lambda: pf.save_never_apply(ctx, companies), "Companies to never apply to saved.")

    @api.post("/profile/resume/upload", **post)
    async def profile_upload(file: UploadFile = File(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.web import profile as pf

        content = await file.read(pf.MAX_UPLOAD + 1)
        try:
            path = pf.save_upload(ctx, file.filename or "", content)
        except pf.ProfileFormError as exc:
            return done(f"Not uploaded: {exc}", "bad")
        return done(f"Uploaded {path.name}. Pick it for a job target, or import it as your profile.")

    @api.post("/profile/resume/import", **post)
    def profile_import(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.web import profile as pf

        name = str(body.get("name", ""))
        return profile_change(
            lambda: runner.start("import_resume", [str(pf.resume_path(ctx, name))]),
            f"Importing {name} into your profile (a minute or two; progress on Today). Review it here, then approve.",
        )

    @api.post("/profile/resume/render", **post)
    def profile_render() -> dict[str, Any]:
        return profile_change(lambda: runner.start("render"), "Rendering your resume from your profile (DOCX and PDF).")

    @api.post("/profile/resume/edit", **post)
    def profile_resume_edit(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.profile.edits import EditError, edit

        index = body.get("index")
        try:
            said = edit(
                ctx,
                str(body.get("section", "")),
                body.get("value"),
                int(index) if index is not None else None,
                remove=bool(body.get("remove")),
            )
        except (EditError, ValueError) as exc:
            return done(f"Not saved: {exc}", "bad")
        return done(said)

    @api.post("/profile/approve", **post)
    def profile_approve() -> dict[str, Any]:
        from jobagent.profile.store import approve_profile

        return profile_change(lambda: approve_profile(ctx), "Profile approved.")

    @api.post("/profile/extras", **post)
    def profile_extras(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.web import profile as pf

        def go() -> None:
            pf.save_extras(ctx, str(body.get("text", "")))
            if body.get("apply"):
                runner.start("apply_extras")

        applying = " and being applied to your profile (progress on Today)."
        msg = "Corrections saved" + (applying if body.get("apply") else ".")
        return profile_change(go, msg)

    # ------------------------------------------------------------------ Settings (docs/15)

    def reload() -> None:
        if hasattr(ctx, "reload"):
            ctx.reload()  # the web UI and its refill loop follow the page at once

    def plain_ctx() -> UserContext:
        return ctx.current if hasattr(ctx, "current") else ctx

    @api.get("/settings")
    def settings_view() -> dict[str, Any]:
        from jobagent.core.user_settings import view
        from jobagent.llm.roles import check_roles

        return {**view(plain_ctx()), "problems": check_roles(plain_ctx())}

    @api.post("/settings", **post)
    def settings_save(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.config import PROJECT_ROOT
        from jobagent.core.user_settings import SettingsError, save_settings

        try:
            changed = save_settings(
                plain_ctx(), root or PROJECT_ROOT, dict(body.get("changes") or {}), list(body.get("reset") or [])
            )
        except SettingsError as exc:
            return done(f"Not saved: {exc}", "bad")
        reload()
        if not changed:
            return done("Nothing changed.", "warn")
        return done(f"Saved {len(changed)} setting{'s' if len(changed) != 1 else ''}. Runs started from now use them.")

    @api.post("/time-zone", **post)
    def time_zone_report(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        """The web app sends the browser's time zone; it's saved only when none is set (Settings or .env)."""
        from jobagent.config import PROJECT_ROOT
        from jobagent.core.clock import time_zone_source, valid_time_zone
        from jobagent.core.user_settings import SettingsError, save_settings

        zone = str(body.get("time_zone") or "").strip()
        if time_zone_source(plain_ctx().app.daily.time_zone)[1] != "none":
            return {"saved": False}
        if not valid_time_zone(zone):
            return {"saved": False}
        try:
            save_settings(plain_ctx(), root or PROJECT_ROOT, {"daily.time_zone": zone})
        except SettingsError:
            return {"saved": False}
        reload()
        return {"saved": True, "time_zone": zone}

    @api.post("/settings/env", **post)
    def settings_env(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.core.user_settings import SettingsError, set_env

        values = {str(k): (None if v is None else str(v)) for k, v in dict(body.get("values") or {}).items()}
        try:
            changed = set_env(plain_ctx(), values)
        except SettingsError as exc:
            return done(f"Not saved: {exc}", "bad")
        try:
            reload()
        except Exception as exc:  # e.g. a model left without provider/
            return done(f"Saved, but the settings don't load: {exc}", "bad")
        if not changed:
            return done("Nothing changed.", "warn")
        return done("Saved. Runs started from now use it.")

    @api.post("/settings/test-model", **post)
    def settings_test(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.core.user_settings import test_model

        r = test_model(plain_ctx(), role=body.get("role"), model=body.get("model"), key=body.get("key"))
        if r.get("model") and not body.get("key"):  # a saved key: the sidebar shows a failure until it passes
            from jobagent.web.setup import record_model_test

            record_model_test(plain_ctx(), r["model"], bool(r["ok"]), r["message"])
        return done(r["message"], "good" if r["ok"] else "bad", result=r)

    # ------------------------------------------------------------------ Job Agent Chrome

    @api.get("/browser/status")
    def browser_status() -> dict[str, Any]:
        from jobagent.browser.chrome import status
        from jobagent.profile.linkedin import load_linkedin
        from jobagent.web.setup import forget_chrome

        synced = load_linkedin(plain_ctx())
        forget_chrome()  # the sidebar checks again on its next poll
        return {**status(plain_ctx().app.browser.cdp_url), "profile_url": synced[0].file if synced else None}

    @api.post("/browser/open", **post)
    def browser_open(body: dict = Body(...)) -> dict[str, Any]:  # noqa: B008
        from jobagent.browser.chrome import ChromeError, open_tab
        from jobagent.profile.linkedin import load_linkedin

        pages = {
            "feed": "https://www.linkedin.com/feed/",
            "jobs": "https://www.linkedin.com/jobs/",
            "applied": "https://www.linkedin.com/my-items/saved-jobs/?cardType=APPLIED",
            "messages": "https://www.linkedin.com/messaging/",
        }
        url = str(body.get("url") or "")
        if body.get("page") == "profile":
            synced = load_linkedin(plain_ctx())
            url = synced[0].file if synced and synced[0].file else "https://www.linkedin.com/in/me/"
        elif body.get("page"):
            url = pages.get(str(body["page"]), "")
        try:
            open_tab(plain_ctx().app.browser.cdp_url, url)
        except ChromeError as exc:
            return done(str(exc), "bad")
        return done("Opened in Job Agent Chrome. Switch to that window.")

    # ------------------------------------------------------------------ Resume vs LinkedIn

    @api.get("/profile/linkedin")
    def linkedin_compare() -> dict[str, Any]:
        from jobagent.profile.compare import compare

        try:
            out = compare(plain_ctx())
        except ValueError as exc:
            return {"ready": False, "items": [], "error": redact(str(exc))}
        cur = runner.current
        out["running"] = cur.kind if cur and cur.kind in ("linkedin_sync", "linkedin_fill") else None
        return out

    @api.post("/profile/linkedin/sync", **post)
    def linkedin_sync() -> dict[str, Any]:
        return profile_change(
            lambda: runner.start("linkedin_sync"),
            "Reading your LinkedIn profile in Job Agent Chrome (read-only, a few minutes). The list updates when done.",
        )

    @api.post("/profile/linkedin/{item_id}/copy", **post)
    def linkedin_copy(item_id: str) -> dict[str, Any]:
        from jobagent.profile.compare import copy_to_profile

        try:
            msg = copy_to_profile(plain_ctx(), item_id)
        except ValueError as exc:
            return done(f"Not copied: {exc}", "bad")
        return done(msg)

    @api.post("/profile/linkedin/{item_id}/keep", **post)
    def linkedin_keep(item_id: str, body: dict = Body(default={})) -> dict[str, Any]:  # noqa: B008
        from jobagent.profile.compare import keep_different

        keep = bool(body.get("keep", True))
        keep_different(plain_ctx(), item_id, keep)
        return done("Kept as it is; hidden from this list." if keep else "Back in the list.")

    @api.post("/profile/linkedin/kept/reset", **post)
    def linkedin_kept_reset() -> dict[str, Any]:
        from jobagent.profile.compare import reset_kept

        reset_kept(plain_ctx())
        return done("Every difference you kept is listed again.")

    @api.get("/profile/linkedin/{item_id}/form")
    def linkedin_form(item_id: str) -> dict[str, Any]:
        from jobagent.profile.compare import edit_form, find
        from jobagent.profile.linkedin import load_linkedin

        synced = load_linkedin(plain_ctx())
        try:
            item = find(plain_ctx(), item_id)
        except ValueError as exc:
            raise HTTPException(404, str(exc)) from None
        if synced is None or item["resume"] is None:
            raise HTTPException(400, "Nothing from your resume to put on LinkedIn.")
        return edit_form(item, synced[0].file or "https://www.linkedin.com/in/me/")

    @api.post("/profile/linkedin/{item_id}/fill", **post)
    def linkedin_fill(item_id: str) -> dict[str, Any]:
        return profile_change(
            lambda: runner.start("linkedin_fill", [item_id]),
            "Opening the LinkedIn form in Job Agent Chrome and filling it in. Check it there and click Save yourself.",
        )

    return api
