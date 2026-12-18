"""ATS resume rendering: layout, DOCX and PDF structure, and the read-back check."""

from __future__ import annotations

import docx
import pytest

from jobagent.config import ResumeSettings
from jobagent.profile.schema import (
    Contact,
    Profile,
    ProfileActivity,
    ProfileEducation,
    ProfileExperience,
)
from jobagent.resume import render
from jobagent.resume.render import check_rendered, file_stem, layout, render_resume


def _profile(**overrides) -> Profile:
    p = Profile(
        name="Jane Doe",
        headline="Senior Data Engineer",
        contact=Contact(
            email="jane@example.com",
            phone="416-555-0100",
            location="Toronto, ON",
            linkedin_url="https://www.linkedin.com/in/janedoe/",
            work_status="Canadian Citizen",
        ),
        summary=["Data engineer building streaming platforms.", "Led teams of 6 engineers."],
        skills=["Python", "Kafka", "C#/.NET", "Flink CDC"],
        experience=[
            ProfileExperience(
                company="Acme Corp",
                title="Senior Data Engineer | Tech Lead",
                location="Toronto, ON",
                start="March 2020",
                end="Present",
                current=True,
                summary="Owns the event platform.",
                bullets=[
                    "Built a streaming pipeline handling 2M events per minute with Kafka and Flink.",
                    "Cut warehouse cost by 40% through partitioning – without downtime.",
                ],
                skills=["Kafka", "Flink", "dbt"],
            ),
            ProfileExperience(company="Globex", title="Data Analyst", start="2015", end="2020"),
        ],
        education=[
            ProfileEducation(
                school="University of Toronto", degree="Bachelor’s Degree in Computer Science", start="2010", end="2014"
            )
        ],
        certifications=["AWS Certified Data Engineer"],
        languages=["English", "French"],
        activities=[ProfileActivity(organization="Toronto Chess Club", role="Volunteer", start="2018", end="2019")],
        other_sections={"Patents": ["US 1,234,567: Stream joins"]},
    )
    return p.model_copy(update=overrides)


def test_layout_order_and_headings():
    blocks = layout(_profile())
    headings = [b.text for b in blocks if b.kind == "heading"]
    assert headings == [
        "Summary",
        "Skills",
        "Experience",
        "Education",
        "Certifications & Courses",
        "Languages",
        "Activities",
        "Patents",
    ]
    assert blocks[0].kind == "name" and blocks[1].kind == "headline"
    assert blocks[2].text == "Toronto, ON | 416-555-0100 | jane@example.com | https://www.linkedin.com/in/janedoe/"
    meta = next(b.text for b in blocks if b.kind == "meta")
    assert meta == "Acme Corp | Toronto, ON | March 2020 – Present"


def test_layout_skips_empty_sections_and_uses_heading_setting():
    p = _profile(certifications=["Situational Leadership"], languages=[], activities=[], other_sections={})
    headings = [b.text for b in layout(p, ResumeSettings(certifications_heading="Courses")) if b.kind == "heading"]
    assert headings == ["Summary", "Skills", "Experience", "Education", "Courses"]


def test_file_stem():
    assert file_stem(_profile(), ResumeSettings()) == "Jane-Doe-Resume"
    assert file_stem(_profile(name="Alex (Wen Jie) Morgan"), ResumeSettings()) == "Alex-Wen-Jie-Morgan-Resume"
    assert file_stem(_profile(), ResumeSettings(file_stem="JD-2026")) == "JD-2026"


def test_docx_is_ats_friendly_and_complete(tmp_path):
    res = render_resume(_profile(), tmp_path, pdf=False)
    assert res.pdf is None and res.ok, (res.reports, res.missing_skills)
    d = docx.Document(str(res.docx))
    assert d.tables == [] and len(d.inline_shapes) == 0
    for sec in d.sections:
        assert not any(p.text.strip() for p in sec.header.paragraphs + sec.footer.paragraphs)
    styles = {p.text: p.style.name for p in d.paragraphs}
    assert styles["Experience"] == "Heading 1"
    assert styles["Senior Data Engineer | Tech Lead"] == "Heading 2"
    assert styles["Built a streaming pipeline handling 2M events per minute with Kafka and Flink."] == "List Bullet"
    assert d.styles["Normal"].font.name == "Calibri"


def test_pdf_has_extractable_text_with_every_fact(tmp_path):
    res = render_resume(_profile(), tmp_path)
    assert res.pdf is not None and res.pdf.read_bytes().startswith(b"%PDF")
    assert res.ok, (res.reports, res.missing_skills)
    assert res.reports[res.pdf.name].checked == res.reports[res.docx.name].checked > 20


def test_pdf_falls_back_to_core_font(tmp_path, monkeypatch):
    monkeypatch.setattr(render, "_find_font", lambda name: None)
    res = render_resume(_profile(), tmp_path)
    report = res.reports[res.pdf.name]
    # curly quote and dash do not exist in Latin-1 core fonts: those facts are flagged, the rest are readable
    assert {x.split(":")[0] for x in report.not_in_text} <= {
        "education[0].degree",
        "experience[0].bullets[1]",
    }


def test_check_flags_a_fact_missing_from_the_file(tmp_path):
    res = render_resume(_profile(), tmp_path, pdf=False)
    extra = _profile()
    extra.experience[0].bullets.append("Invented bullet that was never rendered.")
    extra.skills.append("Rust")
    report, missing = check_rendered(extra, res.docx)
    assert any("Invented bullet" in x for x in report.not_in_text)
    assert missing == ["Rust"]


@pytest.mark.parametrize("pdf", [True, False])
def test_render_overwrites_previous_output(tmp_path, pdf):
    render_resume(_profile(), tmp_path, pdf=pdf)
    res = render_resume(_profile(headline="Staff Data Engineer"), tmp_path, pdf=pdf)
    assert res.ok
    assert "Staff Data Engineer" in render.extracted_text(res.docx)


def test_pdf_has_no_blank_or_near_empty_pages(tmp_path):
    from pypdf import PdfReader

    long = _profile()
    for i in range(6):  # enough bullets that page breaks fall inside bullet lists at many offsets
        long.experience.append(
            long.experience[0].model_copy(update={"company": f"Company {i}", "bullets": long.experience[0].bullets * 8})
        )
    for offset in range(0, 6):
        res = render_resume(long.model_copy(update={"summary": long.summary * (offset + 1)}), tmp_path / str(offset))
        pages = [pg.extract_text().strip() for pg in PdfReader(str(res.pdf)).pages]
        assert len(pages) >= 3
        assert all(len(text) > 40 for text in pages), [len(text) for text in pages]


def test_pdf_without_a_unicode_font_keeps_quotes_and_dashes_readable(tmp_path, monkeypatch):
    """No Arial/Liberation/DejaVu found: the core font has Latin-1 only, so ’ – • become ' - · rather than '?'."""
    from jobagent.profile.extract import extract_text

    monkeypatch.setattr(render, "_find_font", lambda name: None)
    blocks = [render.Block("name", "Jane Doe"), render.Block("body", "Bachelor’s degree – “data” work • done…")]
    pdf = render.to_pdf(blocks, tmp_path / "r.pdf", ResumeSettings())
    text = extract_text(pdf)
    assert "?" not in text and 'Bachelor\'s degree - "data" work' in text


def test_linux_font_folders_are_searched(tmp_path, monkeypatch):
    """Linux keeps each font family in a subfolder of /usr/share/fonts; Liberation Sans stands in for Arial."""
    sub = tmp_path / "truetype" / "liberation"
    sub.mkdir(parents=True)
    for f in render._FONT_FILES["liberation sans"]:
        (sub / f).write_bytes(b"")
    monkeypatch.setattr(render, "_FONT_DIRS", (tmp_path / "truetype",))
    monkeypatch.setattr(render, "_font_file", lambda d, n: next(d.rglob(n), None))
    found = render._find_font("Calibri")
    assert found is not None and found[0].name == "LiberationSans-Regular.ttf"
