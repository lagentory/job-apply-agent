"""'Have you ever worked for <Company>?' answered from the work history in code."""

import pytest

from jobagent.qa.employers import answer_from_history, asked_companies
from jobagent.qa.types import FormField

PROFILE = {
    "experience": [
        {"company": "Acme Analytics Inc."},
        {"company": "The Northwind Group Ltd"},
        {"company": "Match"},
    ]
}
YES_NO = ("Yes", "No")


@pytest.mark.parametrize(
    ("question", "names"),
    [
        ("Have you previously worked at StackAdapt?", ["StackAdapt"]),
        ("Have you ever worked for Globex (as an employee, intern, or contractor)?", ["Globex"]),
        ("Have you worked at G-P in the past?", ["G-P"]),
        ("Have you previously been employed by Coinbase in any capacity?", ["Coinbase"]),
        (
            "Have you ever been previously employed by Arc'teryx or parent company Amer Sports?",
            ["Arc'teryx", "Amer Sports"],
        ),
        (
            "Have you ever been employed by Lantern (or Employer Direct Healthcare)?",
            ["Lantern", "Employer Direct Healthcare"],
        ),
        ("Are you a former employee of Shopify?", ["Shopify"]),
    ],
)
def test_reads_the_companies_a_question_names(question, names):
    assert asked_companies(question, None) == names


@pytest.mark.parametrize(
    "question",
    [
        "Do you have any immediate family members or relatives currently employed at Lantern?",
        "Were you referred by someone who worked at Coinbase?",
        "If you have worked for Globex before, when and in which role?",
        "Have you worked for any of our clients?",
        "Have you worked with Kubernetes in production?",  # not a company question: no employer word
        "What is your current employer?",
    ],
)
def test_leaves_other_questions_alone(question):
    fld = FormField(question, "radio", YES_NO)
    assert answer_from_history(fld, PROFILE, "Globex") is None


def test_no_when_the_company_is_not_in_your_history():
    a = answer_from_history(
        FormField("Have you previously worked at StackAdapt?", "radio", YES_NO), PROFILE, "StackAdapt"
    )
    assert a and a.value == "No" and a.evidence == ["profile:experience"] and "StackAdapt" in a.reason


def test_picks_the_one_clear_no_option():
    options = (
        "No, Never Employed by or at Globex",
        "Current Globex Employee",
        "Former Globex Employee",
        "Former Contractor / Consultant at Globex",
    )
    fld = FormField("Have you ever worked for Globex (as an employee, intern, or contractor)?", "select", options)
    a = answer_from_history(fld, PROFILE, "Globex")
    assert a and a.value == "No, Never Employed by or at Globex"


def test_yes_with_the_role_as_evidence_ignoring_legal_suffixes():
    fld = FormField("Have you ever been employed by Acme Analytics?", "radio", YES_NO)
    a = answer_from_history(fld, PROFILE, "Acme Analytics")
    assert a and a.value == "Yes" and a.evidence == ["profile:experience[0].company"]
    fld = FormField("Have you worked for Northwind Group Limited before?", "radio", YES_NO)
    a = answer_from_history(fld, PROFILE, None)
    assert a and a.value == "Yes" and a.evidence == ["profile:experience[1].company"]


def test_this_company_means_the_job_s_company():
    fld = FormField("Have you previously worked for this company?", "radio", YES_NO)
    assert answer_from_history(fld, PROFILE, "Acme Analytics").value == "Yes"
    assert answer_from_history(fld, PROFILE, "Globex").value == "No"
    assert answer_from_history(fld, PROFILE, None) is None


def test_asks_you_when_unsure():
    # a partial name match ("Match" vs "Match Group") is too close to call
    fld = FormField("Have you been employed by Match Group, in any of its brands, previously?", "radio", YES_NO)
    assert answer_from_history(fld, PROFILE, "Match Group") is None
    # you worked there, but the choices ask in which capacity
    options = ("No, never", "Former employee", "Former intern")
    fld = FormField("Have you ever worked for Acme Analytics?", "select", options)
    assert answer_from_history(fld, PROFILE, None) is None
    # no work history, free text and written answers
    assert (
        answer_from_history(FormField("Have you worked at Globex?", "radio", YES_NO), {"experience": []}, None) is None
    )
    assert answer_from_history(FormField("Have you worked at Globex?", "textarea"), PROFILE, None) is None
