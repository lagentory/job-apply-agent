"""Job targets (several kinds of job, one Review), the Profile tab, and the per-day stats on Reports."""

from __future__ import annotations

import json

import pytest
import yaml

from jobagent.config import Preferences

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from jobagent.web.app import create_app  # noqa: E402
from tests.test_web import _no_spawn, _post  # noqa: E402


def _prefs(**extra):
    base = {"search": {"titles": ["Senior Software Engineer"], "locations": ["Canada"], "posted_within_days": 7}}
    return Preferences.model_validate({**base, **extra})


def test_no_targets_means_search_is_the_only_one():
    p = _prefs()
    [(name, c)] = p.search_targets()
    assert name == "Main" and c.titles == ["Senior Software Engineer"]
    assert p.titles_for(None) == ["Senior Software Engineer"]


def test_targets_use_shared_settings_where_they_have_none():
    p = _prefs(
        targets=[
            {"name": "AI", "titles": ["AI Engineer"], "posted_within_days": 3, "resume": "ai.pdf"},
            {
                "name": "Data",
                "titles": ["Data Architect"],
                "locations": ["Vancouver, BC"],
                "workplace_types": ["onsite"],
            },
            {"name": "Off", "titles": ["Manager"], "enabled": False},
        ]
    )
    got = dict(p.search_targets())
    assert set(got) == {"AI", "Data"}  # the one turned off isn't searched
    assert [x.name for x in got["AI"].locations] == ["Canada"] and got["AI"].posted_within_days == 3
    assert [x.name for x in got["Data"].locations] == ["Vancouver, BC"] and got["Data"].workplace_types == ["onsite"]
    assert got["Data"].posted_within_days == 7
    assert p.titles_for("Data") == ["Data Architect"]  # the Matcher reads the job's own target's titles
    assert p.titles_for(None) == ["AI Engineer", "Data Architect", "Manager"]
    with pytest.raises(ValueError, match="same name"):
        _prefs(targets=[{"name": "A", "titles": ["x"]}, {"name": "a", "titles": ["y"]}])


def test_matcher_reads_the_titles_of_the_target_that_found_the_job():
    from jobagent.matching.match import match_inputs
    from tests.test_matching import _job, _profile

    p = _prefs(targets=[{"name": "AI", "titles": ["AI Engineer"]}, {"name": "Data", "titles": ["Data Architect"]}])
    job = _job()
    job["search_json"] = json.dumps({"title": "Data Architect", "target": "Data"})
    assert "Wanted titles: Data Architect\n" in match_inputs(_profile(), p, job)["preferences"]
    job["search_json"] = "{}"
    assert "Wanted titles: AI Engineer, Data Architect" in match_inputs(_profile(), p, job)["preferences"]


def test_search_shares_the_limit_and_tags_each_job_with_its_target(make_user, monkeypatch):
    from jobagent import cli
    from jobagent.search import run as run_mod

    ctx, conn = make_user("alice")
    p = _prefs(targets=[{"name": "AI", "titles": ["AI Engineer"]}, {"name": "Data", "titles": ["Data Architect"]}])
    calls = []

    def fake(session, repo, criteria, *, limit, max_pages, on_event, target, stats):
        calls.append((target, criteria.titles, limit))
        stats.saved += 3
        return stats

    monkeypatch.setattr(run_mod, "run_search", fake)
    stats = cli._search_all(None, None, cli._search_targets(p), limit=10, max_pages=1, on_event=lambda m: None)
    assert calls == [("AI", ["AI Engineer"], 5), ("Data", ["Data Architect"], 7)] and stats.saved == 6
    with pytest.raises(ValueError, match="No enabled job target"):
        cli._search_targets(p, "Nope")


def test_target_resume_is_sent_with_the_jobs_it_found(make_user):
    from jobagent import cli

    ctx, conn = make_user("alice")
    ctx.paths.resumes.mkdir(parents=True, exist_ok=True)
    (ctx.paths.resumes / "data.pdf").write_bytes(b"%PDF")
    p = _prefs(targets=[{"name": "Data", "titles": ["Data Architect"], "resume": "data.pdf"}])
    s = type("S", (), {"ctx": ctx})()
    found = {"search_json": json.dumps({"target": "Data"})}
    assert cli._target_resume(s, p, found) == ctx.paths.resumes / "data.pdf"
    assert cli._target_resume(s, p, {"search_json": "{}"}) is None  # found before targets: your rendered resume


def _write_prefs(ctx, data):
    ctx.paths.preferences.write_text(yaml.safe_dump(data), encoding="utf-8")


def test_profile_tab_manages_targets_and_keeps_backups(make_user, root):
    ctx, conn = make_user("alice")
    _write_prefs(ctx, {"search": {"titles": ["Senior Software Engineer"], "locations": ["Canada"]}})
    client = TestClient(create_app("alice", root, spawn=_no_spawn))
    view = client.get("/api/profile").json()["search"]
    assert [t["name"] for t in view["targets"]] == ["Main"] and "Senior Software Engineer" in json.dumps(view)

    r = _post(
        client,
        "/profile/target",
        {
            "original": "",
            "name": "Data",
            "titles": "Data Architect\nData Engineer",
            "locations": "Vancouver, BC\nCanada | remote",
            "enabled": "1",
        },
    )
    assert r["ok"] and "Job target 'Data' saved" in r["message"]
    saved = yaml.safe_load(ctx.paths.preferences.read_text(encoding="utf-8"))
    names = [t["name"] for t in saved["targets"]]
    assert names == ["Main", "Data"]  # the old search became "Main"
    assert saved["targets"][1]["locations"] == ["Vancouver, BC", {"name": "Canada", "workplace_types": ["remote"]}]
    assert list(ctx.paths.preferences.parent.glob("preferences.yaml.bak-*"))

    bad = _post(client, "/profile/target", {"original": "", "name": "data", "titles": "x", "enabled": "1"})
    assert "Not saved" in bad["message"] and "already a target" in bad["message"]
    bad = _post(
        client,
        "/profile/target",
        {"original": "Data", "name": "Data", "titles": "x", "locations": "Atlantis", "enabled": "1"},
    )
    assert "Not saved" in bad["message"] and "geoId" in bad["message"]
    _post(client, "/profile/target", {"original": "Data", "name": "Data", "titles": "Data Architect", "enabled": ""})
    assert dict(
        Preferences.model_validate(yaml.safe_load(ctx.paths.preferences.read_text())).search_targets()
    ).keys() == {"Main"}
    _post(client, "/profile/target/delete", {"name": "Data"})
    saved = yaml.safe_load(ctx.paths.preferences.read_text(encoding="utf-8"))
    assert [t["name"] for t in saved["targets"]] == ["Main"]
    assert "Keep at least one" in _post(client, "/profile/target/delete", {"name": "Main"})["message"]

    r = _post(
        client,
        "/profile/shared",
        {
            "locations": "Canada",
            "workplace_types": ["remote"],
            "posted_within_days": "3",
            "exclude_companies": "Bad Corp",
            "min_salary": "120,000",
        },
    )
    saved = yaml.safe_load(ctx.paths.preferences.read_text(encoding="utf-8"))
    assert saved["search"]["workplace_types"] == ["remote"] and saved["rules"]["exclude_companies"] == ["Bad Corp"]
    assert saved["rules"]["min_salary"] == 120000


def test_profile_tab_uploads_resumes_and_imports_in_the_background(make_user, root):
    ctx, conn = make_user("alice")
    calls = []

    def spawn(args, log, env):
        calls.append(args)
        return _no_spawn(args, log, env)

    client = TestClient(create_app("alice", root, spawn=spawn))
    up = lambda name, data: client.post(  # noqa: E731
        "/api/profile/resume/upload", headers={"X-CSRF-Token": client.app.state.csrf}, files={"file": (name, data)}
    ).json()["message"]
    assert "Uploaded cv.pdf" in up("../../cv.pdf", b"%PDF-1")
    assert (ctx.paths.resumes / "cv.pdf").read_bytes() == b"%PDF-1"
    assert "Not uploaded" in up("evil.exe", b"MZ")
    (ctx.paths.resumes / "cv.pdf.txt").write_text("text copy", encoding="utf-8")
    from jobagent.web.profile import resume_names

    assert resume_names(ctx) == ["cv.pdf"]  # an import's text copy isn't a resume
    assert client.get("/api/profile").json()["uploaded"] == ["cv.pdf"]
    assert client.get("/files", params={"path": str(ctx.paths.resumes / "cv.pdf")}).status_code == 200
    _post(client, "/profile/resume/import", {"name": "cv.pdf"})
    assert calls[-1][-4:] == ["profile", "import-resume", "--yes", str(ctx.paths.resumes / "cv.pdf")]
    assert "Not saved" in _post(client, "/profile/resume/import", {"name": "../app.db"})["message"]


def test_profile_corrections_are_checked_before_saving(make_user, root):
    ctx, conn = make_user("alice")
    client = TestClient(create_app("alice", root, spawn=_no_spawn))
    assert "Not saved" in _post(client, "/profile/extras", {"text": "set: [1, 2"})["message"]
    assert "Not saved" in _post(client, "/profile/extras", {"text": "update: [{section: x}]"})["message"]
    ok = _post(client, "/profile/extras", {"text": "set:\n  languages: [English]\n"})
    assert "Corrections saved." in ok["message"]


def test_reports_show_per_day_numbers(make_user, root):
    from jobagent.apply.daily_stats import daily_stats, totals
    from jobagent.core.clock import local_today
    from jobagent.memory.repos import RunsRepo
    from tests.test_web import _seed

    ctx, conn = make_user("alice")
    _seed(ctx, conn, "111", "Platform Engineer")  # found today, one review packet made today
    runs = RunsRepo(ctx, conn)
    rid = runs.start("match")
    runs.finish(rid, "done", 0.0, {"decisions": {"skip": 4, "apply": 1, "review": 2}, "filtered": {"company": 1}})
    rid = runs.start("search")
    runs.finish(rid, "done", 0.0, {"saved": 9, "filtered": {"applied": 2}})
    conn.execute(
        "UPDATE applications SET submitted_at = datetime('now') WHERE user_id = ? AND job_id = '111'", (ctx.user_id,)
    )
    conn.commit()
    rows = daily_stats(ctx, conn, 7)
    today = rows[0]
    assert today["day"] == local_today() and len(rows) == 7
    assert (today["found"], today["skipped"], today["needs_call"], today["matched"]) == (1, 7, 2, 1)
    assert (today["prepared"], today["submitted"]) == (1, 1)
    assert totals(rows)["found"] == 1
    rep = TestClient(create_app("alice", root, spawn=_no_spawn)).get("/api/reports").json()
    assert rep["span"] == 14 and rep["stats"][0]["needs_call"] == 2 and rep["totals"]["found"] == 1


def test_editing_the_built_in_target_changes_it_instead_of_clashing(make_user):
    """With no saved targets, the page shows the built-in "Main"; saving it under that name changes it."""
    import yaml

    from jobagent.web.profile import save_target

    ctx, _ = make_user("alice")
    data = yaml.safe_load(ctx.paths.preferences.read_text(encoding="utf-8"))
    data.pop("targets", None)
    ctx.paths.preferences.write_text(yaml.safe_dump(data), encoding="utf-8")
    titles = "\n".join([*data["search"]["titles"], "Full Stack Engineer"])
    save_target(ctx, "Main", {"name": "Main", "titles": titles, "enabled": "1"})
    saved = yaml.safe_load(ctx.paths.preferences.read_text(encoding="utf-8"))
    assert [t["name"] for t in saved["targets"]] == ["Main"]
    assert saved["targets"][0]["titles"][-1] == "Full Stack Engineer"
