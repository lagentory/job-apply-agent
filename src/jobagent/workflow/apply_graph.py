"""The per-job Easy Apply graph (tech-design 10 §5-7, 13 §4-5).

open -> decide -> (ask_user)* -> fill -> advance -> decide ... -> gate -> (confirm) -> (submit) -> record

- Only serializable data is in the state (checkpointed per thread `user:run:job` in data/checkpoints.db).
  The browser page object, the question-answering context and the resume live in a Runtime registered for
  the thread and looked up by nodes, never checkpointed.
- Each question only you can answer is one `interrupt()` in `ask_user`; the runner shows it through the
  UserChannel (terminal) and resumes the thread with your reply. Skipping parks the question
  (pending_questions) and the job waits (WAITING_FOR_USER); its answers so far are remembered.
- A validation error sends the step back to `decide` for the fields in error, at most `max_error_rounds`
  times, then FAILED.
- On the review page the job becomes READY_TO_SUBMIT and the gate decides by mode:
  dry_run: HELD with a screenshot ("would submit"), the draft discarded.
  review: the hard checks (apply/submit.py) must pass, then `confirm` shows you the summary (one interrupt);
          only the reply "submit" goes on, anything else holds the job.
  auto: the hard checks pass and nothing needs review (model-written text, low confidence, unrated tailored
        resume) -> submit without asking; otherwise it falls back to review.
  prepare: the hard checks pass -> a review packet is saved (apply/review.py), the draft discarded:
           AWAITING_APPROVAL. Nothing waits for you while the browser is open.
  approved: the submit pass for a packet you approved. Your approved values are pinned while filling; it submits
            only when the answers hash equals the approved one, else a new packet lists the changes.
- `submit` re-checks the daily cap, gets a one-time token for the page showing and clicks Submit through
  EasyApplyModal.submit, then waits for LinkedIn's confirmation: SUBMITTED, or FAILED (never retried).
"""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphInterrupt, GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from playwright.sync_api import Error as PlaywrightError

from jobagent.apply.decide import Decision, decide_field
from jobagent.apply.repo import ApplyRepo
from jobagent.apply.review import FILE_TYPES, ReviewsRepo, answer_key, answers_hash, build_packet, changes
from jobagent.apply.steps import StepRecorder
from jobagent.apply.submit import check_gate, review_summary
from jobagent.browser.forms import ExtractedField, to_form_field
from jobagent.browser.guards import DailyCap
from jobagent.browser.pages.easy_apply import NO_EASY_APPLY, EasyApplyError, EasyApplyModal, SubmitNotAllowedError
from jobagent.core.ids import thread_id
from jobagent.core.interfaces import Question
from jobagent.observability import telemetry
from jobagent.qa.pipeline import QAContext, record_user_answer
from jobagent.qa.suggest import history_suggestion
from jobagent.qa.types import AnswerResult, JobContext, map_to_field

MAX_PAGES = 15
RECURSION_LIMIT = 400


class ApplyState(TypedDict, total=False):
    user_id: str
    run_id: str
    job_id: str
    mode: str
    job: dict[str, Any]  # title, company, url, description
    app_id: str
    step: dict[str, Any]  # StepInfo
    pages_seen: int
    error_rounds: int
    stuck_rounds: int  # Next/Review clicked, no error shown, still the same step
    decisions: list[dict[str, Any]]  # this step's Decision dicts
    pending: list[int]  # indexes into decisions still waiting for you
    answers: list[dict[str, Any]]  # every value used, across steps
    result: str  # final job status
    reason: str
    screenshot: str | None
    summary: str  # what you confirm in review mode
    approved: str  # "you" | "auto": cleared to submit


@dataclass
class Runtime:
    modal: EasyApplyModal
    qa: QAContext
    repo: ApplyRepo
    resume: Path | None
    max_error_rounds: int = 2
    capture: Callable[[str], list[Path]] = field(default=lambda label: [])
    cover_letter: Path | None = None  # tailored cover letter for this job, uploaded when a form asks for one
    cap: DailyCap | None = None  # submissions per day (review/auto)
    auto_confidence: float = 0.8
    allow_generated_text_auto: bool = False
    confirmation_timeout_s: float = 20.0
    tailored: bool = False  # `resume` is this job's tailored resume
    tailoring_rating: str | None = None  # your rating of it (better | same | worse), if any
    reviews: ReviewsRepo | None = None  # prepare / approved modes
    approved_review: dict[str, Any] | None = None  # approved mode: the review row (id, packet, answers_hash)
    pinned: dict[str, str] = field(default_factory=dict)  # approved mode: question key -> approved value
    steps: StepRecorder | None = None  # per-step log (app_steps); None = not recorded


RUNTIMES: dict[str, Runtime] = {}


def _has_rt(config) -> bool:
    return config.get("configurable", {}).get("thread_id") in RUNTIMES


def _rt(config) -> Runtime:
    return RUNTIMES[config["configurable"]["thread_id"]]


def _job_ctx(state: ApplyState) -> JobContext:
    j = state["job"]
    return JobContext(
        company=j.get("company"), title=j.get("title"), description=j.get("description"), job_id=state["job_id"]
    )


# ------------------------------------------------------------------ nodes


def open_node(state: ApplyState, config) -> dict:
    rt = _rt(config)
    rt.repo.set_status(state["job_id"], "APPLYING")
    app_id = state.get("app_id") or rt.repo.start(state["job_id"], state["mode"])
    try:
        step = rt.modal.open(state["job"]["url"])
    except EasyApplyError as exc:
        if "already applied" in str(exc):
            return {"app_id": app_id, "result": "APPLIED_ELSEWHERE", "reason": str(exc)}
        if str(exc).startswith(NO_EASY_APPLY):  # the agent can't apply here: skipped, never tried again
            rt.repo.mark_no_easy_apply(state["job_id"])
            return {"app_id": app_id, "result": "SKIPPED", "reason": str(exc)}
        return {"app_id": app_id, "result": "FAILED", "reason": str(exc)}
    fresh = {"pages_seen": 1, "error_rounds": 0, "stuck_rounds": 0, "answers": []}
    return {"app_id": app_id, "step": asdict(step), **fresh}


def decide_node(state: ApplyState, config) -> dict:
    rt = _rt(config)
    fields = rt.modal.fields()
    retry = state.get("error_rounds", 0) > 0
    decisions: list[Decision] = []
    for f in fields:
        key = answer_key({"question": f.label, "type": f.type})
        if rt.pinned and f.type not in FILE_TYPES and key in rt.pinned and not f.error:
            value = rt.pinned[key]
            if f.current_value and " ".join(f.current_value.split()) == " ".join(value.split()):
                decisions.append(Decision(f.as_dict(), "keep", f.current_value, "linkedin"))
            else:
                decisions.append(
                    Decision(f.as_dict(), "fill", value, "approved", confidence=1.0, reason="You approved this value.")
                )
            continue
        if retry and not f.error:
            action = "keep" if f.current_value else "skip"
            decisions.append(Decision(f.as_dict(), action, f.current_value, "linkedin" if f.current_value else None))
            continue
        decisions.append(
            decide_field(f, rt.qa, _job_ctx(state), resume=rt.resume, force=retry, cover_letter=rt.cover_letter)
        )
    for d in decisions:
        if d.action == "ask" and d.field["type"] in ("file", "resume"):
            return {"result": "FAILED", "reason": f"{d.field['label'] or 'file'}: {d.reason}"}
    pending = [i for i, d in enumerate(decisions) if d.action == "ask"]
    return {"decisions": [d.as_dict() for d in decisions], "pending": pending}


def ask_user_node(state: ApplyState, config) -> dict:
    rt = _rt(config)
    pending = list(state["pending"])
    decisions = [dict(d) for d in state["decisions"]]
    i = pending[0]
    d = decisions[i]
    f = ExtractedField(**d["field"])
    fld = to_form_field(f)
    reply = interrupt(
        {
            "job_id": state["job_id"],
            "question": f.label,
            "type": f.type,
            "options": f.options,
            "best_guess": d.get("best_guess"),
            "reason": d.get("reason"),
            "error": f.error,
        }
    )
    if reply is None or not str(reply).strip():
        # Park this question and the rest of this step's open ones: you answer them together, not one per run.
        for j in pending:
            guess, note = decisions[j].get("best_guess"), decisions[j].get("reason")
            if not guess:  # your earlier answer to a similar question, offered for you to confirm
                with contextlib.suppress(Exception):
                    hit = history_suggestion(rt.qa, to_form_field(ExtractedField(**decisions[j]["field"])))
                    if hit:
                        guess, note = hit
            elif note:
                note = f"Suggested by the model: {note}"
            rt.repo.park(state["job_id"], decisions[j]["field"], guess, note if guess else None)
        more = f" (+{len(pending) - 1} more on this step)" if len(pending) > 1 else ""
        return {"result": "WAITING_FOR_USER", "reason": f"You skipped: {f.label}{more}"}
    final = map_to_field(reply, fld)
    if final is None:  # doesn't fit the field: ask again (the loop comes back here)
        d["reason"] = f"'{reply}' doesn't fit this field ({', '.join(f.options) or f.type}). {d.get('reason') or ''}"
        decisions[i] = d
        return {"decisions": decisions}
    res = AnswerResult(
        **(
            d.get("answer")
            or {"question": f.label, "canonical_key": None, "category": None, "value": None, "source": None}
        )
    )
    # Remembered (by key when the classifier ran, else by exact question text): not asked again next time.
    record_user_answer(rt.qa, fld, res, final, job=_job_ctx(state))
    d.update(action="fill", value=final, source="user", confidence=1.0)
    decisions[i] = d
    return {"decisions": decisions, "pending": pending[1:]}


def fill_node(state: ApplyState, config) -> dict:
    rt = _rt(config)
    answers = list(state.get("answers", []))
    title = state.get("step", {}).get("title", "")
    for d in state["decisions"]:
        f = ExtractedField(**d["field"])
        if d["action"] == "fill" and d["value"] is not None:
            rt.modal.fill(f, d["value"])
        elif d["action"] == "upload" and d["value"]:
            rt.modal.upload(Path(d["value"]))
        if d["action"] in ("fill", "upload", "keep"):
            answers.append(
                {
                    "step": title,
                    "question": f.label,
                    "type": f.type,
                    "options": list(f.options),
                    "value": d["value"],
                    "source": d["source"],
                    "confidence": d.get("confidence"),
                    "evidence": d.get("evidence", []),
                    "action": d["action"],
                }
            )
    return {"answers": answers}


def advance_node(state: ApplyState, config) -> dict:
    rt = _rt(config)
    pages = state.get("pages_seen", 1)
    if pages >= MAX_PAGES:
        return {"result": "FAILED", "reason": f"more than {MAX_PAGES} pages: stopped"}
    before = state.get("step", {})
    step = rt.modal.next()
    errors = rt.modal.errors() if not step.is_review else []
    if errors:
        rounds = state.get("error_rounds", 0) + 1
        if rounds > rt.max_error_rounds:
            msg = "; ".join(f"{e.label}: {e.error}" for e in errors)
            return {"result": "FAILED", "reason": f"LinkedIn still rejects: {msg}", "step": asdict(step)}
        return {"error_rounds": rounds, "step": asdict(step)}
    moved = step.is_review or step.page != before.get("page") or step.title != before.get("title")
    if not moved:  # same page number and title: did the fields change (a new step that looks the same)?
        seen = [(d["field"].get("ref"), d["field"].get("label")) for d in state.get("decisions", [])]
        moved = [(f.ref, f.label) for f in rt.modal.fields()] != seen
    if not moved:
        # LinkedIn kept the step but showed no error we can read (e.g. unlabeled required dropdowns): stop
        # after a few tries instead of clicking Next forever.
        stuck = state.get("stuck_rounds", 0) + 1
        if stuck > rt.max_error_rounds:
            return {
                "result": "FAILED",
                "reason": f"'{step.title}' did not move on after {stuck} tries and shows no error the agent can "
                "read (likely a required field it can't see). Finish this one by hand.",
                "step": asdict(step),
            }
        return {"step": asdict(step), "error_rounds": 0, "stuck_rounds": stuck}
    return {"step": asdict(step), "error_rounds": 0, "stuck_rounds": 0, "pages_seen": pages + 1}


def approval_matches(answers: list[dict[str, Any]], approved_review: dict[str, Any] | None) -> bool:
    """Send only what you approved: an approved review exists and the form's answers hash to the approved ones."""
    return bool(approved_review) and answers_hash(answers) == approved_review.get("answers_hash")


def gate_node(state: ApplyState, config) -> dict:
    """On the review page: READY_TO_SUBMIT, screenshot, then hold (dry run), ask you (review) or clear (auto)."""
    rt = _rt(config)
    rt.repo.set_status(state["job_id"], "READY_TO_SUBMIT")
    shots = rt.capture("review-page")
    png = next((str(p) for p in shots if str(p).endswith(".png")), None)
    if state["mode"] == "dry_run":
        return {"result": "HELD", "reason": "dry run: filled to the review page; would submit", "screenshot": png}
    check = check_gate(
        {**state, "mode": "review"} if state["mode"] == "prepare" else state,
        status=rt.repo.status(state["job_id"]),
        errors=[f"{e.label}: {e.error}" for e in rt.modal.errors()],
        cap=rt.cap,
        auto_confidence=rt.auto_confidence,
        allow_generated_text_auto=rt.allow_generated_text_auto,
        tailored=rt.resume if rt.tailored else None,
        tailoring_rating=rt.tailoring_rating,
    )
    if not check.ok:
        return {"result": "HELD", "reason": "not submitted: " + "; ".join(check.blocked), "screenshot": png}
    if state["mode"] == "prepare":
        return _save_packet(state, rt, check.needs_review, png, None)
    if state["mode"] == "approved":
        ap = rt.approved_review
        if approval_matches(state.get("answers", []), ap):
            return {"approved": "approved", "screenshot": png}
        diff = changes(ap["packet"]["answers"], state.get("answers", [])) if ap else ["no valid approval found"]
        return _save_packet(state, rt, check.needs_review, png, diff or ["the answers differ"])
    if state["mode"] == "auto" and not check.needs_review:
        return {"approved": "auto", "screenshot": png}
    used = rt.cap.used_today() if rt.cap else 0
    summary = review_summary(state, resume=rt.resume, check=check, used_today=used, cap=rt.cap.cap if rt.cap else 0)
    return {"summary": summary, "screenshot": png}


def _save_packet(state: ApplyState, rt: Runtime, needs_review: list[str], png: str | None, diff) -> dict:
    if rt.reviews is None:
        return {"result": "HELD", "reason": "no review store configured", "screenshot": png}
    packet = build_packet(
        state, resume=rt.resume, tailored=rt.tailored, needs_review=needs_review, screenshot=png, changed=diff
    )
    rid = rt.reviews.create(state["job_id"], state.get("app_id"), packet)
    why = "changed since you approved, review again" if diff else "ready for your review"
    return {
        "result": "AWAITING_APPROVAL",
        "reason": f"{why}: jobagent review show {rid[:8]} (nothing sent)",
        "screenshot": png,
    }


def confirm_node(state: ApplyState, config) -> dict:
    """Review mode (or auto falling back): you read the summary; only "submit" sends the application."""
    reply = interrupt({"kind": "confirm", "job_id": state["job_id"], "summary": state["summary"]})
    if str(reply or "").strip().lower() == "submit":
        return {"approved": "you"}
    return {"result": "HELD", "reason": "you held it at the review page (nothing sent)"}


def submit_node(state: ApplyState, config) -> dict:
    rt = _rt(config)
    if rt.cap is not None and rt.cap.remaining() == 0:
        if state["mode"] == "approved":  # your approval stays for the next run
            reason = f"daily cap reached ({rt.cap.cap}); stays approved for the next run"
            return {"result": "APPROVED", "reason": reason}
        return {"result": "HELD", "reason": f"daily application cap reached ({rt.cap.cap}); not submitted"}
    try:
        token = rt.modal.issue_token(state["user_id"], state["job_id"])
        sent = rt.modal.submit(token, timeout_s=rt.confirmation_timeout_s)
    except SubmitNotAllowedError as exc:  # nothing was clicked
        return {"result": "HELD", "reason": f"not submitted: {exc}"}
    except Exception as exc:  # noqa: BLE001  the click may have happened: never retried
        _use_approval(rt, state)
        return {"result": "FAILED", "reason": f"submit failed: {exc}; check the job on LinkedIn before retrying"}
    _use_approval(rt, state)
    shots = rt.capture("submitted" if sent else "submit-unconfirmed")
    png = next((str(p) for p in shots if str(p).endswith(".png")), state.get("screenshot"))
    who = {"you": "you approved", "approved": "you approved earlier"}.get(state.get("approved") or "", "auto mode")
    if sent:
        return {"result": "SUBMITTED", "reason": f"submitted ({who}); LinkedIn confirmed", "screenshot": png}
    return {
        "result": "FAILED",
        "reason": f"clicked Submit ({who}) but no confirmation within {rt.confirmation_timeout_s:g}s; "
        "not retried: check the job on LinkedIn",
        "screenshot": png,
    }


def _use_approval(rt: Runtime, state: ApplyState) -> None:
    """An approval is spent once Submit was clicked, whatever happened next (never submitted twice)."""
    if state.get("approved") == "approved" and rt.approved_review and rt.reviews is not None:
        rt.reviews.mark_used(rt.approved_review["id"])


def record_node(state: ApplyState, config) -> dict:
    rt = _rt(config)
    result = state.get("result") or "FAILED"
    submitted = result == "SUBMITTED"
    try:
        rt.modal.close_confirmation() if submitted else rt.modal.discard()
    except Exception as exc:  # noqa: BLE001  closing is best effort; the result is what matters
        state_reason = f"{state.get('reason', '')} (could not discard the draft: {exc})"
        state = {**state, "reason": state_reason.strip()}
    rt.repo.set_status(state["job_id"], result)
    if result in ("HELD", "SUBMITTED", "AWAITING_APPROVAL", "APPROVED", "SKIPPED", "APPLIED_ELSEWHERE"):
        rt.repo.resolve_job(state["job_id"])
    if state.get("app_id"):
        rt.repo.finish(
            state["app_id"],
            result=f"{result}: {state.get('reason', '')}".strip(": "),
            answers=state.get("answers", []),
            screenshot=state.get("screenshot"),
            resume_path=str(rt.resume) if rt.resume else None,
            submitted=submitted,
        )
    return {"result": result, "reason": state.get("reason", "")}


# ------------------------------------------------------------------ routing


def _after_open(state: ApplyState) -> str:
    if state.get("result"):
        return "record"
    return "gate" if state["step"]["is_review"] else "decide"


def _after_decide(state: ApplyState) -> str:
    if state.get("result"):
        return "record"
    return "ask_user" if state.get("pending") else "fill"


def _after_ask(state: ApplyState) -> str:
    if state.get("result"):
        return "record"
    return "ask_user" if state.get("pending") else "fill"


def _after_advance(state: ApplyState) -> str:
    if state.get("result"):
        return "record"
    return "gate" if state["step"]["is_review"] else "decide"


def _after_gate(state: ApplyState) -> str:
    if state.get("result"):
        return "record"
    return "submit" if state.get("approved") else "confirm"


def _after_confirm(state: ApplyState) -> str:
    return "record" if state.get("result") else "submit"


def _traced(name: str, fn: Callable[[ApplyState, Any], dict]) -> Callable[[ApplyState, Any], dict]:
    """One span and one step-log row per graph step. An interrupt (waiting for the user) is not an error."""

    def node(state: ApplyState, config) -> dict:
        with telemetry.span(f"apply step {name}", node=name, job_id=state.get("job_id"), expected=(GraphInterrupt,)):
            rec = RUNTIMES[config["configurable"]["thread_id"]].steps if _has_rt(config) else None
            if rec is None:
                return fn(state, config)
            return rec.run(name, dict(state), lambda: fn(state, config))

    node.__name__ = fn.__name__
    return node


def build_graph(checkpointer) -> Any:
    g = StateGraph(ApplyState)
    for name, fn in (
        ("open", open_node),
        ("decide", decide_node),
        ("ask_user", ask_user_node),
        ("fill", fill_node),
        ("advance", advance_node),
        ("gate", gate_node),
        ("confirm", confirm_node),
        ("submit", submit_node),
        ("record", record_node),
    ):
        g.add_node(name, _traced(name, fn))
    g.add_edge(START, "open")
    g.add_conditional_edges("open", _after_open, ["decide", "gate", "record"])
    g.add_conditional_edges("decide", _after_decide, ["ask_user", "fill", "record"])
    g.add_conditional_edges("ask_user", _after_ask, ["ask_user", "fill", "record"])
    g.add_edge("fill", "advance")
    g.add_conditional_edges("advance", _after_advance, ["decide", "gate", "record"])
    g.add_conditional_edges("gate", _after_gate, ["confirm", "submit", "record"])
    g.add_conditional_edges("confirm", _after_confirm, ["submit", "record"])
    g.add_edge("submit", "record")
    g.add_edge("record", END)
    return g.compile(checkpointer=checkpointer)


def checkpointer_for(path: Path) -> SqliteSaver:
    path.parent.mkdir(parents=True, exist_ok=True)
    return SqliteSaver(sqlite3.connect(str(path), check_same_thread=False))


# ------------------------------------------------------------------ runner


def apply_one(
    graph,
    rt: Runtime,
    *,
    user_id: str,
    run_id: str,
    job: dict[str, Any],
    mode: str,
    ask: Callable[[Question], str | None],
) -> dict[str, Any]:
    """Run one job's thread to the end, answering each interrupt through `ask` (the UserChannel)."""
    tid = thread_id(user_id, run_id, job["job_id"])
    RUNTIMES[tid] = rt
    # Every node runs a few times per page: a hard ceiling well above MAX_PAGES pages, so no loop runs for hours.
    config = {"configurable": {"thread_id": tid}, "recursion_limit": RECURSION_LIMIT}
    try:
        state: ApplyState = {
            "user_id": user_id,
            "run_id": run_id,
            "job_id": job["job_id"],
            "mode": mode,
            "job": {k: job.get(k) for k in ("title", "company", "url", "description")},
            # A thread already used for this job (same run id) keeps its old values in the checkpoint: start clean.
            "app_id": "",
            "result": "",
            "reason": "",
            "approved": "",
            "summary": "",
            "screenshot": None,
            "answers": [],
            "pending": [],
            "decisions": [],
        }
        try:
            return _drive(graph, state, config, ask)
        except (EasyApplyError, PlaywrightError) as exc:  # this form, not the browser: fail this job, go on
            return _fail_job(graph, config, rt, job, f"{type(exc).__name__}: {str(exc).splitlines()[0][:300]}")
        except GraphRecursionError:
            with contextlib.suppress(Exception):  # closing is best effort
                rt.modal.discard()
            if rt.repo.status(job["job_id"]) == "APPLYING":
                rt.repo.set_status(job["job_id"], "FAILED")
            return {"result": "FAILED", "reason": f"stopped after {RECURSION_LIMIT} graph steps: the form kept looping"}
    finally:
        RUNTIMES.pop(tid, None)


def _fail_job(graph, config, rt: Runtime, job: dict[str, Any], reason: str) -> dict[str, Any]:
    """Record a job that broke mid-form as FAILED (with a screenshot), close the draft, and let the run go on."""
    shots: list[Path] = []
    with contextlib.suppress(Exception):
        shots = rt.capture(f"failed-{job['job_id']}")
    with contextlib.suppress(Exception):
        rt.modal.discard()
    values: dict[str, Any] = {}
    with contextlib.suppress(Exception):
        values = graph.get_state(config).values
    if rt.repo.status(job["job_id"]) in ("APPLYING", "READY_TO_SUBMIT"):
        rt.repo.set_status(job["job_id"], "FAILED")
    shot = str(next((p for p in shots if str(p).endswith(".png")), shots[0])) if shots else None
    if values.get("app_id"):
        rt.repo.finish(values["app_id"], result=f"FAILED: {reason}", answers=values.get("answers", []), screenshot=shot)
    return {"result": "FAILED", "reason": reason, "screenshot": shot}


def _drive(graph, state: ApplyState, config, ask: Callable[[Question], str | None]) -> dict[str, Any]:
    out = graph.invoke(state, config)
    while out.get("__interrupt__"):
        q = out["__interrupt__"][0].value
        if q.get("kind") == "confirm":
            reply = ask(Question(prompt=q["summary"], job_id=q["job_id"], options=("submit", "hold")))
            out = graph.invoke(Command(resume=reply or ""), config)
            continue
        prompt = q["question"] + (f"\n  LinkedIn says: {q['error']}" if q.get("error") else "")
        if q.get("reason"):
            prompt += f"\n  ({q['reason']})"
        reply = ask(Question(prompt=prompt, job_id=q["job_id"], options=q["options"], best_guess=q["best_guess"]))
        out = graph.invoke(Command(resume=reply or ""), config)  # "" = skipped (None breaks resume)
    return out
