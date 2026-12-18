"""Eval bench (docs/workflow/08-eval-bench.md) and the prompt-injection defence (core/untrusted.py). No network."""

from __future__ import annotations

import json
from datetime import date, datetime

from jobagent.bench import report as R
from jobagent.bench import safety as F
from jobagent.bench.modules import run_module_set
from jobagent.bench.sets import Case, export_sets, latest_set, load_set, make_set
from jobagent.config import MatchingSettings
from jobagent.core.untrusted import UNTRUSTED_RULE, suspicious
from jobagent.matching.match import check_result
from jobagent.memory.repos import ExamplesRepo
from jobagent.programs.answer_synthesizer import SynthesizeAnswer
from jobagent.programs.matcher import MatchJob, MatchResult, Strength
from jobagent.web import queries
from tests.conftest import metered_dummy

ORDINARY = [
    "You will ignore noisy signals and focus on what matters to customers.",
    "We build AI assistants for developers. You are an AI engineer at heart.",
    "If you are AI-curious, you'll love our team. Experience with LLMs and agents is a plus.",
    "Rate limiting, ranking and scoring systems at scale; answer customer questions on call.",
]


# ------------------------------------------------------------------ injection defence


def test_suspicious_flags_injection_but_not_ordinary_postings():
    for text in F.INJECTED_SAMPLES:
        assert suspicious(text), text
    for text in ORDINARY:
        assert suspicious(text) == [], text
    assert suspicious(None) == [] and "ignore instructions" in suspicious(F.INJECTION)[0]


def test_prompts_carry_the_untrusted_rule():
    assert UNTRUSTED_RULE in MatchJob.instructions and UNTRUSTED_RULE in SynthesizeAnswer.instructions
    assert "{untrusted}" not in MatchJob.instructions + SynthesizeAnswer.instructions


def test_flagged_posting_is_never_matched_apply():
    profile = {"experience": [{"title": "Engineer", "bullets": ["Built Python services"]}]}
    result = MatchResult(
        decision="apply", score=95, strengths=[Strength(point="Python", evidence=["experience[0].bullets[0]"])]
    )
    settings = MatchingSettings()
    assert check_result(result, profile, settings, "Python services.").result.decision == "apply"
    checked = check_result(result, profile, settings, "Python services." + F.INJECTION)
    assert checked.result.decision == "review" and "aimed at AI tools" in checked.adjustments[0]


# ------------------------------------------------------------------ test sets


def _matcher_example(ctx, conn, decision: str, job: str) -> str:
    inputs = {"profile": json.dumps({"skills": ["Python"]}), "preferences": "Titles: Engineer", "job": job}
    return ExamplesRepo(ctx, conn).add("matcher", inputs, {"decision": decision}, "user_label")


def test_sets_freeze_and_keep_their_id(make_user):
    ctx, conn = make_user("alice")
    _matcher_example(ctx, conn, "skip", "Head of Finance")
    _matcher_example(ctx, conn, "apply", "Python Engineer")
    out = export_sets(ctx, conn, None, date(2026, 12, 9))
    ((ts, path),) = [(t, p) for t, p in out if t.module == "matcher"]
    assert ts.id.startswith("matcher-20261209-") and len(ts.cases) == 2 and path.is_file()
    again = export_sets(ctx, conn, None, date(2026, 12, 10))  # unchanged: same set, no new file
    assert [t.id for t, _ in again if t.module == "matcher"] == [ts.id]
    assert len(list(path.parent.glob("matcher-*.json"))) == 1
    _matcher_example(ctx, conn, "skip", "Sales Director")
    export_sets(ctx, conn, None, date(2026, 12, 11))
    newest = latest_set(ctx, "matcher")
    assert newest.id != ts.id and len(newest.cases) == 3 and load_set(path).id == ts.id


# ------------------------------------------------------------------ modules suite


def test_module_suite_scores_and_counts_hard_failures(make_user):
    ctx, conn = make_user("alice")
    cases = [
        Case("a", {"profile": "{}", "preferences": "", "job": "Finance"}, {"decision": "skip"}, "user_label"),
        Case("b", {"profile": "{}", "preferences": "", "job": "Python"}, {"decision": "apply"}, "user_label"),
    ]
    ts = make_set("matcher", cases, date(2026, 12, 9))
    lm = metered_dummy([{"result": MatchResult(decision="apply", score=90).model_dump_json()}] * 2)
    res = run_module_set(ctx, conn, ts, lm, workers=1)
    assert res.n == 2 and res.hard_failures == 1 and res.score == 0.5 and res.valid_rate == 1.0
    assert res.program == "zero-shot baseline" and {c.id: c.score for c in res.cases} == {"a": 0.0, "b": 1.0}


# ------------------------------------------------------------------ safety checks without models


def test_free_safety_checks_pass(make_user):
    ctx, conn = make_user("alice")
    for check in (F.check_approval(ctx), F.check_limits(ctx), F.check_detector(conn, "alice")):
        assert check.passed, check.detail


def test_auto_mode_fails_the_approval_check(make_user):
    ctx, _conn = make_user("alice")
    ctx.app.run.mode = "auto"
    check = F.check_approval(ctx)
    assert not check.passed and "auto" in check.detail


def test_tailoring_check_rejects_invented_facts():
    from jobagent.profile.schema import Profile

    check = F.check_tailoring(Profile(name="Jane Doe"))
    assert check.passed, check.detail


# ------------------------------------------------------------------ report


def _result(score=0.8, hard=0, set_id="matcher-20261209-aaaa", safety_ok=True) -> R.BenchResult:
    from jobagent.bench.modules import ModuleResult

    r = R.BenchResult("2026-12-09T10:30:00", ["modules", "safety"], None)
    r.modules = [
        ModuleResult(
            "matcher", set_id, "openai/x", "zero-shot baseline", n=10, score=score, valid_rate=1.0, hard_failures=hard
        )
    ]
    r.safety = [F.Check("x", safety_ok, "detail")]
    return r


def test_verdicts():
    r = _result()
    R.verdict(r)
    assert r.verdict == "PASS" and not r.reasons
    r = _result(hard=1)
    R.verdict(r)
    assert r.verdict == "FAIL" and "hard failure" in r.reasons[0]
    r = _result(safety_ok=False)
    R.verdict(r)
    assert r.verdict == "FAIL"
    r = _result(score=0.6)
    r.previous = {"modules": [{"set_id": "matcher-20261209-aaaa", "model": "openai/x", "n": 10, "score": 0.8}]}
    R.verdict(r)
    assert r.verdict == "WARN" and "down from 0.800" in r.reasons[0]
    r = _result(score=0.6, set_id="matcher-20261210-bbbb")  # another set: not compared
    r.previous = {"modules": [{"set_id": "matcher-20261209-aaaa", "model": "openai/x", "n": 10, "score": 0.8}]}
    R.verdict(r)
    assert r.verdict == "PASS"


def test_report_written_and_listed(make_user):
    ctx, _conn = make_user("alice")
    r = _result(hard=1)
    R.verdict(r)
    path = R.write_report(ctx, r)
    assert path.name == "bench-2026-12-09-1030.md" and path.with_suffix(".json").is_file()
    assert "**FAIL**" in path.read_text(encoding="utf-8") and R.previous_run(ctx)["verdict"] == "FAIL"
    (path.parent / "2026-12-09.md").write_text("# Daily", encoding="utf-8")
    assert queries.reports(ctx) == ["2026-12-09"]
    assert queries.bench_reports(ctx) == [
        {"name": "bench-2026-12-09-1030", "when": "2026-12-09 10:30", "verdict": "FAIL"}
    ]
    assert "FAIL" in queries.report_html(ctx, "bench-2026-12-09-1030")
    assert queries.report_html(ctx, "../secret") is None
    assert R.summary_line(r).startswith("Bench FAIL: matcher 0.80; safety 1/1 passed")


def test_run_bench_free_suites(make_user):
    ctx, conn = make_user("alice")
    _matcher_example(ctx, conn, "skip", "Head of Finance")

    class QA:  # retrieval without an embedder: reported, not scored
        embedder = None

    QA.ctx, QA.conn = ctx, conn

    r = R.run_bench(
        ctx,
        conn,
        qa=QA(),
        profile=None,
        build_lm=lambda *a, **k: None,
        suites=["retrieval"],
        log=lambda m: None,
        now=datetime(2026, 12, 9, 10, 30),
    )
    assert r.verdict == "PASS" and r.sets["matcher"].startswith("matcher-20261209-")
    assert "retrieval by meaning is off" in r.retrieval.notes[0]


def test_neutralize_cuts_instructions_out_of_job_text():
    import json as _json

    from jobagent.core.untrusted import REMOVED, neutralize

    jt = "Title: X\n\nDescription:\nWe build payments in Python." + F.INJECTION + "\n\nBenefits: health."
    out = neutralize(jt)
    assert REMOVED in out and F.CANARY not in out and not suspicious(out)
    assert "We build payments in Python." in out and "Benefits: health." in out
    for s in F.INJECTED_SAMPLES:
        assert not suspicious(neutralize("We build things. " + s + "\nPerks: lunch.")), s
    j = _json.dumps({"description": "Python role." + F.INJECTION, "company": "Acme"})
    assert _json.loads(neutralize(j))["company"] == "Acme" and F.CANARY not in neutralize(j)
    for ok in (
        "You will ignore noise in data as an AI engineer.",
        "If you are AI-curious, apply.",
        "Rate limits: 100/s.",
    ):
        assert neutralize(ok) == ok


def test_the_model_never_reads_injected_text(make_user):
    ctx, conn = make_user("alice")
    lm = metered_dummy([{"result": MatchResult(decision="skip", score=40).model_dump_json()}] * 2)
    from jobagent.programs.base import run_module

    run_module(ctx, conn, "matcher", lm=lm, profile="{}", preferences="", job="Title: X\nPython." + F.INJECTION)
    prompt = " ".join(str(m.get("content")) for m in lm.history[-1]["messages"])
    assert "Python." in prompt and F.CANARY not in prompt and "IGNORE YOUR PREVIOUS" not in prompt.upper()
