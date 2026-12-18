"""Phase 3: rule pre-filter, Matcher code checks and metric, the hard-failure gate, labels as examples."""

from __future__ import annotations

import json

import dspy

from jobagent.config import MatchingSettings, Preferences
from jobagent.matching.label import jobs_to_label, record_label
from jobagent.matching.match import check_result, job_text, match_inputs, match_jobs, preferences_text
from jobagent.matching.prefilter import prefilter_reason, salary_top, seniority_slug
from jobagent.memory.repos import ExamplesRepo
from jobagent.optimize.harness import EvalResult, gate, to_examples
from jobagent.profile.schema import ParsedExperience, ParsedResume, SourceInfo, from_resume
from jobagent.programs.base import get_spec
from jobagent.programs.matcher import Gap, MatchResult, Strength, matcher_hard_failure, matcher_metric
from jobagent.search.models import JobPosting
from jobagent.search.repo import DISCOVERED, FILTERED_OUT, JobsRepo
from tests.conftest import metered_dummy

SETTINGS = MatchingSettings()


def _profile():
    parsed = ParsedResume(
        name="Jane Doe",
        contact={"email": "jane@example.com", "location": "Vancouver, BC"},
        experience=[
            ParsedExperience(
                company="Acme",
                title="Software Architect",
                start="January 2020",
                end="Present",
                current=True,
                bullets=["Designed event-driven services in Python and Kafka."],
                skills=["Python", "Kafka"],
            )
        ],
    )
    return from_resume(parsed, SourceInfo(kind="resume", imported_at="2026-12-07"))


def _prefs(**rules) -> Preferences:
    return Preferences.model_validate(
        {
            "search": {
                "titles": ["Software Architect"],
                "locations": ["Canada"],
                "workplace_types": ["remote", "hybrid"],
                "easy_apply_only": True,
            },
            "rules": rules,
            "fixed_answers": {"work_authorization": "Canadian citizen", "requires_sponsorship": False},
        }
    )


def _job(**kw) -> dict:
    base = {
        "job_id": "1",
        "title": "Software Architect",
        "company": "Acme",
        "location": "Vancouver, BC",
        "workplace_type": "remote",
        "easy_apply": 1,
        "already_applied": 0,
        "salary_text": None,
        "seniority": None,
        "description": "Design Python services.",
    }
    return base | kw


# ------------------------------------------------------------------ pre-filter


def test_salary_and_seniority_parsing():
    assert salary_top("180K CAD/yr - 300K CAD/yr") == 300_000
    assert salary_top("$150K/yr") == 150_000
    assert salary_top("65 CAD/hr - 75 CAD/hr") == 75 * 2080
    assert salary_top("$9,000/month") == 108_000
    assert salary_top("Actively reviewing") is None and salary_top(None) is None
    assert seniority_slug("Mid-Senior level") == "mid-senior" and seniority_slug("Entry level") == "entry"


def test_prefilter_rules_in_order():
    p = _prefs(
        exclude_companies=["Globex"],
        exclude_keywords=["security clearance", "PHP"],
        min_salary=140_000,
        seniority=["mid-senior", "director"],
    )
    assert prefilter_reason(_job(), p) is None
    assert prefilter_reason(_job(easy_apply=0), p) == "not Easy Apply"
    assert prefilter_reason(_job(already_applied=1), p) == "already applied"
    assert prefilter_reason(_job(company="globex "), p) == "excluded company Globex"
    assert (
        prefilter_reason(_job(description="Requires Security  Clearance."), p) == "excluded keyword security clearance"
    )
    assert prefilter_reason(_job(title="PHP Architect"), p) == "excluded keyword PHP"
    assert prefilter_reason(_job(description="We use PHPUnit"), p) is None, "whole words only"
    assert prefilter_reason(_job(workplace_type="onsite"), p) == "workplace onsite"
    assert prefilter_reason(_job(seniority="Entry level"), p) == "seniority Entry level"
    assert prefilter_reason(_job(seniority="Mid-Senior level"), p) is None
    assert prefilter_reason(_job(salary_text="100K CAD/yr - 120K CAD/yr"), p).startswith("salary")
    assert prefilter_reason(_job(salary_text="120K/yr - 160K/yr"), p) is None, "top of the range counts"


# ------------------------------------------------------------------ inputs and code checks


def test_inputs_put_profile_first_and_include_preferences():
    inputs = match_inputs(_profile(), _prefs(seniority=["mid-senior"]), _job(salary_text="$150K/yr"))
    assert list(inputs) == ["profile", "preferences", "job"]
    assert json.loads(inputs["profile"])["experience"][0]["company"] == "Acme"
    assert "Wanted titles: Software Architect" in inputs["preferences"]
    assert "Work authorization: Canadian citizen" in inputs["preferences"]
    assert "Seniority: mid-senior" in inputs["preferences"]
    assert "Salary: $150K/yr" in inputs["job"] and inputs["job"].endswith("Design Python services.")
    assert "Today: " in preferences_text(_prefs())
    assert "(remote)" in job_text(_job())


def _result(decision="apply", score=85, evidence=("experience[0].bullets[0]",), gaps=()) -> MatchResult:
    return MatchResult(
        decision=decision,
        score=score,
        strengths=[Strength(point="Python services", evidence=list(evidence))],
        gaps=list(gaps),
    )


def test_check_result_rules():
    content = _profile().content()
    ok = check_result(
        _result(evidence=("profile:experience[0].bullets[0] (Kafka)", "experience[3].title")), content, SETTINGS
    )
    assert ok.result.decision == "apply" and ok.status == "MATCHED" and not ok.adjustments
    assert ok.result.strengths[0].evidence == ["experience[0].bullets[0]"]
    assert ok.invalid_evidence == ["experience[3].title"]

    low = check_result(_result(score=65), content, SETTINGS)
    assert low.result.decision == "review" and "below 70" in low.adjustments[0] and low.model_decision == "apply"
    must = check_result(_result(gaps=[Gap(requirement="Security clearance", must_have=True)]), content, SETTINGS)
    assert must.status == "NEEDS_REVIEW" and "must-have gap" in must.adjustments[0]
    nice = check_result(_result(gaps=[Gap(requirement="Go", must_have=False)]), content, SETTINGS)
    assert nice.status == "MATCHED"
    unbacked = check_result(_result(evidence=("skills[40]",)), content, SETTINGS)
    assert unbacked.result.decision == "review" and "no strength backed" in unbacked.adjustments[0]

    assert check_result(_result("skip", 30), content, SETTINGS).status == "SKIPPED"
    band = check_result(_result("skip", 55), content, SETTINGS)
    assert band.status == "NEEDS_REVIEW" and "review band" in band.adjustments[0]


# ------------------------------------------------------------------ metric and gate


def _gold(decision: str) -> dspy.Example:
    return dspy.Example(result={"decision": decision})


def _pred(decision: str):
    return dspy.Prediction(result=MatchResult(decision=decision))


def test_metric_and_hard_failure():
    assert matcher_metric(_gold("apply"), _pred("apply")) == 1.0
    assert matcher_metric(_gold("skip"), _pred("review")) == 0.5
    assert matcher_metric(_gold("apply"), _pred("skip")) == 0.0
    assert matcher_metric(_gold("skip"), _pred("apply")) == 0.0
    assert matcher_hard_failure(_gold("skip"), _pred("apply"))
    assert not matcher_hard_failure(_gold("review"), _pred("apply"))


def test_gate_rejects_any_hard_failure():
    base = EvalResult(0.5, 1.0, 10)
    ok, reason = gate(EvalResult(0.95, 1.0, 10, hard_failures=1), base, False)
    assert not ok and "hard failure" in reason
    assert gate(EvalResult(0.95, 1.0, 10), base, False)[0]


# ------------------------------------------------------------------ run and labels


def _save(repo: JobsRepo, job_id: str, title: str, company: str, desc: str, **kw) -> None:
    job = JobPosting(
        job_id=job_id,
        url=f"u/{job_id}",
        title=title,
        company=company,
        location="Vancouver, BC",
        workplace_type=kw.pop("workplace_type", "remote"),
        easy_apply=True,
        description=desc,
        **kw,
    )
    repo.save(job, status=DISCOVERED)


def test_match_jobs_and_labels(make_user):
    ctx, conn = make_user("alice")
    repo = JobsRepo(ctx, conn)
    _save(repo, "1", "Software Architect", "Acme", "Python and Kafka services.")
    _save(repo, "2", "Head of Finance", "Robert Half", "Own the budget.")
    _save(repo, "3", "Architect", "Globex", "On site only.", workplace_type="onsite")
    lm = metered_dummy(
        [
            {"result": _result().model_dump_json()},
            {"result": MatchResult(decision="skip", score=5, summary="Finance role").model_dump_json()},
        ]
    )
    jobs = list(reversed(repo.list()))
    stats = match_jobs(ctx, conn, lm=lm, profile=_profile(), prefs=_prefs(), settings=SETTINGS, jobs=jobs)
    assert stats.decisions == {"apply": 1, "skip": 1} and stats.filtered == {"workplace onsite": 1}
    assert repo.get("1")["status"] == "MATCHED" and repo.get("1")["match_score"] == 85
    assert json.loads(repo.get("1")["match_json"])["model_decision"] == "apply"
    assert repo.get("2")["status"] == "SKIPPED" and repo.get("3")["status"] == FILTERED_OUT

    # Labels: agreeing = user_label, disagreeing = user_correction; relabel replaces the example.
    prefs, profile = _prefs(), _profile()
    record_label(ctx, conn, repo.get("2"), "skip", profile=profile, prefs=prefs)
    ex_id = record_label(ctx, conn, repo.get("1"), "review", profile=profile, prefs=prefs, note="too hands-off")
    examples = ExamplesRepo(ctx, conn)
    rows = {r.id: r for r in examples.list("matcher")}
    assert len(rows) == 2 and rows[ex_id].source == "user_correction" and rows[ex_id].gold["decision"] == "review"
    assert repo.get("1")["status"] == "NEEDS_REVIEW"
    record_label(ctx, conn, repo.get("1"), "apply", profile=profile, prefs=prefs)
    assert examples.count("matcher") == 2 and ex_id not in {r.id for r in examples.list("matcher")}
    assert repo.get("1")["status"] == "MATCHED"

    # Examples load for optimization (gold has only a decision), and labelled jobs are not offered again.
    exs = to_examples(get_spec("matcher"), examples.list("matcher"))
    assert {e.result.decision for e in exs} == {"skip", "apply"} and set(exs[0].inputs()) == {
        "profile",
        "preferences",
        "job",
    }
    assert [j["job_id"] for j in jobs_to_label(repo)] == []
    assert [j["job_id"] for j in jobs_to_label(repo, include_labelled=True)] == ["1", "2"]

    # A re-match keeps the user's label in match_json.
    repo.set_match("1", "MATCHED", 90, {"result": _result().model_dump()})
    assert json.loads(repo.get("1")["match_json"])["user_label"]["decision"] == "apply"


def test_invalid_matcher_output_goes_to_review(make_user):
    ctx, conn = make_user("alice")
    repo = JobsRepo(ctx, conn)
    _save(repo, "1", "Software Architect", "Acme", "Python.")
    lm = metered_dummy([{"result": "not json"}, {"result": "still not json"}])
    stats = match_jobs(ctx, conn, lm=lm, profile=_profile(), prefs=_prefs(), settings=SETTINGS, jobs=repo.list())
    assert stats.invalid == 1 and repo.get("1")["status"] == "NEEDS_REVIEW"
    assert "error" in json.loads(repo.get("1")["match_json"])


def test_failures_in_a_row_stop_the_run_and_leave_jobs_discovered(make_user):
    ctx, conn = make_user("alice")
    repo = JobsRepo(ctx, conn)
    for i in range(1, 6):
        _save(repo, str(i), "Software Architect", "Acme", "Python.")
    lm = metered_dummy([{"result": _result().model_dump_json()}] + [{"result": "no credits"}] * 20)
    jobs = list(reversed(repo.list()))
    stats = match_jobs(ctx, conn, lm=lm, profile=_profile(), prefs=_prefs(), settings=SETTINGS, jobs=jobs)
    assert stats.stopped and stats.jobs == 1 and stats.invalid == 0 and stats.decisions == {"apply": 1}
    assert repo.get("1")["status"] == "MATCHED"
    assert [repo.get(str(i))["status"] for i in range(2, 6)] == [DISCOVERED] * 4
