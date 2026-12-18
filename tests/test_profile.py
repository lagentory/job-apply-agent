from __future__ import annotations

import json
from pathlib import Path

import docx
import pytest

from jobagent.profile.extract import extract_text
from jobagent.profile.schema import ParsedEducation, ParsedExperience, ParsedResume
from jobagent.profile.store import approve_profile, load_profile, parse_resume, save_import
from jobagent.profile.verify import verify_resume
from jobagent.programs.resume_parser import resume_metric
from tests.conftest import metered_dummy

TEXT = """Jane Doe
Data Engineer
Email: jane@example.com
Experience
Senior Data Engineer
Acme Corp | March 2020 – Present | Toronto, ON
- Built a streaming pipeline handling 2M events per minute with Kafka and Flink.
- Cut warehouse cost by 40% through partitioning.
Technical Skills: Python · Kafka · Flink
Education
University of Toronto
Bachelor’s Degree in Computer Science
2010 – 2014"""


def _parsed(**overrides) -> ParsedResume:
    base = ParsedResume(
        name="Jane Doe",
        headline="Data Engineer",
        contact={"email": "jane@example.com"},
        experience=[
            ParsedExperience(
                company="Acme Corp",
                title="Senior Data Engineer",
                location="Toronto, ON",
                start="March 2020",
                end="Present",
                current=True,
                bullets=[
                    "Built a streaming pipeline handling 2M events per minute with Kafka and Flink.",
                    "Cut warehouse cost by 40% through partitioning.",
                ],
                skills=["Python", "Kafka", "Flink"],
            )
        ],
        education=[
            ParsedEducation(
                school="University of Toronto",
                degree="Bachelor's Degree in Computer Science",
                start="2010",
                end="2014",
            )
        ],
    )
    return base.model_copy(update=overrides)


def _lm(parsed: ParsedResume):
    return metered_dummy([{"resume": parsed.model_dump_json()}] * 4)


def test_extract_docx_keeps_header_bullets_and_tables(tmp_path: Path) -> None:
    d = docx.Document()
    d.sections[0].header.paragraphs[0].text = "Jane Doe"
    d.add_paragraph("Experience")
    d.add_paragraph("Built things", style="List Bullet")
    table = d.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Acme Corp"
    table.cell(0, 1).text = "2020 – Present"
    path = tmp_path / "r.docx"
    d.save(path)
    assert extract_text(path).splitlines() == ["Jane Doe", "Experience", "- Built things", "Acme Corp | 2020 – Present"]


def test_extract_rejects_unknown_types(tmp_path: Path) -> None:
    (tmp_path / "r.rtf").write_text("x")
    with pytest.raises(ValueError, match="Unsupported"):
        extract_text(tmp_path / "r.rtf")


def test_verify_passes_a_faithful_parse() -> None:
    report = verify_resume(_parsed(), TEXT)
    assert report.ok, (report.not_in_text, report.missed_lines)


def test_verify_flags_invented_and_dropped_facts() -> None:
    p = _parsed()
    role = p.experience[0].model_copy(update={"company": "Acme Corporation", "bullets": p.experience[0].bullets[:1]})
    report = verify_resume(p.model_copy(update={"experience": [role]}), TEXT)
    assert report.not_in_text == ["experience[0].company: Acme Corporation"]
    assert report.missed_lines == ["- Cut warehouse cost by 40% through partitioning."]


def test_import_writes_profile_with_source_pointers(make_user, tmp_path: Path) -> None:
    ctx, conn = make_user("alice")
    resume = tmp_path / "resume.txt"
    resume.write_text(TEXT, encoding="utf-8")

    imp = parse_resume(ctx, conn, resume, lm=_lm(_parsed()))
    assert imp.report.ok and imp.previous is None and imp.changed
    assert not ctx.paths.profile.exists()  # parse has no side effects
    save_import(ctx, imp)

    profile = load_profile(ctx)
    assert profile.experience[0].sources == ["resume:experience[0]"]
    assert profile.education[0].sources == ["resume:education[0]"]
    assert profile.source_info["resume"].file == "resume.txt" and profile.reviewed_at is None
    assert (ctx.paths.resumes / "resume.txt").is_file()
    assert (ctx.paths.resumes / "resume.txt.txt").read_text(encoding="utf-8") == TEXT
    src = json.loads((ctx.paths.profile_sources / "resume.json").read_text(encoding="utf-8"))
    assert src["resume"]["experience"][0]["company"] == "Acme Corp"
    assert approve_profile(ctx).reviewed_at is not None


def test_reimport_shows_diff_only_for_real_changes(make_user, tmp_path: Path) -> None:
    ctx, conn = make_user("alice")
    resume = tmp_path / "resume.txt"
    resume.write_text(TEXT, encoding="utf-8")
    save_import(ctx, parse_resume(ctx, conn, resume, lm=_lm(_parsed())))

    same = parse_resume(ctx, conn, resume, lm=_lm(_parsed()))
    assert not same.changed  # timestamps and review stamp don't count

    newer = parse_resume(ctx, conn, resume, lm=_lm(_parsed(headline="Staff Data Engineer")))
    assert newer.changed
    assert any(line.startswith('+  "headline": "Staff Data Engineer"') for line in newer.diff())


def test_profiles_are_per_user(make_user, tmp_path: Path) -> None:
    a, conn = make_user("alice")
    b, _ = make_user("bob")
    resume = tmp_path / "resume.txt"
    resume.write_text(TEXT, encoding="utf-8")
    save_import(a, parse_resume(a, conn, resume, lm=_lm(_parsed())))
    assert load_profile(a) is not None and load_profile(b) is None


def test_resume_metric() -> None:
    import dspy

    gold = dspy.Example(resume=_parsed())
    assert resume_metric(gold, dspy.Prediction(resume=_parsed())) == 1.0
    assert resume_metric(gold, dspy.Prediction(resume=_parsed(experience=[]))) == 0.0
    assert resume_metric(gold, dspy.Prediction(resume=None)) == 0.0
