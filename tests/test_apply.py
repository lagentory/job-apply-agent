"""Phase 4-6: Easy Apply. Field extraction, decisions, the status machine, the modal on a local fake site built
like the live dialog, the LangGraph flow end to end (asks once, remembers), and the submit gate (Phase 6): a
one-time token, review mode's confirmation, the daily cap, and a submit LinkedIn never confirms."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobagent.apply.decide import decide_field
from jobagent.apply.repo import ApplyRepo, InvalidTransitionError
from jobagent.apply.submit import check_gate
from jobagent.browser.forms import ExtractedField, parse_fields, to_form_field
from jobagent.browser.guards import DailyCap
from jobagent.browser.pages.easy_apply import EasyApplyError, EasyApplyModal, SubmitNotAllowedError
from jobagent.config import Preferences
from jobagent.llm.offline import OfflineLM
from jobagent.qa.memory import AnswersRepo
from jobagent.qa.pipeline import QAContext
from jobagent.qa.types import JobContext
from jobagent.search.models import JobPosting
from jobagent.search.repo import JobsRepo
from jobagent.workflow.apply_graph import Runtime, apply_one, build_graph, checkpointer_for
from tests.test_browser import _route, _session, page  # noqa: F401  (page is a fixture)

# ------------------------------------------------------------------ parsing extracted facts


def test_parse_fields_types_labels_errors():
    raw = [
        {
            "kind": "input",
            "tag": "SELECT",
            "type": "",
            "ref": "a",
            "label": "Email address*",
            "value": "j@x.com",
            "options": ["j@x.com"],
        },
        {"kind": "input", "tag": "INPUT", "type": "tel", "ref": "b", "label": "Mobile phone number*", "value": "555"},
        {
            "kind": "input",
            "tag": "INPUT",
            "type": "text",
            "ref": "c",
            "required": True,
            "value": "",
            "label": "How many years of startup experience do you have?",
            "error": "Invalid input",
        },
        {
            "kind": "choice",
            "label": "Are you comfortable commuting?*",
            "options": ["Yes", "No"],
            "checked": [False, False],
            "option_refs": ["r1", "r2"],
            "error": "This field is required",
        },
        {
            "kind": "choice",
            "label": "",
            "options": ["Jane-Resume.pdf"],
            "checked": [True],
            "option_refs": ["r3"],
            "resume": True,
        },
        {"kind": "input", "tag": "INPUT", "type": "text", "ref": "d", "label": "City", "combobox": True},
        {"kind": "input", "tag": "TEXTAREA", "type": "", "ref": "e", "label": "Anything else?"},
        {
            "kind": "choice",
            "label": "I agree to the privacy policy",
            "options": ["I agree"],
            "checked": [False],
            "option_refs": ["r4"],
            "multi": True,
        },
    ]
    f = parse_fields(raw)
    assert [x.type for x in f] == ["select", "text", "number", "radio", "resume", "typeahead", "textarea", "checkbox"]
    assert f[0].label == "Email address" and f[0].required and f[0].current_value == "j@x.com"
    assert f[2].error == "Invalid input" and f[2].required and f[2].current_value is None
    assert f[3].options == ["Yes", "No"] and f[3].current_value is None and f[3].error == "This field is required"
    assert f[4].label == "Resume" and f[4].current_value == "Jane-Resume.pdf"
    assert f[7].is_consent and not f[3].is_consent
    assert to_form_field(f[5]).field_type == "text" and to_form_field(f[3]).options == ("Yes", "No")
    assert len({x.field_id for x in f}) == len(f)


# ------------------------------------------------------------------ decisions


def _qa(ctx, conn, **fixed) -> QAContext:
    prefs = Preferences.model_validate({"fixed_answers": fixed})
    return QAContext(ctx=ctx, conn=conn, preferences=prefs, profile=None, fast_lm=OfflineLM(), judge_lm=OfflineLM())


def _f(**kw) -> ExtractedField:
    base = {"field_id": "x", "label": "Q", "type": "text"}
    return ExtractedField(**(base | kw))


def test_decide_field_rules(make_user, tmp_path):
    ctx, conn = make_user("alice")
    qa, job = _qa(ctx, conn), JobContext(company="Acme", title="Architect")
    resume = tmp_path / "Jane-Resume.pdf"
    # LinkedIn's own value stays unless it is in error
    assert decide_field(_f(label="Phone", current_value="555"), qa, job, resume=resume).action == "keep"
    # resume: keep the selected one, else pick ours by file name, else upload ours
    r = _f(type="resume", options=["Old.pdf", "Jane-Resume.pdf"], option_refs=["a", "b"])
    assert decide_field(r, qa, job, resume=resume).value == "Jane-Resume.pdf"
    assert decide_field(_f(type="resume"), qa, job, resume=resume).action == "upload"
    assert decide_field(_f(type="resume"), qa, job, resume=None).action == "ask"
    # no model (offline): a required unknown question goes to you; an optional one is left empty
    q = _f(label="Are you comfortable commuting?", type="radio", options=["Yes", "No"], required=True)
    d = decide_field(q, qa, job, resume=resume)
    assert d.action == "ask" and d.answer["question"] == "Are you comfortable commuting?"
    assert decide_field(_f(label="Anything else?", type="textarea"), qa, job, resume=resume).action == "skip"
    # an exact question you answered before is filled from memory, without any model
    AnswersRepo(ctx, conn).add(to_form_field(q), None, "Yes", "user", approved=True)
    d = decide_field(q, qa, job, resume=resume)
    assert (d.action, d.value, d.source) == ("fill", "Yes", "history")
    # a value LinkedIn rejected is answered again
    bad = _f(
        label="Are you comfortable commuting?",
        type="radio",
        options=["Yes", "No"],
        current_value="No",
        error="This field is required",
    )
    assert decide_field(bad, qa, job, resume=resume).action == "fill"
    # a catalog phrasing is classified in code, so your fixed answer works even without a model
    sponsor = _f(
        label="Will you now or in the future require sponsorship for employment visa status?",
        type="radio",
        options=["Yes", "No"],
        required=True,
    )
    d = decide_field(sponsor, _qa(ctx, conn, requires_sponsorship=False), job, resume=resume)
    assert (d.action, d.value, d.source) == ("fill", "No", "fixed")
    # consent: never ticked unless you approved this exact text before
    consent = _f(label="I agree to the privacy policy", type="checkbox", options=["I agree"], required=True)
    assert decide_field(consent, qa, job, resume=resume).action == "ask"


# ------------------------------------------------------------------ status machine


def _save_job(ctx, conn, job_id="1", status="MATCHED", url="u"):
    repo = JobsRepo(ctx, conn)
    repo.save(
        JobPosting(
            job_id=job_id,
            url=url,
            title="Software Architect",
            company="Acme",
            easy_apply=True,
            description="Build things.",
        ),
        status="DISCOVERED",
    )
    conn.execute("UPDATE jobs SET status = ? WHERE job_id = ?", (status, job_id))
    conn.commit()
    return repo


def test_status_transitions_and_applications(make_user):
    ctx, conn = make_user("alice")
    _save_job(ctx, conn)
    repo = ApplyRepo(ctx, conn)
    with pytest.raises(InvalidTransitionError):
        repo.set_status("1", "SUBMITTED")
    for s in ("APPLYING", "READY_TO_SUBMIT", "HELD", "APPLYING", "WAITING_FOR_USER", "APPLYING", "FAILED"):
        repo.set_status("1", s)
    app = repo.start("1", "dry_run")
    repo.finish(app, result="HELD: ok", answers=[{"question": "Q", "value": "Yes"}])
    assert json.loads(repo.applications("1")[0]["answers_json"])[0]["value"] == "Yes"
    pid = repo.park("1", {"label": "Q"}, "Yes")
    assert [p["id"] for p in repo.pending()] == [pid]
    repo.resolve(pid)
    assert repo.pending() == []


# ------------------------------------------------------------------ the fake Easy Apply dialog

# The fake page below has long lines.
# ruff: noqa: E501
EASY_APPLY_PAGE = r"""<html><head><title>Software Architect | Acme | LinkedIn</title></head><body>
<main><p>Acme</p><p>Software Architect</p><p>Vancouver, BC · 12 applicants</p>
<button aria-label="Easy Apply to this job" onclick="openEA()">Easy Apply</button>
<h2>About the job</h2><span data-testid="expandable-text-box">Build things.</span></main>
<dialog data-testid="dialog" id="ea"></dialog>
<script>
const S = {page: 0, years: '', commute: null, sponsor: null, note: '', confirm: false};
window.submitted = false; window.errors = {};
const dlg = document.getElementById('ea');
function openEA() { render(); dlg.showModal(); }
function radio(key, q, opts) {
  const err = window.errors[key] ? '<p>' + window.errors[key] + '</p>' : '';
  return '<div componentkey="easyApplyFieldFocus_' + key + '"><p>' + q + '*</p><fieldset role="radiogroup">' +
    opts.map((o, i) => '<div role="radio" tabindex="0" aria-label="' + q + '" aria-checked="' + (S[key] === o) +
      '" onclick="S.' + key + '=\'' + o + '\'; render()"><div><input id="' + key + i + '" type="radio"' +
      (S[key] === o ? ' checked' : '') + '><label for="' + key + i + '"></label></div><div><p>' + o + '</p></div></div>').join('') +
    '</fieldset>' + err + '</div>';
}
function render() {
  if (S.confirm) {
    dlg.innerHTML = '<button aria-label="Dismiss"></button><h2>Save this application?</h2>' +
      '<button data-view-name="discard-application-confirm-btn" onclick="S.confirm=false; dlg.close()">Discard</button>' +
      '<button data-view-name="save-application-btn">Save</button>';
    return;
  }
  const head = '<button aria-label="Dismiss" onclick="S.confirm=true; render()"></button><h2>Apply to Acme</h2>' +
    '<div>' + (S.page + 1) * 25 + ' percent complete</div><p>' + (S.page + 1) + '/4 pages</p>';
  let body = '', foot = '';
  if (S.page === 0) {
    body = '<p>Contact info</p><label for="em">Email address*</label><select id="em" required>' +
      '<option value="" disabled hidden></option><option value="jane@example.com" selected>jane@example.com</option></select>' +
      '<label for="ph">Mobile phone number*</label><input id="ph" type="tel" required value="5550100">';
    foot = '<button data-view-name="continue-unify" onclick="S.page=1; render()">Next</button>';
  } else if (S.page === 1) {
    body = '<div><p>Resume*</p></div><fieldset role="radiogroup"><div id="easyApplyUploadedResumeRef"></div>' +
      '<div role="button" data-view-name="choose-document"><p>PDF</p><p><span>Jane-Doe-Resume.pdf</span></p></div>' +
      '<div role="radio" aria-label="Jane-Doe-Resume.pdf" aria-checked="true"><input id="rs0" type="radio" checked></div></fieldset>' +
      '<button data-view-name="upload-document-unify">Upload resume</button>';
    foot = '<button data-view-name="back-unify" onclick="S.page=0; render()">Back</button>' +
      '<button data-view-name="continue-unify" onclick="S.page=2; render()">Next</button>';
  } else if (S.page === 2) {
    const yerr = window.errors.years ? '<p>' + window.errors.years + '</p>' : '';
    body = '<p>Additional Questions</p><div><p>How many years of startup experience do you have?*</p>' +
      '<div componentkey="easyApplyFieldFocus_years"><div><input required id="yr" aria-describedby="yr-info" ' +
      'aria-label="How many years of startup experience do you have?" type="text" value="' + S.years +
      '" oninput="S.years=this.value"></div><div id="yr-info">' + yerr + '<p aria-live="polite">0/20</p></div></div></div>' +
      radio('commute', "Are you comfortable commuting to this job's location?", ['Yes', 'No']) +
      radio('sponsor', 'Will you now or in the future require sponsorship for employment visa status?', ['Yes', 'No']) +
      '<div><label for="nt">Anything else you want us to know?</label><textarea id="nt" oninput="S.note=this.value"></textarea></div>';
    foot = '<button data-view-name="back-unify" onclick="S.page=1; render()">Back</button>' +
      '<button data-view-name="review-unify" onclick="review()">Review</button>';
  } else {
    body = '<p>Review your application</p><p>Years: ' + S.years + '</p>';
    foot = '<button data-view-name="back-unify" onclick="S.page=2; render()">Back</button>' +
      '<button data-view-name="submit-unify" onclick="submitApp()">Submit application</button>';
  }
  dlg.innerHTML = head + body + '<footer>' + foot + '</footer>';
}
function submitApp() {
  window.submitted = true;
  if (window.noConfirm) return;  // a submit LinkedIn never confirms
  dlg.innerHTML = '<button aria-label="Dismiss" onclick="dlg.close()"></button><h2>Application sent</h2>' +
    '<p>Your application was sent to Acme!</p><button onclick="dlg.close()">Done</button>';
}
function review() {
  window.errors = {};
  if (!/^[1-9][0-9]*$/.test(S.years)) window.errors.years = 'Invalid input';
  if (!S.commute) window.errors.commute = 'This field is required';
  if (!S.sponsor) window.errors.sponsor = 'This field is required';
  if (!Object.keys(window.errors).length) S.page = 3;
  render();
}
</script></body></html>"""


def _ea_site(page, *job_ids):  # noqa: F811
    _route(page, {f"/jobs/view/{j}/": (200, EASY_APPLY_PAGE, None) for j in job_ids})
    _route(
        page, {"/jobs/view/999/": (200, "<main><p>Acme</p><p>Closed job</p><p>No longer accepting</p></main>", None)}
    )


def test_modal_reads_steps_and_never_submits(page, tmp_path):  # noqa: F811
    _ea_site(page, "1")
    session = _session(page, tmp_path)
    modal = EasyApplyModal(session, wait_ms=50)
    with pytest.raises(EasyApplyError, match="no Easy Apply button"):
        modal.open(page.fake.base + "/jobs/view/999/")
    step = modal.open(page.fake.base + "/jobs/view/1/")
    assert (step.title, step.page, step.pages, step.is_review) == ("Contact info", 1, 4, False)
    f = modal.fields()
    assert [(x.type, x.label, x.current_value) for x in f] == [
        ("select", "Email address", "jane@example.com"),
        ("text", "Mobile phone number", "5550100"),
    ]
    assert modal.next().title == "Resume"
    (resume,) = modal.fields()
    assert (resume.type, resume.current_value) == ("resume", "Jane-Doe-Resume.pdf")
    step = modal.next()
    assert step.title == "Additional Questions"
    assert modal.next().title == "Additional Questions"  # Review with blanks: LinkedIn-style errors
    errs = {e.label: e.error for e in modal.errors()}
    assert errs == {
        "How many years of startup experience do you have?": "Invalid input",
        "Are you comfortable commuting to this job's location?": "This field is required",
        "Will you now or in the future require sponsorship for employment visa status?": "This field is required",
    }
    fields = {x.label: x for x in modal.fields()}
    modal.fill(fields["How many years of startup experience do you have?"], "3")
    modal.fill(fields["Are you comfortable commuting to this job's location?"], "Yes")
    modal.fill(modal.fields()[2], "No")
    step = modal.next()
    assert step.is_review and step.title == "Review your application"
    with pytest.raises(SubmitNotAllowedError):
        modal._click_button(page.locator('button[data-view-name="submit-unify"]'))
    assert page.evaluate("window.submitted") is False
    modal.discard()
    assert not modal.is_open()


def _answers(replies: dict[str, str | None]):
    asked: list[str] = []

    def ask(q):
        label = q.prompt.splitlines()[0]
        asked.append(label)
        return replies.get(label)

    return ask, asked


def test_apply_graph_dry_run_asks_once_remembers_and_holds(page, tmp_path, make_user):  # noqa: F811
    _ea_site(page, "1", "2", "3")
    ctx, conn = make_user("alice")
    base = page.fake.base
    for j in ("1", "2", "3"):
        _save_job(ctx, conn, j, url=f"{base}/jobs/view/{j}/")
    session = _session(page, tmp_path)
    qa = _qa(ctx, conn)
    repo = ApplyRepo(ctx, conn)
    from jobagent.apply.steps import StepRecorder, StepsRepo, by_application, summarize

    steps = StepsRepo(ctx, conn)
    rt = Runtime(
        EasyApplyModal(session, wait_ms=50),
        qa,
        repo,
        tmp_path / "Jane-Doe-Resume.pdf",
        capture=session.capture,
        steps=StepRecorder(steps, "r1", lms=[qa.fast_lm, qa.judge_lm], pacer=session.pacer),
    )
    graph = build_graph(checkpointer_for(tmp_path / "checkpoints.db"))
    jobs = JobsRepo(ctx, conn)
    replies = {
        "How many years of startup experience do you have?": "0",  # the site rejects 0: asked again with its error
        "Are you comfortable commuting to this job's location?": "yes",
        "Will you now or in the future require sponsorship for employment visa status?": "No",
    }
    ask, asked = _answers(replies)

    def ask_years_again(q):  # the second time the years question comes back, give a valid value
        if q.prompt.startswith("How many years") and "Invalid input" in q.prompt:
            asked.append("years again")
            return "3"
        return ask(q)

    out = apply_one(graph, rt, user_id="alice", run_id="r1", job=jobs.get("1"), mode="dry_run", ask=ask_years_again)
    assert out["result"] == "HELD" and "would submit" in out["reason"], out.get("reason")
    assert asked == [
        "How many years of startup experience do you have?",
        "Are you comfortable commuting to this job's location?",
        "Will you now or in the future require sponsorship for employment visa status?",
        "years again",
    ]
    assert page.evaluate("window.submitted") is False
    assert repo.status("1") == "HELD"
    app = repo.applications("1")[0]
    by_q = {a["question"]: a for a in json.loads(app["answers_json"])}
    assert by_q["Email address"]["source"] == "linkedin" and by_q["Resume"]["value"] == "Jane-Doe-Resume.pdf"
    assert by_q["Are you comfortable commuting to this job's location?"]["value"] == "Yes"
    assert "Anything else you want us to know?" not in by_q  # optional, nothing to say: left empty
    assert app["screenshot_path"] and Path(app["screenshot_path"]).is_file()

    # Second job with the same questions: everything comes from memory, nothing is asked.
    ask2, asked2 = _answers({})
    out = apply_one(graph, rt, user_id="alice", run_id="r1", job=jobs.get("2"), mode="dry_run", ask=ask2)
    assert out["result"] == "HELD" and asked2 == []

    # Third job, with memory cleared for one question and the user skipping it: parked, job waits.
    conn.execute("DELETE FROM answers WHERE question_raw LIKE 'Will you now%'")
    conn.commit()
    ask3, asked3 = _answers({})
    out = apply_one(graph, rt, user_id="alice", run_id="r1", job=jobs.get("3"), mode="dry_run", ask=ask3)
    assert out["result"] == "WAITING_FOR_USER" and len(asked3) == 1
    assert repo.status("3") == "WAITING_FOR_USER" and len(repo.pending()) == 1
    assert not EasyApplyModal(session).is_open(), "the draft is discarded"

    # Answered later (here: straight into memory), the next try gets through and clears the parked question.
    AnswersRepo(ctx, conn).add(
        to_form_field(
            _f(
                label="Will you now or in the future require sponsorship for employment visa status?",
                type="radio",
                options=["Yes", "No"],
            )
        ),
        None,
        "No",
        "user",
        approved=True,
    )
    out = apply_one(graph, rt, user_id="alice", run_id="r2", job=jobs.get("3"), mode="dry_run", ask=ask3)
    assert out["result"] == "HELD" and repo.pending() == []

    # The step log: one row per graph step, counts only.
    rows1 = steps.for_job("1")
    nodes = [r["node"] for r in rows1]
    assert nodes[0] == "open" and nodes[-1] == "record" and rows1[-1]["outcome"] == "held"
    assert [r["seq"] for r in rows1] == list(range(1, len(rows1) + 1))
    assert sum(r["form_errors"] for r in rows1) == 1  # the rejected "0" years
    assert any(r["outcome"] == "review_page" for r in rows1) and rows1[0]["app_id"]
    assert all(r["run_id"] == "r1" and r["mode"] == "dry_run" for r in rows1)
    second = by_application(steps.for_job("2"))[0]
    assert second.asked == 0 and second.from_memory >= 3 and second.reached_review and second.retries == 0
    third = by_application(steps.for_job("3"))
    assert [a.result for a in third] == ["waiting_for_user", "held"] and third[0].asked == 1
    s = summarize(by_application(steps.since("2000-01-01")))
    assert s["applications"] == 4 and s["reached_review"] == 3 and s["results"]["WAITING_FOR_USER"] == 1
    text = " ".join(str(v) for r in steps.since("2000-01-01") for v in r.values())
    assert "startup" not in text and "sponsorship" not in text  # no question or answer text


# ------------------------------------------------------------------ Phase 6: the submit gate


def _to_review(modal, page):  # noqa: F811
    modal.open(page.fake.base + "/jobs/view/1/")
    modal.next()
    modal.next()
    fields = {x.label: x for x in modal.fields()}
    modal.fill(fields["How many years of startup experience do you have?"], "3")
    modal.fill(fields["Are you comfortable commuting to this job's location?"], "Yes")
    modal.fill(modal.fields()[2], "No")
    assert modal.next().is_review


def test_submit_needs_a_fresh_token_for_the_page_showing(page, tmp_path):  # noqa: F811
    _ea_site(page, "1")
    modal = EasyApplyModal(_session(page, tmp_path), wait_ms=50)
    _to_review(modal, page)
    with pytest.raises(SubmitNotAllowedError):
        modal.submit(None)  # type: ignore[arg-type]
    forged = modal.issue_token("alice", "1")
    modal.issue_token("alice", "1")  # a newer token replaces it
    with pytest.raises(SubmitNotAllowedError):
        modal.submit(forged)
    token = modal.issue_token("alice", "1")
    page.evaluate("document.querySelector('dialog p:last-of-type').textContent = 'Years: 4'")  # page changed
    with pytest.raises(SubmitNotAllowedError, match="changed"):
        modal.submit(token)
    assert page.evaluate("window.submitted") is False
    token = modal.issue_token("alice", "1")
    assert modal.submit(token, timeout_s=2) is True
    assert page.evaluate("window.submitted") is True
    with pytest.raises(SubmitNotAllowedError):
        modal.submit(token)  # used once


def test_check_gate_blocks_and_flags():
    state = {
        "mode": "auto",
        "step": {"is_review": True},
        "answers": [
            {"question": "Email", "value": "a@b.c", "source": "linkedin"},
            {"question": "Why us?", "value": "Because.", "source": "llm_inferred", "confidence": 0.9},
            {"question": "Years of Go", "value": "2", "source": "profile", "confidence": 0.5},
            {"question": "Sponsor?", "value": "No", "source": "history", "confidence": 1.0},
        ],
    }
    kw = dict(status="READY_TO_SUBMIT", errors=[], cap=None, auto_confidence=0.8, tailored=None, tailoring_rating=None)
    check = check_gate(state, allow_generated_text_auto=False, **kw)
    assert check.ok and check.needs_review == ["Why us?: written by the model", "Years of Go: confidence 0.50 < 0.8"]
    assert check_gate(state, allow_generated_text_auto=True, **kw).needs_review == [
        "Years of Go: confidence 0.50 < 0.8"
    ]
    bad = check_gate(
        {**state, "mode": "dry_run", "pending": [0]},
        allow_generated_text_auto=False,
        **{**kw, "status": "APPLYING", "errors": ["Years: Invalid input"]},
    )
    assert len(bad.blocked) == 4 and not bad.ok


def test_review_mode_holds_unless_you_say_submit_and_respects_the_cap(page, tmp_path, make_user):  # noqa: F811
    _ea_site(page, "1", "2", "3", "4")
    ctx, conn = make_user("alice")
    base = page.fake.base
    for j in ("1", "2", "3", "4"):
        _save_job(ctx, conn, j, url=f"{base}/jobs/view/{j}/")
    session = _session(page, tmp_path)
    repo = ApplyRepo(ctx, conn)
    cap = DailyCap(conn, "alice", 1)
    rt = Runtime(
        EasyApplyModal(session, wait_ms=50),
        _qa(ctx, conn),
        repo,
        tmp_path / "Jane-Doe-Resume.pdf",
        capture=session.capture,
        cap=cap,
        confirmation_timeout_s=2,
    )
    graph = build_graph(checkpointer_for(tmp_path / "checkpoints.db"))
    jobs = JobsRepo(ctx, conn)
    replies = {
        "How many years of startup experience do you have?": "3",
        "Are you comfortable commuting to this job's location?": "Yes",
        "Will you now or in the future require sponsorship for employment visa status?": "No",
    }
    summaries: list[str] = []

    def ask_then(confirm: str | None):
        def ask(q):
            if q.prompt.startswith("READY TO SUBMIT"):
                summaries.append(q.prompt)
                return confirm
            return replies.get(q.prompt.splitlines()[0])

        return ask

    out = apply_one(graph, rt, user_id="alice", run_id="r1", job=jobs.get("1"), mode="review", ask=ask_then("yes"))
    assert out["result"] == "HELD" and "nothing sent" in out["reason"]
    assert page.evaluate("window.submitted") is False and repo.status("1") == "HELD"
    assert "Software Architect - Acme" in summaries[0] and "Are you comfortable commuting" in summaries[0]

    out = apply_one(graph, rt, user_id="alice", run_id="r1", job=jobs.get("2"), mode="review", ask=ask_then("submit"))
    assert out["result"] == "SUBMITTED", out.get("reason")
    assert page.evaluate("window.submitted") is True and repo.status("2") == "SUBMITTED"
    app = repo.applications("2")[0]
    assert app["submitted_at"] and app["screenshot_path"] and cap.used_today() == 1
    assert not EasyApplyModal(session).is_open(), "the confirmation is closed"

    page.evaluate("window.submitted = false")
    out = apply_one(graph, rt, user_id="alice", run_id="r1", job=jobs.get("3"), mode="review", ask=ask_then("submit"))
    assert out["result"] == "HELD" and "cap reached" in out["reason"] and len(summaries) == 2
    assert page.evaluate("window.submitted") is False

    # No confirmation from LinkedIn: FAILED, never retried.
    rt.cap = DailyCap(conn, "alice", 5)
    page.goto(f"{base}/jobs/view/4/")
    page.add_init_script("window.noConfirm = true")
    out = apply_one(graph, rt, user_id="alice", run_id="r1", job=jobs.get("4"), mode="review", ask=ask_then("submit"))
    assert out["result"] == "FAILED" and "no confirmation" in out["reason"]
    assert repo.status("4") == "FAILED" and not repo.applications("4")[0]["submitted_at"]

    # The daily report lists the attempts by outcome.
    from jobagent.apply import report
    from jobagent.core.clock import local_today

    day = local_today()
    items = report.attempts(conn, "alice", day)
    assert [a.status for a in items] == ["HELD", "SUBMITTED", "HELD", "FAILED"]
    md = report.render(day, items, open_questions=0, cap=5, cost_usd=0.0123, user_id="alice")
    assert "- Submitted: **1** of a daily cap of 5" in md and "## Failed" in md and "$0.0123" in md


# ------------------------------------------------------------------ Phase 7a: prepare now, submit later


def test_prepare_approve_then_submit_only_what_you_approved(page, tmp_path, make_user):  # noqa: F811
    from jobagent.apply.review import ReviewsRepo, answers_hash, pinned_values

    _ea_site(page, "1", "2", "3")
    ctx, conn = make_user("alice")
    base = page.fake.base
    for j in ("1", "2", "3"):
        _save_job(ctx, conn, j, url=f"{base}/jobs/view/{j}/")
    session = _session(page, tmp_path)
    repo, reviews = ApplyRepo(ctx, conn), ReviewsRepo(ctx, conn)
    rt = Runtime(
        EasyApplyModal(session, wait_ms=50),
        _qa(ctx, conn),
        repo,
        tmp_path / "Jane-Doe-Resume.pdf",
        capture=session.capture,
        cap=DailyCap(conn, "alice", 5),
        confirmation_timeout_s=2,
        reviews=reviews,
    )
    graph = build_graph(checkpointer_for(tmp_path / "checkpoints.db"))
    jobs = JobsRepo(ctx, conn)
    replies = {
        "How many years of startup experience do you have?": "3",
        "Are you comfortable commuting to this job's location?": "Yes",
        "Will you now or in the future require sponsorship for employment visa status?": "No",
    }
    asked: list[str] = []

    def ask(q):
        asked.append(q.prompt.splitlines()[0])
        return replies.get(q.prompt.splitlines()[0])

    def run(job_id, mode):
        return apply_one(graph, rt, user_id="alice", run_id="r1", job=jobs.get(job_id), mode=mode, ask=ask)

    # prepare: filled to the review page, packet saved, draft discarded, nothing sent, nobody asked to confirm
    out = run("1", "prepare")
    assert out["result"] == "AWAITING_APPROVAL", out.get("reason")
    assert page.evaluate("window.submitted") is False and not EasyApplyModal(session).is_open()
    (rv,) = reviews.list("pending")
    assert rv["job_id"] == "1" and rv["answers_hash"] == answers_hash(rv["packet"]["answers"])
    assert pinned_values(rv["packet"])["how many years of startup experience do you have?|number"] == "3"
    assert repo.status("1") == "AWAITING_APPROVAL"

    # approve, then the memory forgets the years answer: the submit pass uses your approved value, asks nothing
    reviews.approve(rv["id"], 3)
    assert repo.status("1") == "APPROVED"
    conn.execute("DELETE FROM answers WHERE question_raw LIKE 'How many years%'")
    conn.commit()
    asked.clear()
    rt.approved_review = reviews.approved_for("1")
    rt.pinned = pinned_values(rt.approved_review["packet"])
    out = run("1", "approved")
    assert out["result"] == "SUBMITTED", out.get("reason")
    assert asked == [] and page.evaluate("window.submitted") is True
    assert reviews.get(rv["id"])["status"] == "used" and reviews.approved_for("1") is None

    # job 2: your approval lacks a question the form now has -> not sent, back to review with the change listed
    page.evaluate("window.submitted = false")
    rt.approved_review, rt.pinned = None, {}
    run("2", "prepare")
    rv2 = next(r for r in reviews.list("pending") if r["job_id"] == "2")
    packet = rv2["packet"]
    packet["answers"] = [a for a in packet["answers"] if not a["question"].startswith("Are you comfortable")]
    packet["answers_hash"] = answers_hash(packet["answers"])
    conn.execute(
        "UPDATE reviews SET packet_json = ?, answers_hash = ? WHERE id = ?",
        (json.dumps(packet), packet["answers_hash"], rv2["id"]),
    )
    conn.commit()
    reviews.approve(rv2["id"], 3)
    rt.approved_review = reviews.approved_for("2")
    rt.pinned = pinned_values(rt.approved_review["packet"])
    out = run("2", "approved")
    assert out["result"] == "AWAITING_APPROVAL" and "changed since you approved" in out["reason"]
    assert page.evaluate("window.submitted") is False
    new = next(r for r in reviews.list("pending") if r["job_id"] == "2")
    assert new["packet"]["changes"] == ["new question: Are you comfortable commuting to this job's location? = Yes"]
    assert reviews.get(rv2["id"])["status"] == "superseded"

    # job 3: an approval past its expiry is dropped and the job held; a declined one is held, nothing sent
    rt.approved_review, rt.pinned = None, {}
    run("3", "prepare")
    rv3 = next(r for r in reviews.list("pending") if r["job_id"] == "3")
    reviews.approve(rv3["id"], 3)
    conn.execute("UPDATE reviews SET expires_at = datetime('now', '-1 hour') WHERE id = ?", (rv3["id"],))
    conn.commit()
    assert reviews.expire_old() == ["3"] and repo.status("3") == "HELD" and reviews.approved_for("3") is None
    run("3", "prepare")
    rv3b = next(r for r in reviews.list("pending") if r["job_id"] == "3")
    reviews.decline(rv3b["id"], "not for me")
    assert repo.status("3") == "HELD" and reviews.get(rv3b["id"])["note"] == "not for me"
    with pytest.raises(ValueError, match="not pending"):
        reviews.approve(rv3b["id"], 3)
    assert page.evaluate("window.submitted") is False


def test_a_step_that_never_moves_fails_instead_of_looping():
    """LinkedIn keeps the step but shows no error the agent can read (unlabeled required dropdowns, seen live):
    after a few tries the job fails with a reason, and the graph has a hard step ceiling."""
    from jobagent.browser.pages.easy_apply import StepInfo
    from jobagent.workflow import apply_graph as g

    field = _f(label="", type="select", options=["Month", "September"])

    class StuckModal:
        clicks = 0

        def next(self):
            self.clicks += 1
            return StepInfo("Education", None, None, ["Back", "Review"], False)

        def errors(self):
            return []

        def fields(self):
            return [field]

    modal = StuckModal()
    rt = Runtime(modal, None, None, None, max_error_rounds=2)
    tid = "t:stuck"
    g.RUNTIMES[tid] = rt
    config = {"configurable": {"thread_id": tid}}
    state = {"step": {"title": "Education", "page": None}, "decisions": [{"field": field.as_dict()}]}
    try:
        for n in (1, 2):
            out = g.advance_node(state, config)
            assert out.get("stuck_rounds") == n and not out.get("result")
            state = {**state, **out}
        out = g.advance_node(state, config)
        assert out["result"] == "FAILED" and "did not move on" in out["reason"]
        assert modal.clicks == 3
        # A new step with the same title but different fields counts as moving on.
        state2 = {"step": {"title": "Education", "page": None}, "decisions": [], "pages_seen": 2}
        out = g.advance_node(state2, config)
        assert out["pages_seen"] == 3 and out["stuck_rounds"] == 0
    finally:
        g.RUNTIMES.pop(tid, None)
    assert g.RECURSION_LIMIT >= 10 * g.MAX_PAGES


_EDU_DATES = """<dialog open><div><div><p>School</p><input id="sc" aria-label="School" type="text" value="Test University"></div>
<div><p>Degree</p><input id="dg" aria-label="Degree" type="text" value="BSc"></div>
<div><p>Dates attended</p>
 <div><p>From</p><div>
  <div><label for="fm"><div></div></label><div><select id="fm" aria-describedby="fm-e"><option value="">Month</option>
   <option>January</option><option>February</option><option>March</option><option>April</option><option>May</option>
   <option>June</option><option>July</option><option>August</option><option>September</option><option>October</option>
   <option>November</option><option>December</option></select></div>
   <div data-testid="select-helper-text"><p id="fm-e">This field is required</p></div></div>
  <div><label for="fy"><div></div></label><div><select id="fy" aria-describedby="fy-e"><option value="">Year</option>
   <option>2001</option><option>2000</option><option>1999</option><option>1998</option></select></div>
   <div data-testid="select-helper-text"><p id="fy-e">This field is required</p></div></div>
 </div></div>
 <div><p>To</p><div>
  <div><label for="ty"><div></div></label><div><select id="ty" aria-describedby="ty-e"><option value="">Year</option>
   <option>2001</option><option>2000</option><option>1999</option><option>1998</option></select></div>
   <div data-testid="select-helper-text"><p id="ty-e"></p></div></div>
 </div></div>
</div></div></dialog>"""


def test_unlabeled_date_dropdowns_become_questions_with_context(page):  # noqa: F811
    """Seen live (education entry): empty <label>s, "From"/"To" above, "Dates attended" above that, errors in a
    helper <p>. Each dropdown becomes its own question naming the entry, so answers stay per school."""
    from jobagent.browser.forms import FIELDS_JS

    page.set_content(_EDU_DATES)
    fields = parse_fields(page.locator("dialog").evaluate(FIELDS_JS))
    got = [(f.label, f.error) for f in fields]
    assert got == [
        ("School", None),
        ("Degree — Test University", None),
        ("Dates attended: From (month) — Test University, BSc", "This field is required"),
        ("Dates attended: From (year) — Test University, BSc", "This field is required"),
        ("Dates attended: To (year) — Test University, BSc", None),
    ]
    assert fields[2].options[0] == "January" and len(fields[2].options) == 12  # "Month" is a placeholder
    assert fields[3].options == ["2001", "2000", "1999", "1998"]


_BARE_RADIOS = """<dialog open><div><div><p>Are you legally authorized to work in Canada?*</p>
<fieldset role="radiogroup"><div><div><div><input id="ra" aria-label="Are you legally authorized to work in Canada?"
 type="radio" name="g1"><label for="ra"></label></div><div><p>Yes</p></div></div>
<div><div><input id="rb" aria-label="Are you legally authorized to work in Canada?" type="radio" name="g1">
<label for="rb"></label></div><div><p>No</p></div></div></div></fieldset></div>
<div><p>By selecting YES, I consent to receive SMS messages.*</p><div><p>Note: selecting no is fine.</p></div>
<fieldset role="radiogroup"><div><div><input id="sa" aria-label="By selecting YES, I consent to receive SMS messages."
 type="radio" name="g2"><label for="sa"></label></div><div><p>Yes</p></div></div>
<div><div><input id="sb" aria-label="By selecting YES, I consent to receive SMS messages." type="radio" name="g2">
<label for="sb"></label></div><div><p>No</p></div></div></fieldset></div></div></dialog>"""


def test_bare_radio_inputs_read_their_visible_choice_text(page):  # noqa: F811
    """Seen live: each radio <input> has the question as aria-label and its choice ("Yes") in a <p> beside it.
    The choices must be Yes/No (not the question twice), the question comes from the shared aria-label even when
    a note sits between it and the group, and the "*" on the visible question still marks it required."""
    from jobagent.browser.forms import FIELDS_JS

    page.set_content(_BARE_RADIOS)
    got = [
        (f.label, f.options, f.required, f.option_refs)
        for f in parse_fields(page.locator("dialog").evaluate(FIELDS_JS))
    ]
    assert got == [
        ("Are you legally authorized to work in Canada?", ["Yes", "No"], True, ["ra", "rb"]),
        ("By selecting YES, I consent to receive SMS messages.", ["Yes", "No"], True, ["sa", "sb"]),
    ]
