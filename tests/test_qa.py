from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import dspy
import pytest
import yaml

from jobagent.config import Preferences
from jobagent.llm.embeddings import HashEmbedder
from jobagent.memory.repos import ExamplesRepo
from jobagent.profile.schema import ParsedExperience, ParsedResume, SourceInfo, from_resume
from jobagent.programs.answer_synthesizer import AnswerDraft, synthesizer_metric
from jobagent.programs.question_classifier import QuestionClass, classifier_metric
from jobagent.qa.experience import parse_month, years_by_skill
from jobagent.qa.memory import AnswersRepo, CatalogRepo
from jobagent.qa.pipeline import QAContext, answer_question, record_user_answer
from jobagent.qa.seed import guess_field, import_answers, seed_classifier_examples
from jobagent.qa.types import FormField, JobContext, map_to_field, normalize_key
from tests.conftest import metered_dummy

TODAY = date(2026, 12, 7)
YES_NO = ("Yes", "No")


def _profile():
    parsed = ParsedResume(
        name="Jane Doe",
        contact={"email": "jane@example.com", "location": "Toronto, ON"},
        experience=[
            ParsedExperience(
                company="Acme",
                title="Staff Engineer",
                start="January 2022",
                end="Present",
                current=True,
                bullets=["Built Kafka pipelines in Python."],
                skills=["Python", "Kafka"],
            ),
            ParsedExperience(
                company="Initech",
                title="Developer",
                start="2015",
                end="December 2021",
                bullets=["Wrote Java services."],
                skills=["Java", "Python"],
            ),
        ],
    )
    return from_resume(parsed, SourceInfo(kind="resume", imported_at="2026-12-07"))


def _cls(key: str, category: str) -> dict:
    return {"result": QuestionClass(canonical_key=key, category=category).model_dump_json()}


def _draft(**kw) -> dict:
    return {"draft": AnswerDraft(**kw).model_dump_json()}


@pytest.fixture
def qa_for(make_user):
    def _make(user="alice", *, fast=(), judge=(), fixed=None, profile=True):
        ctx, conn = make_user(user)
        return QAContext(
            ctx=ctx,
            conn=conn,
            preferences=Preferences(fixed_answers=fixed or {}),
            profile=_profile() if profile else None,
            fast_lm=metered_dummy(list(fast)),
            judge_lm=metered_dummy(list(judge)),
            embedder=HashEmbedder(64),
            today=TODAY,
        )

    return _make


# ------------------------------------------------------------------ helpers


def test_map_to_field() -> None:
    radio = FormField("q", "radio", YES_NO)
    assert map_to_field(False, radio) == "No" and map_to_field("y", radio) == "Yes"
    assert map_to_field("Maybe", radio) is None
    assert map_to_field("8", FormField("q", "number")) == "8"
    assert map_to_field("eight", FormField("q", "number")) is None
    assert map_to_field("Authorized in Canada", FormField("q", "text")) == "Authorized in Canada"


def test_normalize_key() -> None:
    assert normalize_key(" Years_Experience:React.js ") == "years_experience:reactjs"
    assert normalize_key("work authorization:US") == "work_authorization:us"
    assert normalize_key("years_experience:C#") == "years_experience:csharp"


def test_years_by_skill_merges_overlaps_and_counts_present() -> None:
    assert parse_month("November 2025", end=False, today=TODAY) == (2025, 11)
    assert parse_month("2015", end=False, today=TODAY) == (2015, 1)
    assert parse_month("2015", end=True, today=TODAY) == (2015, 12)
    y = years_by_skill(_profile(), TODAY)
    assert y["python"] == y["total"] == pytest.approx(12.0)  # Jan 2015 .. Dec 2026, no double counting
    assert y["kafka"] == pytest.approx(5.0) and y["java"] == pytest.approx(7.0)


# ---------------------------------------------------------------- sensitive


def test_sensitive_uses_fixed_answer_and_never_calls_the_answer_model(qa_for) -> None:
    qa = qa_for(fast=[_cls("requires_sponsorship", "sensitive")], fixed={"requires_sponsorship": False})
    res = answer_question(qa, FormField("Will you require sponsorship?", "radio", YES_NO))
    assert (
        res.value == "No"
        and res.source == "fixed"
        and res.evidence == ["preferences:fixed_answers.requires_sponsorship"]
    )
    assert qa.judge_lm.history == []


def test_code_overrides_model_on_what_is_sensitive(qa_for) -> None:
    qa = qa_for(fast=[_cls("gender", "factual_profile")], fixed={"gender": "Decline to answer"})
    res = answer_question(qa, FormField("Gender", "select", ("Male", "Female", "Decline to answer")))
    assert res.category == "sensitive" and res.value == "Decline to answer" and qa.judge_lm.history == []


def test_country_specific_question_does_not_reuse_generic_fixed_answer(qa_for) -> None:
    qa = qa_for(fast=[_cls("requires_sponsorship:us", "sensitive")], fixed={"requires_sponsorship": False})
    fld = FormField("Will you require H-1B sponsorship to work in the US?", "radio", YES_NO)
    res = answer_question(qa, fld)
    assert res.needs_user and res.value is None and qa.judge_lm.history == []

    record_user_answer(qa, fld, res, "No")
    again = answer_question(qa, fld)  # exact question remembered: no model call at all
    assert again.value == "No" and again.source == "history" and len(qa.fast_lm.history) == 1


def test_fixed_answer_that_does_not_fit_options_asks_with_best_guess(qa_for) -> None:
    qa = qa_for(fast=[_cls("work_authorization", "sensitive")], fixed={"work_authorization": "Canadian citizen"})
    res = answer_question(qa, FormField("Are you authorized to work here?", "radio", YES_NO))
    assert res.needs_user and res.best_guess == "Canadian citizen"


def test_explicit_null_fixed_answer_means_ask(qa_for) -> None:
    qa = qa_for(fast=[_cls("salary_expectation", "sensitive")], fixed={"salary_expectation": None})
    assert answer_question(qa, FormField("Desired salary?", "number")).needs_user


# ------------------------------------------------------------ synthesizer


def test_profile_answer_with_valid_evidence_is_filled(qa_for) -> None:
    qa = qa_for(
        fast=[_cls("has_skill:kafka", "factual_profile")],
        judge=[
            _draft(
                needs_user=False,
                value="Yes",
                source="profile",
                evidence=["profile:experience[0].bullets[0]"],
                confidence=0.95,
            )
        ],
    )
    res = answer_question(qa, FormField("Do you have Kafka experience?", "radio", YES_NO))
    assert res.value == "Yes" and res.source == "profile" and not res.needs_user


@pytest.mark.parametrize(
    ("draft", "category", "why"),
    [
        (
            dict(value="Yes", source="profile", evidence=["profile:experience[7]"], confidence=0.95),
            "factual_profile",
            "doesn't exist",
        ),
        (dict(value="Yes", source="profile", evidence=[], confidence=0.95), "factual_profile", "no evidence"),
        (
            dict(value="Maybe", source="profile", evidence=["profile:name"], confidence=0.95),
            "factual_profile",
            "doesn't fit",
        ),
        (dict(value="Yes", source="profile", evidence=["profile:name"], confidence=0.5), "factual_profile", "below"),
        (
            dict(value="Yes", source="profile", evidence=["profile:contact.location"], confidence=0.95),
            "preference",
            "preferences",
        ),
        (
            dict(value="I love it", source="llm_inferred", evidence=["profile:name"], confidence=0.95),
            "open_ended",
            "reviewed",
        ),
    ],
)
def test_code_checks_send_unsafe_answers_to_you(qa_for, draft, category, why) -> None:
    qa = qa_for(fast=[_cls("some_key", category)], judge=[_draft(needs_user=False, **draft)])
    options = () if category == "open_ended" else YES_NO
    res = answer_question(qa, FormField("Q?", "radio" if options else "textarea", options))
    assert res.needs_user and res.value is None and why in res.reason
    assert res.best_guess == draft["value"]


def test_model_saying_needs_user_asks_and_records_should_ask_example(qa_for) -> None:
    qa = qa_for(
        fast=[_cls("certification:aws", "factual_profile")],
        judge=[_draft(needs_user=True, reason="No certification in profile.")],
    )
    fld = FormField("Do you hold an AWS certification?", "radio", YES_NO)
    res = answer_question(qa, fld)
    assert res.needs_user and res.best_guess is None
    record_user_answer(qa, fld, res, "No")
    (ex,) = ExamplesRepo(qa.ctx, qa.conn).list("answer_synthesizer")
    assert ex.gold["needs_user"] is True and ex.source == "user_label"  # asking was the right call


def test_correcting_a_guess_records_a_correction(qa_for) -> None:
    qa = qa_for(
        fast=[_cls("has_skill:kafka", "factual_profile")],
        judge=[_draft(needs_user=False, value="Yes", source="profile", evidence=["profile:name"], confidence=0.5)],
    )
    fld = FormField("Kafka in production?", "radio", YES_NO)
    res = answer_question(qa, fld)
    record_user_answer(qa, fld, res, "No")
    (ex,) = ExamplesRepo(qa.ctx, qa.conn).list("answer_synthesizer")
    assert ex.gold["value"] == "No" and ex.source == "user_correction"


def test_same_key_reused_from_memory_without_answer_model(qa_for) -> None:
    qa = qa_for(
        fast=[_cls("commute_ok", "preference"), _cls("commute_ok", "preference")], judge=[_draft(needs_user=True)]
    )
    first = FormField("Can you commute to our office?", "radio", YES_NO)
    res = answer_question(qa, first)
    record_user_answer(qa, first, res, "Yes")
    res2 = answer_question(qa, FormField("Are you comfortable commuting to this job's location?", "radio", ("Y", "N")))
    assert res2.value == "Y" and res2.source == "history" and len(qa.judge_lm.history) == 1


def test_computed_years_is_a_best_guess_you_confirm_once(qa_for) -> None:
    qa = qa_for(fast=[_cls("years_experience:python", "factual_profile")] * 2)
    fld = FormField("How many years of Python?", "number")
    res = answer_question(qa, fld)
    assert res.needs_user and res.best_guess == "12" and res.source == "computed"
    assert "profile:experience[0]" in res.evidence and qa.judge_lm.history == []
    record_user_answer(qa, fld, res, "10")
    again = answer_question(qa, FormField("Years of experience with Python?", "number"))
    assert again.value == "10" and again.source == "history"


def test_answers_are_per_user(qa_for) -> None:
    a = qa_for("alice", fast=[_cls("commute_ok", "preference")], judge=[_draft(needs_user=True)])
    fld = FormField("Can you commute?", "radio", YES_NO)
    record_user_answer(a, fld, answer_question(a, fld), "Yes")
    b = qa_for("bob", fast=[_cls("commute_ok", "preference")], judge=[_draft(needs_user=True)])
    assert answer_question(b, fld).needs_user
    assert AnswersRepo(b.ctx, b.conn).list() == []
    assert json.loads(
        b.catalog.conn.execute(
            "SELECT example_phrasings_json FROM question_catalog WHERE canonical_key='commute_ok'"
        ).fetchone()[0]
    )  # the shared catalog learned the phrasing, never the answer
    assert "Yes" not in [r[0] for r in b.conn.execute("SELECT example_phrasings_json FROM question_catalog")]


# ----------------------------------------------------------------- seeding


def test_guess_field() -> None:
    assert guess_field("How many years of Java?").field_type == "number"
    assert guess_field("Are you willing to relocate?").options == YES_NO
    assert guess_field("Cover letter").field_type == "text"


def test_seed_classifier_examples_from_catalog(qa_for) -> None:
    qa = qa_for()
    n = seed_classifier_examples(qa.ctx, qa.conn, "keys")
    assert n == sum(len(p) for _, _, p in CatalogRepo(qa.conn).all())
    assert seed_classifier_examples(qa.ctx, qa.conn, "keys") == 0  # idempotent


def test_import_answers_saves_memory_and_examples(qa_for, tmp_path: Path) -> None:
    qa = qa_for()
    entries = [
        {
            "question": "Are you willing to relocate?",
            "key": "willing_to_relocate",
            "category": "sensitive",
            "field_type": "radio",
            "options": ["Yes", "No"],
            "answer": "No",
            "should_ask": False,
        },
        {
            "question": "Are you open to contract?",
            "key": "employment_type_ok:contract",
            "category": "preference",
            "field_type": "radio",
            "options": ["Yes", "No"],
            "answer": "Yes",
            "should_ask": True,
        },
        {"question": "Cover letter", "key": "cover_letter", "category": "open_ended", "answer": ""},
    ]
    f = tmp_path / "seed.yaml"
    f.write_text(yaml.safe_dump(entries), encoding="utf-8")
    assert import_answers(qa, f) == {"saved": 2, "skipped": 1, "examples": 1}  # no example for sensitive
    (ex,) = ExamplesRepo(qa.ctx, qa.conn).list("answer_synthesizer")
    assert ex.gold["needs_user"] is True and ex.inputs["past_answers"] == "[]"
    assert len(AnswersRepo(qa.ctx, qa.conn).list(approved_only=True)) == 2


# ----------------------------------------------------------------- metrics


def test_synthesizer_metric_never_rewards_guessing() -> None:
    should_ask = dspy.Example(draft=AnswerDraft(needs_user=True), field_type="radio", category="factual_profile")
    assert synthesizer_metric(should_ask, dspy.Prediction(draft=AnswerDraft(needs_user=False, value="Yes"))) == 0.0
    assert synthesizer_metric(should_ask, dspy.Prediction(draft=AnswerDraft(needs_user=True))) == 1.0
    known = dspy.Example(
        draft=AnswerDraft(needs_user=False, value="Yes"), field_type="radio", category="factual_profile"
    )
    assert synthesizer_metric(known, dspy.Prediction(draft=AnswerDraft(needs_user=True))) == 0.2
    assert synthesizer_metric(known, dspy.Prediction(draft=AnswerDraft(needs_user=False, value="yes"))) == 1.0
    assert synthesizer_metric(known, dspy.Prediction(draft=AnswerDraft(needs_user=False, value="No"))) == 0.0


def test_classifier_metric() -> None:
    gold = dspy.Example(result=QuestionClass(canonical_key="gender", category="sensitive"))
    assert (
        classifier_metric(gold, dspy.Prediction(result=QuestionClass(canonical_key="gender", category="sensitive")))
        == 1
    )
    assert (
        classifier_metric(gold, dspy.Prediction(result=QuestionClass(canonical_key="sex", category="sensitive"))) == 0.5
    )


def test_job_context_text() -> None:
    assert JobContext().as_text() == "(no job context)"
    assert "Acme" in JobContext(company="Acme", title="Eng").as_text()


def test_evidence_pointers_are_read_leniently_but_must_exist(qa_for) -> None:
    from jobagent.qa.pipeline import canonical_evidence

    qa = qa_for()
    valid, bad = canonical_evidence(
        qa,
        [
            "experience[0].company = Acme; current = true",
            "profile.contact.location: Toronto, ON",
            "profile:experience[1].bullets[0]",
            "computed_facts.years_experience.python: 12",
            "memory:abc",
            "experience[5].company",
            "profile:certifications",
        ],
        {"memory:abc"},
    )
    assert valid == [
        "profile:experience[0].company",
        "profile:contact.location",
        "profile:experience[1].bullets[0]",
        "computed:years:python",
        "memory:abc",
    ]
    assert bad == ["experience[5].company", "profile:certifications"]  # missing role; empty section


def test_fixed_sentence_answer_maps_to_yes_no() -> None:
    radio = FormField("Do you have a disability?", "radio", YES_NO)
    assert map_to_field("No, I do not have a disability", radio) == "No"
    assert map_to_field("Not sure", radio) is None


def test_computed_years_from_the_model_also_need_confirmation(qa_for) -> None:
    qa = qa_for(
        fast=[_cls("years_experience:people_management", "factual_profile")],
        judge=[
            _draft(needs_user=False, value="6", source="computed", evidence=["computed:years:python"], confidence=0.95)
        ],
    )
    res = answer_question(qa, FormField("Years managing teams?", "number"))
    assert res.needs_user and res.best_guess == "6" and "confirm them once" in res.reason


def test_saved_answer_ids_starting_with_a_digit_are_valid_evidence(qa_for) -> None:
    from jobagent.qa.pipeline import canonical_evidence

    qa = qa_for()
    ids = {"memory:5b0fc91c4b9b492096517ebacceb2d0e", "memory:abc"}
    valid, bad = canonical_evidence(
        qa,
        [
            "memory:5b0fc91c4b9b492096517ebacceb2d0e (LinkedIn Job Ad)",
            "5b0fc91c4b9b492096517ebacceb2d0e",
            "memory:9999999999999999",
            "memory:abc",
        ],
        ids,
    )
    assert valid == ["memory:5b0fc91c4b9b492096517ebacceb2d0e", "memory:abc"]
    assert bad == ["memory:9999999999999999"]


def test_model_answer_citing_a_past_answer_is_filled(qa_for) -> None:
    qa = qa_for(fast=[_cls("heard_about_us", "preference")])
    old = FormField("How did you hear about this job?", "text")
    ans_id = qa.answers.add(old, None, "LinkedIn Job Ad", "user", approved=True)
    qa.judge_lm = metered_dummy(
        [
            _draft(
                value="LinkedIn - Job Posting",
                source="history",
                evidence=[f"memory:{ans_id}"],
                confidence=0.95,
                reason="Your past answer.",
                needs_user=False,
            )
        ]
    )
    fld = FormField("Where did you first hear about this job?", "select", ("Indeed", "LinkedIn - Job Posting"))
    qa.embedder = HashEmbedder(64)
    res = answer_question(qa, fld)
    # either reused directly or via the model citing the answer; never sent to you
    assert res.value == "LinkedIn - Job Posting" and not res.needs_user


def test_key_answers_types_saved_answers_and_reworded_copies_reuse_them(qa_for) -> None:
    from jobagent.qa.pipeline import key_answers

    qa = qa_for(fast=[_cls("has_skill:dotnet", "factual_profile")])
    qa.answers.add(FormField("Do you have .NET/C# experience?", "radio", YES_NO), None, "Yes", "user", approved=True)
    qa.answers.add(FormField("LinkedIn Profile URL", "text"), None, "x", "user", approved=True)
    out = key_answers(qa)
    assert out == {"keyed": 2, "model_calls": 1, "failed": 0}  # the LinkedIn one matched the catalog for free
    assert qa.answers.unkeyed() == []
    assert len(qa.fast_lm.history) == 1
    qa.fast_lm = metered_dummy([_cls("has_skill:dotnet", "factual_profile")])
    res = answer_question(qa, FormField("Experience with .NET and C#?", "radio", YES_NO))
    assert res.value == "Yes" and res.source == "history" and len(qa.judge_lm.history) == 0


def test_job_specific_questions_stay_with_their_job(qa_for) -> None:
    from jobagent.qa.pipeline import key_answers
    from jobagent.qa.types import job_specific

    assert job_specific("Have you been employed by Match Group, in any of its brands, previously?", "Match Group")
    assert job_specific("Were you referred to Lantern by a current Lantern Employee?", "Lantern")
    assert job_specific("Do you have any immediate family members currently employed at Lantern?")
    assert job_specific("The base salary range for this role is CAD $160,000 to $180,000. Does this align?")
    assert job_specific("Anything", key="previously_employed_here")
    assert not job_specific("Do you have .NET/C# experience?", "Lantern")
    assert not job_specific("How did you hear about this job?", "Lantern")
    assert not job_specific("Which office work arrangements would you consider?", key="workplace_arrangement")
    assert not job_specific("Are you a close relative of a government official?")

    key = "previously_employed_here"
    qa = qa_for(fast=[_cls(key, "factual_profile")] * 3, judge=[_draft(needs_user=True)] * 2)
    fld = FormField("Have you previously interviewed with us?", "radio", YES_NO)
    res = answer_question(qa, fld, JobContext(company="Lantern", job_id="J1"))
    record_user_answer(qa, fld, res, "No", job=JobContext(company="Lantern", job_id="J1"))
    assert qa.answers.list() == [] and len(qa.answers.list(include_job_only=True)) == 1  # not a reusable answer
    same = answer_question(qa, fld, JobContext(company="Lantern", job_id="J1"))
    assert same.value == "No" and same.trace["step"] == "this_job"
    other = answer_question(qa, fld, JobContext(company="Match Group", job_id="J2"))
    assert other.value is None and other.needs_user  # asked again for another job

    # an old Questions-page answer about one employer is moved out of the reusable answers
    qa.answers.add(
        FormField("Were you referred to Lantern by a current Lantern Employee?", "radio", YES_NO),
        None,
        "No",
        "user",
        approved=True,
        company="Lantern",
        job_id="J1",
    )
    assert key_answers(qa)["keyed"] == 0 and qa.answers.unkeyed() == [] and len(qa.answers.list()) == 0


def test_worked_for_company_answered_from_work_history_without_a_model(qa_for) -> None:
    qa = qa_for()  # no model replies queued: any model call would fail the test
    job = JobContext(company="Globex", job_id="K1")
    res = answer_question(
        qa, FormField("Have you ever worked for Globex (as an employee, intern, or contractor)?", "radio", YES_NO), job
    )
    assert res.value == "No" and res.source == "profile" and not res.needs_user
    assert res.trace["step"] == "work_history" and res.evidence == ["profile:experience"]
    assert res.canonical_key == "previously_employed_here"
    res = answer_question(qa, FormField("Have you previously been employed by Initech?", "radio", YES_NO), job)
    assert res.value == "Yes" and res.evidence == ["profile:experience[1].company"]
    # relatives are not in the profile: the usual steps run (here the classifier, which has no reply)
    res = answer_question(qa, FormField("Do you have relatives employed at Globex?", "radio", YES_NO), job)
    assert res.trace.get("step") != "work_history"
