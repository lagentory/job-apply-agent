"""profile_extras.yaml: your corrections and additions, applied after every resume import."""

from __future__ import annotations

from pathlib import Path

import pytest

from jobagent.profile.extras import Extras, ExtrasError, apply_extras, extras_path, load_extras
from jobagent.profile.schema import Profile, SourceInfo, from_resume
from jobagent.profile.store import approve_profile, parse_resume, rebuild_profile, save_import, save_profile
from tests.test_profile import TEXT, _lm, _parsed


def _base() -> Profile:
    return from_resume(_parsed(), SourceInfo(kind="resume", imported_at="2026-12-07T00:00:00+00:00"))


def _extras(yaml_text: str, ctx) -> Extras:
    extras_path(ctx).write_text(yaml_text, encoding="utf-8")
    return load_extras(ctx)[0]


def test_no_file_or_empty_file_changes_nothing(make_user):
    ctx, _ = make_user("alice")
    assert load_extras(ctx) == (Extras(), None)
    assert apply_extras(_base(), _extras("# only comments\n", ctx)) == _base()


def test_set_update_add_with_source_pointers(make_user):
    ctx, _ = make_user("alice")
    extras = _extras(
        """
set:
  languages: [Chinese, English]
update:
  - section: experience
    match: {company: acme corp}          # case-insensitive
    set: {end: June 2024, current: false}
  - section: education
    match: {school: University of Toronto}
    set: {start: null, end: null}
add:
  certifications: [AWS Certified Data Engineer]
  skills: [dbt]
  experience:
    - {company: Globex, title: Consultant, start: "2012", end: "2013", bullets: [Built reports.]}
""",
        ctx,
    )
    out = apply_extras(_base(), extras, sha256="abc")
    assert out.languages == ["Chinese", "English"]
    acme = out.experience[0]
    assert (acme.end, acme.current) == ("June 2024", False)
    assert acme.sources == ["resume:experience[0]", "extras:update[0]"]
    assert (out.education[0].start, out.education[0].end) == (None, None)
    assert out.certifications == ["AWS Certified Data Engineer"]
    assert out.skills[-1] == "dbt"
    assert out.experience[1].company == "Globex" and out.experience[1].sources == ["extras:add.experience[0]"]
    assert out.source_info["extras"].sha256 == "abc"
    assert _base().experience[0].end == "Present", "input profile is not modified"


def test_every_problem_is_reported_at_once(make_user):
    ctx, _ = make_user("alice")
    extras = _extras(
        """
set:
  reviewed_at: now
update:
  - section: jobs
    match: {company: Acme Corp}
    set: {end: x}
  - section: experience
    match: {company: Nobody Inc}
    set: {end: x}
  - section: experience
    match: {company: Acme Corp}
    set: {salary: 100}
add:
  contact: [x]
""",
        ctx,
    )
    with pytest.raises(ExtrasError) as err:
        apply_extras(_base(), extras)
    msg = str(err.value)
    for part in (
        "set.reviewed_at",
        "update[0]: section",
        "update[1]: {'company': 'Nobody Inc'} matches 0",
        "update[2]: unknown field(s) ['salary']",
        "add.contact",
    ):
        assert part in msg, part


def test_ambiguous_match_is_rejected(make_user):
    ctx, _ = make_user("alice")
    base = _base()
    base.experience.append(base.experience[0].model_copy(update={"title": "Data Engineer"}))
    extras = _extras("update:\n  - section: experience\n    match: {company: Acme Corp}\n    set: {end: x}\n", ctx)
    with pytest.raises(ExtrasError, match="matches 2 experience entries"):
        apply_extras(base, extras)


def test_invalid_yaml_or_shape(make_user):
    ctx, _ = make_user("alice")
    extras_path(ctx).write_text("set: [not, a, mapping]\n", encoding="utf-8")
    with pytest.raises(ExtrasError, match="not valid"):
        load_extras(ctx)


def test_import_applies_extras_so_edits_survive_reimport(make_user, tmp_path: Path):
    ctx, conn = make_user("alice")
    resume = tmp_path / "r.txt"
    resume.write_text(TEXT, encoding="utf-8")
    _extras("set:\n  languages: [English]\n", ctx)
    save_import(ctx, parse_resume(ctx, conn, resume, lm=_lm(_parsed())))
    again = parse_resume(ctx, conn, resume, lm=_lm(_parsed()))
    assert again.profile.languages == ["English"]
    assert not again.changed, "re-importing the same resume must not undo extras"


def test_rebuild_applies_new_extras_and_keeps_approval(make_user, tmp_path: Path):
    ctx, conn = make_user("alice")
    resume = tmp_path / "r.txt"
    resume.write_text(TEXT, encoding="utf-8")
    save_import(ctx, parse_resume(ctx, conn, resume, lm=_lm(_parsed())))
    approved = approve_profile(ctx).reviewed_at
    _extras("add:\n  certifications: [CKA]\n", ctx)
    new, current = rebuild_profile(ctx)
    assert current.certifications == [] and new.certifications == ["CKA"]
    assert new.reviewed_at == approved
    save_profile(ctx, new)
    assert rebuild_profile(ctx)[0].content() == new.content()


def test_rebuild_needs_an_imported_resume(make_user):
    ctx, _ = make_user("alice")
    with pytest.raises(ValueError, match="No imported resume"):
        rebuild_profile(ctx)
