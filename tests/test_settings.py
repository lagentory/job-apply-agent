"""The Settings page (core/user_settings.py) and the resume-vs-LinkedIn comparison (profile/compare.py),
docs/workflow/15-settings-and-linkedin.md."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from jobagent.config import SETTINGS_TEMPLATE
from jobagent.core.user_context import load_user_context
from jobagent.core.user_settings import (
    LiveContext,
    SettingsError,
    save_settings,
    set_env,
    view,
)
from jobagent.profile.compare import compare, copy_to_profile, differences, edit_form, keep_different
from jobagent.profile.schema import ParsedEducation, ParsedExperience, ParsedResume, SourceInfo, from_resume
from jobagent.profile.store import load_profile, save_profile


def test_settings_page_overrides_settings_toml_and_can_reset(make_user, root: Path) -> None:
    ctx, _ = make_user("alice")
    base_cap = ctx.app.run.daily_application_cap
    toml_before = SETTINGS_TEMPLATE.read_text(encoding="utf-8")
    changed = save_settings(ctx, root, {"run.daily_application_cap": "42", "daily.weekdays_only": False})
    assert "run.daily_application_cap" in changed
    fresh = load_user_context("alice", root)
    assert fresh.app.run.daily_application_cap == 42 and fresh.app.daily.weekdays_only is False
    assert SETTINGS_TEMPLATE.read_text(encoding="utf-8") == toml_before  # untouched
    assert load_user_context("bob", root).app.run.daily_application_cap == base_cap  # alice only
    page = {f["key"]: f for s in view(fresh)["sections"] for f in s["fields"]}
    assert page["run.daily_application_cap"]["value"] == 42 and page["run.daily_application_cap"]["changed"]

    save_settings(fresh, root, {}, reset=["run.daily_application_cap"])
    assert load_user_context("alice", root).app.run.daily_application_cap == base_cap


def test_settings_pages_place_every_option_and_show_its_default(make_user, root: Path) -> None:
    from jobagent.core.user_settings import PAGES, SECTIONS

    placed = [k for pg in PAGES for sec in pg["sections"] for k in sec["fields"]]
    assert [pg["id"] for pg in PAGES] == ["general", "ai", "agent", "browser", "advanced"]
    keys = {f["key"] for s in SECTIONS for f in s["fields"]}
    assert len(placed) == len(set(placed))  # no option on two pages
    assert keys - set(placed) == {"resume.font", "resume.font_size", "resume.margin_in"}  # on Profile > Resume
    ctx, _ = make_user("alice")
    base_cap = ctx.app.run.daily_application_cap
    save_settings(ctx, root, {"run.daily_application_cap": str(base_cap + 3)})
    page = {f["key"]: f for s in view(load_user_context("alice", root))["sections"] for f in s["fields"]}
    cap = page["run.daily_application_cap"]
    assert cap["value"] == base_cap + 3 and cap["default"] == base_cap and cap["changed"]
    assert not page["daily.weekdays_only"]["changed"]


def test_settings_page_rejects_bad_values_and_writes_nothing(make_user, root: Path) -> None:
    ctx, _ = make_user("alice")
    with pytest.raises(SettingsError, match="whole number"):
        save_settings(ctx, root, {"run.daily_application_cap": "lots"})
    with pytest.raises(SettingsError, match="Daily run starts at"):
        save_settings(ctx, root, {"daily.at": "25:99"})
    with pytest.raises(SettingsError, match="shortest pause"):
        save_settings(ctx, root, {"run.min_action_delay_s": "9", "run.max_action_delay_s": "3"})
    with pytest.raises(SettingsError, match="unknown setting"):
        save_settings(ctx, root, {"browser.cdp_url": "http://evil"})
    assert not (ctx.paths.root / "settings.toml").exists()


def test_keys_from_the_page_win_and_are_never_shown(make_user, root: Path, monkeypatch) -> None:
    ctx, _ = make_user("alice")
    monkeypatch.setenv("OPENAI_API_KEY", "from-environment")
    assert set_env(ctx, {"OPENAI_API_KEY": "sk-page-1234567890abcd", "JOBAGENT_LLM_FAST": "openai/gpt-5.4-mini"})
    fresh = load_user_context("alice", root)
    assert fresh.secrets.get("OPENAI_API_KEY") == "sk-page-1234567890abcd"  # beats the environment
    assert fresh.llm.model_for("fast") == "openai/gpt-5.4-mini"
    shown = json.dumps(view(fresh))
    assert "sk-page-1234567890abcd" not in shown and "abcd" in shown  # masked: only the last 4
    key = next(k for k in view(fresh)["keys"] if k["key"] == "OPENAI_API_KEY")
    assert key["source"] == "settings page"
    set_env(fresh, {"OPENAI_API_KEY": None})
    assert load_user_context("alice", root).secrets.get("OPENAI_API_KEY") == "from-environment"
    with pytest.raises(SettingsError):
        set_env(fresh, {"PATH": "/tmp"})
    with pytest.raises(SettingsError, match="provider/model"):
        set_env(fresh, {"JOBAGENT_LLM_JUDGE": "claude"})
    with pytest.raises(SettingsError, match="one line"):
        set_env(fresh, {"OPENAI_API_KEY": "a\nJOBAGENT_LLM_JUDGE=x/y"})


def test_live_context_follows_the_page(make_user, root: Path) -> None:
    make_user("alice")
    live = LiveContext("alice", root)
    save_settings(live.current, root, {"daily.prepare_limit": "17"})
    assert live.app.daily.prepare_limit != 17
    live.reload()
    assert live.app.daily.prepare_limit == 17


# ------------------------------------------------------------------ resume vs LinkedIn


def _resume() -> ParsedResume:
    return ParsedResume(
        name="Sam Example",
        headline="Software Architect",
        skills=["Python", "Kafka"],
        experience=[
            ParsedExperience(
                company="Northwind",
                title="Architect",
                start="2020",
                end="Present",
                current=True,
                bullets=["Designed services."],
            ),
            ParsedExperience(company="Contoso", title="Engineer", start="2016", end="2019"),
        ],
        education=[ParsedEducation(school="Example University", degree="MSc Computer Science", end="2015")],
        certifications=["AWS Solutions Architect"],
    )


def _linkedin() -> ParsedResume:
    return ParsedResume(
        name="Sam Example",
        headline="Software Architect",
        skills=["python", "Kafka", "Go"],  # case doesn't matter
        experience=[
            ParsedExperience(company="Northwind", title="Architect", start="2020", end="Present", current=True),
            ParsedExperience(company="Contoso", title="Engineer", start="2016", end="2018"),  # dates differ
            ParsedExperience(company="Initech", title="Intern", start="2014", end="2015"),  # only on LinkedIn
        ],
        education=[ParsedEducation(school="Example University", degree="MSc Computer Science", end="2015")],
    )


@pytest.fixture
def synced(make_user):
    ctx, _ = make_user("alice")
    save_profile(ctx, from_resume(_resume(), SourceInfo(kind="resume", imported_at="2026-12-01")))
    src = ctx.paths.profile_sources
    src.mkdir(parents=True, exist_ok=True)
    (src / "resume.json").write_text(
        json.dumps({"info": {"kind": "resume", "imported_at": "2026-12-01"}, "resume": _resume().model_dump()}),
        encoding="utf-8",
    )
    info = {"kind": "linkedin", "file": "https://www.linkedin.com/in/sam/", "imported_at": "2026-12-10"}
    (src / "linkedin.json").write_text(
        json.dumps({"info": info, "linkedin": _linkedin().model_dump()}), encoding="utf-8"
    )
    return ctx


def test_differences_item_by_item(synced) -> None:
    items = differences(load_profile(synced), _linkedin())
    got = {(i["kind"], i["status"], i["label"]) for i in items}
    assert got == {
        ("experience", "differs", "Engineer at Contoso"),
        ("experience", "only_linkedin", "Intern at Initech"),
        ("skills", "only_linkedin", "Go"),
        ("certifications", "only_resume", "AWS Solutions Architect"),
    }


def test_copy_goes_through_extras_and_survives_a_rebuild(synced) -> None:
    items = {i["label"]: i for i in compare(synced)["items"]}
    copy_to_profile(synced, items["Go"]["id"])
    copy_to_profile(synced, items["Intern at Initech"]["id"])
    copy_to_profile(synced, items["Engineer at Contoso"]["id"])
    p = load_profile(synced)
    assert "Go" in p.skills
    assert any(e.company == "Initech" for e in p.experience)
    assert next(e for e in p.experience if e.company == "Contoso").end == "2018"
    extras = yaml.safe_load((synced.paths.root / "profile_extras.yaml").read_text(encoding="utf-8"))
    assert extras["add"]["skills"] == ["Go"] and extras["update"][0]["set"] == {"end": "2018"}
    left = {i["label"] for i in compare(synced)["items"]}
    assert left == {"AWS Solutions Architect"}  # only the resume-only item remains
    with pytest.raises(ValueError, match="nothing on LinkedIn"):
        copy_to_profile(synced, compare(synced)["items"][0]["id"])


def test_keep_different_hides_an_item(synced) -> None:
    item = compare(synced)["items"][0]
    keep_different(synced, item["id"])
    view_ = compare(synced)
    assert item["id"] not in {i["id"] for i in view_["items"]} and view_["kept"] == 1
    keep_different(synced, item["id"], keep=False)
    assert compare(synced)["kept"] == 0


def test_edit_form_points_at_linkedin_only(synced) -> None:
    items = {i["label"]: i for i in compare(synced)["items"]}
    form = edit_form(items["AWS Solutions Architect"], "https://www.linkedin.com/in/sam/")
    assert form["url"] == "https://www.linkedin.com/in/sam/edit/forms/certification/new/"
    assert form["fields"] == [["Name", "AWS Solutions Architect"]]


def test_only_linkedin_pages_open_in_chrome() -> None:
    from jobagent.browser.chrome import ChromeError, check_linkedin_url

    assert check_linkedin_url("https://www.linkedin.com/feed/").startswith("https://www.linkedin.com/")
    for bad in (
        "http://www.linkedin.com/feed/",
        "https://evil.com/",
        "https://linkedin.com.evil.com/",
        "javascript:alert(1)",
        "file:///etc/passwd",
    ):
        with pytest.raises(ChromeError):
            check_linkedin_url(bad)


def test_settings_api_needs_csrf_and_never_returns_keys(make_user, root: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from jobagent.web.app import create_app

    from .test_web import _no_spawn

    make_user("alice")
    client = TestClient(create_app("alice", root, spawn=_no_spawn))
    csrf = {"X-CSRF-Token": client.get("/api/session").json()["csrf"]}
    body = {"values": {"OPENAI_API_KEY": "sk-secret-abcdefgh12345678"}}
    assert client.post("/api/settings/env", json=body).status_code == 403  # no CSRF header
    assert client.post("/api/settings/env", json=body, headers=csrf).json()["ok"]
    page = client.get("/api/settings").text
    assert "sk-secret-abcdefgh12345678" not in page and "5678" in page
    r = client.post("/api/settings", json={"changes": {"run.daily_application_cap": "7"}}, headers=csrf).json()
    assert r["ok"] and client.get("/api/session").json()["cap"] == 7  # the running app follows at once
    r = client.post("/api/browser/open", json={"url": "https://example.com/"}, headers=csrf).json()
    assert not r["ok"] and r["message"].startswith("Only https://www.linkedin.com pages")


def test_new_installs_start_careful(root: Path) -> None:
    """Without data/config/settings.toml the template applies: a few applications a day, and you approve each."""
    from jobagent.config import load_app_settings

    app = load_app_settings(root)
    assert app.run.daily_application_cap == 5 and app.apply.auto_approve_above == 0
    assert app.run.mode != "auto" and app.daily.max_cost_usd <= 1.0


def test_resume_page_edits_are_corrections_that_survive_a_reimport(synced) -> None:
    from jobagent.profile.edits import EditError, edit
    from jobagent.profile.store import rebuild_profile

    ctx = synced
    # change a resume entry: saved as an update, the rest of the entry kept
    northwind = load_profile(ctx).experience[0].model_dump()
    edit(ctx, "experience", {**northwind, "bullets": ["Designed services.", "Led a team of 6."]}, 0)
    # add an entry, then edit and remove what was added (changes the add, leaves no trace)
    edit(ctx, "experience", {"company": "Globex", "title": "Consultant", "start": "2014", "end": "2015"})
    added = len(load_profile(ctx).experience) - 1
    assert load_profile(ctx).experience[added].company == "Globex"
    edit(ctx, "experience", {"company": "Globex", "title": "Senior Consultant", "start": "2014"}, added)
    assert load_profile(ctx).experience[added].title == "Senior Consultant"
    # remove an entry that came from the resume
    edit(ctx, "experience", None, 1, remove=True)
    # skills as a whole list; headline
    edit(ctx, "skills", ["Python", "Kafka", "Go"])
    edit(ctx, "headline", "Principal Architect")
    with pytest.raises(EditError, match="Company"):
        edit(ctx, "experience", {"company": "", "title": "X"})

    rebuilt, _ = rebuild_profile(ctx)  # what a re-import of the same resume gives
    p = load_profile(ctx)
    for prof in (p, rebuilt):
        assert [e.company for e in prof.experience] == ["Northwind", "Globex"]
        assert prof.experience[0].bullets == ["Designed services.", "Led a team of 6."]
        assert prof.experience[1].title == "Senior Consultant"
        assert prof.skills == ["Python", "Kafka", "Go"] and prof.headline == "Principal Architect"
    assert list(ctx.paths.root.glob("profile_extras.yaml.bak-*"))  # backups kept
    edit(ctx, "experience", None, 1, remove=True)  # removing your own addition leaves no add entry
    assert "add" not in (yaml.safe_load((ctx.paths.root / "profile_extras.yaml").read_text(encoding="utf-8")) or {})
