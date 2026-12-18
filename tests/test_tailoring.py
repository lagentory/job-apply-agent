"""Phase 5: resume / cover-letter tailoring. Ids, the code fact check, selection cleanup, the full pipeline on a
DummyLM (select -> rewrite -> check -> render), ratings as examples, and apply using (or skipping) the result."""

from __future__ import annotations

import json

from jobagent.apply.decide import decide_field
from jobagent.browser.forms import ExtractedField
from jobagent.config import ResumeSettings, TailoringSettings
from jobagent.llm.offline import OfflineLM
from jobagent.memory.repos import ExamplesRepo
from jobagent.profile.schema import ParsedExperience, ParsedResume, SourceInfo, from_resume
from jobagent.programs.tailor import ClaimCheck, CoverLetter, CoverParagraph, Rewrite, Rewrites, Selection
from jobagent.qa.pipeline import QAContext
from jobagent.qa.types import JobContext
from jobagent.tailoring.build import (
    clean_selection,
    load_change_log,
    rate,
    tailor_resume,
    tailored_cover_letter_for,
    tailored_resume_for,
    text_diff,
)
from jobagent.tailoring.factcheck import check_rewrite, profile_vocabulary
from jobagent.tailoring.ids import item_texts, profile_with_ids, role_of
from tests.conftest import metered_dummy

SETTINGS = TailoringSettings()


def _profile():
    parsed = ParsedResume(
        name="Jane Doe",
        headline="Software Architect",
        contact={"email": "jane@example.com", "location": "Vancouver, BC"},
        summary=["Architect with 12 years building distributed systems in Python."],
        skills=["Python", "Kafka", "AWS", "Leadership"],
        experience=[
            ParsedExperience(
                company="Acme",
                title="Software Architect",
                start="January 2020",
                end="Present",
                current=True,
                bullets=[
                    "Designed event-driven services in Python and Kafka serving 3M users.",
                    "Led a team of 6 engineers.",
                    "Cut AWS costs by 30% by moving batch jobs to spot instances.",
                ],
            ),
            ParsedExperience(
                company="Globex",
                title="Senior Developer",
                start="June 2015",
                end="December 2019",
                bullets=["Built the billing platform in Java.", "Mentored junior developers."],
            ),
        ],
    )
    return from_resume(parsed, SourceInfo(kind="resume", imported_at="2026-12-07"))


JOB = {
    "job_id": "42",
    "title": "Principal Architect",
    "company": "Initech",
    "description": "Own the architecture of our Kafka streaming platform on AWS.",
    "match_json": json.dumps({"result": {"gaps": [{"requirement": "Go experience", "must_have": False, "note": ""}]}}),
}


# ------------------------------------------------------------------ ids and the code fact check


def test_ids_are_stable_and_complete():
    p = _profile()
    texts = item_texts(p)
    assert texts["s0"].startswith("Architect with 12")
    assert texts["exp0.b2"].startswith("Cut AWS") and texts["exp1.b0"] == "Built the billing platform in Java."
    assert texts["skill1"] == "Kafka" and role_of("exp1.b0") == "exp1" and role_of("skill1") is None
    doc = json.loads(profile_with_ids(p))
    assert doc["experience"][0]["bullets"][1] == {"id": "exp0.b1", "text": "Led a team of 6 engineers."}
    assert item_texts(p) == texts  # same profile, same ids


def test_fact_check_catches_invented_facts():
    p = _profile()
    vocab = profile_vocabulary(p)
    src = ["Led a team of 6 engineers."]
    assert check_rewrite("Led and grew a team of 6 engineers.", src, vocab).ok
    assert not check_rewrite("Led a team of 12 engineers.", src, vocab).ok  # invented number
    assert not check_rewrite("Led a team of 6 engineers at Google.", src, vocab).ok  # invented name
    assert not check_rewrite("Led a team of 6 Rust engineers.", src, vocab).ok  # technology not in the profile
    assert not check_rewrite("Led a team of 6 engineers " + "across many things " * 10, src, vocab).ok  # too long
    # a technology from elsewhere in the profile is allowed (it is a fact about you)
    assert check_rewrite("Led a team of 6 engineers on Kafka.", src, vocab).ok


def test_clean_selection_keeps_real_ids_and_every_role():
    p = _profile()
    raw = Selection(
        summary=["s0", "s9"],
        bullets={"exp0": ["exp0.b2", "exp0.b2", "exp1.b0", "exp0.b0", "bogus"], "exp9": ["exp9.b0"]},
        skills=["skill1", "skill1", "exp0", "skill2"],
    )
    sel = clean_selection(raw, p, max_bullets=5)
    assert sel.summary == ["s0"]
    assert sel.bullets["exp0"] == ["exp0.b2", "exp0.b0"]  # dedup, no other role's bullet, order kept
    assert sel.bullets["exp1"] == ["exp1.b0", "exp1.b1"]  # a role the model left out keeps its first bullets
    assert "exp9" not in sel.bullets and sel.skills == ["skill1", "skill2"]
    assert clean_selection(raw, p, max_bullets=1).bullets["exp0"] == ["exp0.b2"]


# ------------------------------------------------------------------ the pipeline on a DummyLM


def _answers(cover: bool = False) -> list[dict]:
    sel = Selection(
        summary=["s0"],
        bullets={"exp0": ["exp0.b2", "exp0.b0"], "exp1": ["exp1.b0"]},
        skills=["skill1", "skill2", "skill0"],
    )
    rewrites = Rewrites(
        summary=[Rewrite(source_ids=["s0"], text="Architect with 12 years building distributed Python systems.")],
        items=[
            Rewrite(source_ids=["exp0.b2"], text="Cut AWS costs by 30% by moving batch jobs to spot instances."),
            Rewrite(source_ids=["exp0.b0"], text="Designed Kafka event-driven services for 5M users."),  # 5M: invented
            Rewrite(source_ids=["exp1.b0", "exp0.b2"], text="Built billing in Java and cut AWS costs."),  # two roles
            Rewrite(source_ids=["exp1.b0"], text="Built a Java billing platform."),
        ],
    )
    out = [
        {"selection": sel.model_dump_json()},
        {"rewrites": rewrites.model_dump_json()},
        # the claim checker runs only on reworded text that passed the code check: summary, exp1.b0
        {"check": ClaimCheck(supported=True).model_dump_json()},
        {"check": ClaimCheck(supported=True).model_dump_json()},
    ]
    if cover:
        letter = CoverLetter(
            paragraphs=[
                CoverParagraph(source_ids=["s0"], text="I am applying for the Principal Architect role at Initech."),
                CoverParagraph(source_ids=["exp0.b0"], text="At Acme I designed event-driven services in Kafka."),
                CoverParagraph(source_ids=["exp0.b2"], text="I cut AWS costs by 30% with spot instances."),
                CoverParagraph(source_ids=["exp0.b1"], text="I led a team of 40 engineers."),  # invented: dropped
            ]
        )
        out.append({"letter": letter.model_dump_json()})
    return out


def _tailor(ctx, conn, cover=False):
    lm = metered_dummy(_answers(cover))
    return tailor_resume(
        ctx,
        conn,
        lm=lm,
        profile=_profile(),
        job=JOB,
        settings=SETTINGS,
        resume_settings=ResumeSettings(),
        cover_letter=cover,
    )


def test_tailor_pipeline_reverts_invented_facts_and_renders(make_user):
    ctx, conn = make_user("alice")
    res = _tailor(ctx, conn, cover=True)
    by_src = {tuple(c.source_ids): c for c in res.changes}
    assert by_src[("exp0.b0",)].status == "reverted" and "5m" in by_src[("exp0.b0",)].reason
    assert by_src[("exp0.b0",)].final.startswith("Designed event-driven services in Python and Kafka serving 3M")
    assert by_src[("exp1.b0", "exp0.b2")].status == "dropped"
    assert by_src[("exp1.b0",)].status == "kept" and by_src[("exp1.b0",)].final == "Built a Java billing platform."
    assert res.invented == 2 and res.gaps == ["Go experience"]
    assert res.render_ok and res.resume_pdf.name == "Jane-Doe-Resume-Initech.pdf" and res.resume_docx.is_file()

    # cover letter: the invented paragraph is dropped, three remain
    assert res.cover_letter is not None and res.cover_letter.is_file()
    assert any("paragraph 4 dropped" in n for n in res.notes)

    # change log on disk; apply finds the files
    log = load_change_log(ctx, "42")
    assert log["counts"] == res.counts() and log["invented_before_revert"] == 2
    assert tailored_resume_for(ctx, "42") == res.resume_pdf
    assert tailored_cover_letter_for(ctx, "42") == res.cover_letter
    assert tailored_resume_for(ctx, "other") is None

    # the text diff shows the reorder and rewording, and the Globex bullet that was left out
    diff = "\n".join(text_diff(_profile(), _load_tp(ctx), ResumeSettings()))
    assert "+- Built a Java billing platform." in diff and "-- Mentored junior developers." in diff


def _load_tp(ctx):
    from jobagent.profile.schema import Profile
    from jobagent.tailoring.build import tailored_dir

    return Profile.model_validate_json((tailored_dir(ctx, "42") / "tailored_profile.json").read_text("utf-8"))


def test_ratings_teach_the_rewriter_and_worse_blocks_apply(make_user):
    ctx, conn = make_user("alice")
    _tailor(ctx, conn)
    ex_id = rate(ctx, conn, "42", "better", "good focus")
    rows = ExamplesRepo(ctx, conn).list("tailor_rewrite")
    assert [r.id for r in rows] == [ex_id] and rows[0].source == "user_label"
    assert {"Built a Java billing platform."} <= {i["text"] for i in rows[0].gold["items"]}
    assert set(rows[0].inputs) == {"items", "job"}
    assert tailored_resume_for(ctx, "42") is not None
    assert rate(ctx, conn, "42", "worse") is None
    assert tailored_resume_for(ctx, "42") is None  # apply falls back to the base resume
    # re-tailoring keeps your rating
    _tailor(ctx, conn)
    assert load_change_log(ctx, "42")["rating"]["value"] == "worse"


# ------------------------------------------------------------------ apply uses it


def test_apply_uploads_tailored_cover_letter_only_when_asked(make_user, tmp_path):
    ctx, conn = make_user("alice")
    qa = QAContext(ctx=ctx, conn=conn, preferences=None, profile=None, fast_lm=OfflineLM(), judge_lm=OfflineLM())
    job = JobContext(company="Initech", title="Principal Architect")
    resume, letter = tmp_path / "r.pdf", tmp_path / "c.pdf"

    def f(label, required=False):
        return ExtractedField(field_id="x", label=label, type="file", required=required)

    d = decide_field(f("Upload cover letter"), qa, job, resume=resume, cover_letter=letter)
    assert (d.action, d.value, d.source) == ("upload", str(letter), "cover_letter")
    assert decide_field(f("Upload cover letter"), qa, job, resume=resume).action == "skip"  # none made: left empty
    assert decide_field(f("Upload resume"), qa, job, resume=resume, cover_letter=letter).value == str(resume)
    assert decide_field(f("Portfolio", required=True), qa, job, resume=resume, cover_letter=letter).action == "ask"
