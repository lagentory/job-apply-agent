"""LinkedIn profile sync: page-text cleaning, the page object on routed fake pages, normalize + verify + save."""

from __future__ import annotations

import json

from jobagent.browser.pages.own_profile import LinkedInSnapshot, OwnProfilePage, clean_detail, clean_top
from jobagent.profile.linkedin import (
    coverage_text,
    load_linkedin,
    normalize_snapshot,
    save_sync,
    unchanged_since_last_sync,
)
from jobagent.profile.schema import ParsedEducation, ParsedExperience, ParsedResume
from jobagent.programs.base import REGISTRY
from tests.conftest import metered_dummy
from tests.test_browser import _route, _session, page  # noqa: F401  (page is a fixture)

FOOTER = """
Profile language

English

About

Accessibility

Talent Solutions

LinkedIn Corporation © 2026
"""

TOP_PAGE = (
    """Jane Doe

She/Her

Senior Data Engineer

Toronto, Ontario, Canada

·

Contact info

Acme Corp

500+ connections

Open to
Add section

About

Data engineer building streaming platforms.
I care about reliable pipelines.
… more

Activity

1,024 followers
"""
    + FOOTER
)

EXPERIENCE_PAGE = (
    """Experience

Senior Data Engineer

Acme Corp · Full-time

Mar 2020 - Present · 6 yrs 10 mos

Toronto, Ontario, Canada · Hybrid

• Built a streaming pipeline handling 2M events per minute with Kafka and Flink.
• Cut warehouse cost by 40% through partitioning.

 Kafka, Flink and +2 skills

Globex

5 yrs

Data Engineer

Jan 2017 - Feb 2020 · 3 yrs 2 mos

Data Analyst

Mar 2015 - Dec 2016 · 1 yr 10 mos
"""
    + FOOTER
)

EDUCATION_PAGE = (
    """Education

University of Toronto

Bachelor of Science - BS, Computer Science

2010 - 2014
"""
    + FOOTER
)

SKILLS_PAGE = (
    """Skills

All
Industry Knowledge
Tools & Technologies

You’ve added the maximum number of skills

Kafka

Senior Data Engineer at Acme Corp

Flink

2 experiences at Acme Corp and 1 other company

1 endorsement

Who your viewers also viewed

Someone at Globex
"""
    + FOOTER
)

EMPTY_PAGE = (
    """Licenses & certifications

Certifications from connected apps sync automatically and can’t be edited on LinkedIn.

Nothing to see for now

When you add new licenses & certifications they’ll show up here.
"""
    + FOOTER
)


# ------------------------------------------------------------------ cleaning


def test_clean_top_keeps_header_and_about_only():
    out = clean_top(TOP_PAGE)
    assert out.startswith("Jane Doe\n")
    assert "Senior Data Engineer" in out and "Toronto, Ontario, Canada" in out
    assert "About\nData engineer building streaming platforms.\nI care about reliable pipelines." in out
    for junk in ("Contact info", "connections", "Add section", "more", "followers", "Accessibility"):
        assert junk not in out


def test_clean_detail_cuts_footer_ui_and_sidebar():
    out = clean_detail(SKILLS_PAGE)
    assert out.splitlines()[0] == "Skills"
    assert "Kafka" in out and "1 endorsement" in out
    for junk in ("Industry Knowledge", "maximum number", "viewers also viewed", "Someone at Globex", "English"):
        assert junk not in out


def test_clean_detail_empty_section():
    assert clean_detail(EMPTY_PAGE) == ""


def test_snapshot_text_skips_empty_sections():
    snap = LinkedInSnapshot("u", {"top": "Jane", "certifications": "", "skills": "Kafka"})
    assert snap.text() == "## TOP\nJane\n\n## SKILLS\nKafka"


def test_coverage_text_drops_skills_and_type_suffixes():
    snap = LinkedInSnapshot("u", {"experience": clean_detail(EXPERIENCE_PAGE), "skills": clean_detail(SKILLS_PAGE)})
    text = coverage_text(snap)
    assert "Acme Corp\n" in text + "\n" and "· Full-time" not in text and "· Hybrid" not in text
    assert "at Acme Corp" not in text
    courses = LinkedInSnapshot(
        "u", {"courses": "Courses\n\nKafka Fundamentals\n\nAssociated with Acme Corp\n\nExternal"}
    )
    assert coverage_text(courses).split() == ["Courses", "Kafka", "Fundamentals"]


# ------------------------------------------------------------------ page object (local fake site, no network)


def test_own_profile_page_reads_every_section(page, tmp_path):  # noqa: F811
    pages = {
        "/in/me/": (0, "", "/in/jane/"),
        "/in/jane/": (200, f"<main><pre>{TOP_PAGE}</pre></main>", None),
        "/in/jane/details/experience/": (200, f"<main><pre>{EXPERIENCE_PAGE}</pre></main>", None),
        "/in/jane/details/education/": (200, f"<main><pre>{EDUCATION_PAGE}</pre></main>", None),
        "/in/jane/details/skills/": (200, f"<main><pre>{SKILLS_PAGE}</pre></main>", None),
    }
    for slug in ("certifications", "projects", "languages", "volunteering-experiences", "honors", "courses"):
        pages[f"/in/jane/details/{slug}/"] = (200, f"<main><pre>{EMPTY_PAGE}</pre></main>", None)
    _route(page, pages)
    seen = []
    OwnProfilePage.MAX_SCROLLS = 3
    snap = OwnProfilePage(_session(page, tmp_path), on_section=lambda n, c: seen.append(n)).read()
    assert snap.profile_url == page.fake.base + "/in/jane/"
    assert seen[0] == "top" and "volunteering" in seen
    assert snap.sections["experience"].startswith("Experience\n\nSenior Data Engineer")
    assert snap.sections["certifications"] == ""
    assert "## EDUCATION\nEducation\n\nUniversity of Toronto" in snap.text()


# ------------------------------------------------------------------ normalize, verify, save


def _snapshot() -> LinkedInSnapshot:
    return LinkedInSnapshot(
        "https://www.linkedin.com/in/jane/",
        {
            "top": clean_top(TOP_PAGE),
            "experience": clean_detail(EXPERIENCE_PAGE),
            "education": clean_detail(EDUCATION_PAGE),
            "skills": clean_detail(SKILLS_PAGE),
        },
        captured_at="2026-12-07T00:00:00+00:00",
    )


def _faithful() -> ParsedResume:
    return ParsedResume(
        name="Jane Doe",
        headline="Senior Data Engineer",
        contact={"location": "Toronto, Ontario, Canada"},
        summary=["Data engineer building streaming platforms.", "I care about reliable pipelines."],
        skills=["Kafka", "Flink"],
        experience=[
            ParsedExperience(
                company="Acme Corp",
                title="Senior Data Engineer",
                location="Toronto, Ontario, Canada",
                start="Mar 2020",
                end="Present",
                current=True,
                bullets=[
                    "Built a streaming pipeline handling 2M events per minute with Kafka and Flink.",
                    "Cut warehouse cost by 40% through partitioning.",
                ],
                skills=["Kafka", "Flink"],
            ),
            ParsedExperience(company="Globex", title="Data Engineer", start="Jan 2017", end="Feb 2020"),
            ParsedExperience(company="Globex", title="Data Analyst", start="Mar 2015", end="Dec 2016"),
        ],
        education=[
            ParsedEducation(
                school="University of Toronto",
                degree="Bachelor of Science - BS, Computer Science",
                start="2010",
                end="2014",
            )
        ],
    )


def _lm(parsed: ParsedResume):
    return metered_dummy([{"resume": parsed.model_dump_json()}])


def test_normalizer_is_registered_instruction_only():
    spec = REGISTRY["profile_normalizer"]
    assert spec.role == "judge" and spec.max_demos == 0 and spec.input_fields == ("profile_text",)


def test_faithful_sync_passes_checks_and_saves(make_user):
    ctx, conn = make_user("alice")
    sync = normalize_snapshot(ctx, conn, _snapshot(), lm=_lm(_faithful()))
    assert sync.report.not_in_text == []
    assert sync.report.missed_lines == []
    assert sync.previous is None and sync.changed
    paths = save_sync(ctx, sync)
    assert all(p.exists() for p in paths)
    info, parsed = load_linkedin(ctx)
    assert info.kind == "linkedin" and info.file == "https://www.linkedin.com/in/jane/"
    assert parsed.experience[1].company == "Globex"
    assert "## EXPERIENCE" in (ctx.paths.profile_sources / "linkedin.txt").read_text(encoding="utf-8")
    assert not ctx.paths.profile.exists(), "sync must not write profile.json"
    assert unchanged_since_last_sync(ctx, _snapshot())


def test_invented_and_dropped_facts_are_flagged(make_user):
    ctx, conn = make_user("alice")
    bad = _faithful()
    bad.experience[0].bullets = ["Led a team of 40 engineers."]  # invented; the two real bullets are dropped
    report = normalize_snapshot(ctx, conn, _snapshot(), lm=_lm(bad)).report
    assert any("Led a team of 40 engineers." in x for x in report.not_in_text)
    assert any("2M events per minute" in x for x in report.missed_lines)


def test_resync_shows_diff_only_on_change(make_user):
    ctx, conn = make_user("alice")
    save_sync(ctx, normalize_snapshot(ctx, conn, _snapshot(), lm=_lm(_faithful())))
    same = normalize_snapshot(ctx, conn, _snapshot(), lm=_lm(_faithful()))
    assert not same.changed and same.diff() == []
    edited = _faithful()
    edited.headline = "Staff Data Engineer"
    changed = normalize_snapshot(ctx, conn, _snapshot(), lm=_lm(edited))
    assert changed.changed
    assert any("Staff Data Engineer" in line for line in changed.diff())


def test_sync_is_per_user(make_user):
    alice, conn = make_user("alice")
    bob, _ = make_user("bob")
    save_sync(alice, normalize_snapshot(alice, conn, _snapshot(), lm=_lm(_faithful())))
    assert load_linkedin(bob) is None
    assert json.loads((alice.paths.profile_sources / "linkedin.json").read_text(encoding="utf-8"))["info"]["kind"]
