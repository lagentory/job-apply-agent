"""The JSON API for the React app (docs/workflow/14-ui-redesign-plan.md): one user's data only, and every change
needs the CSRF header and a local origin. / opens the React app, served at /app (index.html for every route, only files
inside the built folder)."""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from jobagent.apply.review import ReviewsRepo  # noqa: E402
from jobagent.web.app import create_app  # noqa: E402

from .test_web import _no_spawn, _seed  # noqa: E402


@pytest.fixture
def api(make_user, root):
    alice, conn = make_user("alice")
    bob, conn_b = make_user("bob")
    a = _seed(alice, conn, "111", "Platform Engineer")
    b = _seed(bob, conn_b, "222", "Bob Secret Job")
    client = TestClient(create_app("alice", root, spawn=_no_spawn))
    csrf = client.get("/api/session").json()["csrf"]
    return client, {"X-CSRF-Token": csrf}, alice, conn, a, b


def test_reads_show_only_this_users_data(api):
    client, _, _, _, (app_id, rid, _), (bob_app, bob_review, _) = api
    for url in (
        "/api/nav",
        "/api/today",
        "/api/matches",
        "/api/reviews?status=all",
        "/api/questions",
        "/api/applications",
        "/api/runs",
        "/api/reports",
        "/api/profile",
        "/api/run",
    ):
        r = client.get(url)
        assert r.status_code == 200, url
        assert "Bob Secret Job" not in r.text, url
    rows = client.get("/api/reviews").json()["rows"]
    assert [r["title"] for r in rows] == ["Platform Engineer"] and rows[0]["to_check"] == 1
    detail = client.get(f"/api/reviews/{rid}").json()
    assert detail["p"]["flags"] == [False, True] and detail["screenshot"].startswith("/files?path=")
    assert client.get(f"/api/reviews/{bob_review}").status_code == 404
    assert client.get(f"/api/applications/{app_id}").json()["a"]["title"] == "Platform Engineer"
    assert client.get(f"/api/applications/{bob_app}").status_code == 404
    assert client.get("/api/nav").json()["review"] == 1


def test_changes_need_the_csrf_header_and_a_local_origin(api):
    client, headers, alice, conn, (_, rid, _), _ = api
    assert client.post("/api/pause").status_code == 403
    assert client.post("/api/pause", headers={"X-CSRF-Token": "wrong"}).status_code == 403
    evil = {**headers, "origin": "https://evil.example"}
    assert client.post("/api/pause", headers=evil).status_code == 403
    cross = {**headers, "sec-fetch-site": "cross-site"}
    assert client.post("/api/pause", headers=cross).status_code == 403
    assert not alice.paths.stop_file.exists()
    r = client.post("/api/pause", headers={**headers, "origin": "http://localhost:8765"})
    assert r.status_code == 200 and r.json()["kind"] == "warn" and alice.paths.stop_file.exists()
    assert client.post("/api/resume", headers=headers).json()["ok"] and not alice.paths.stop_file.exists()
    assert client.get("/api/nav", headers={"host": "evil.example"}).status_code == 400


def test_review_edit_and_decline_through_the_api(api):
    client, headers, alice, conn, (_, rid, _), _ = api
    r = client.post(f"/api/reviews/{rid}/answers/0", headers=headers, json={"value": "4"})
    assert r.json()["ok"]
    assert ReviewsRepo(alice, conn).get(rid)["packet"]["answers"][0]["value"] == "4"
    r = client.post(f"/api/reviews/{rid}/decline", headers=headers, json={"note": "not for me"})
    assert r.json()["ok"] and "Declined" in r.json()["message"]
    assert ReviewsRepo(alice, conn).get(rid)["status"] == "declined"
    again = client.post(f"/api/reviews/{rid}/decline", headers=headers, json={})
    assert again.status_code == 200 and again.json()["ok"] is False and again.json()["kind"] == "bad"


def test_the_react_app_is_served_and_only_on_localhost(make_user, root, tmp_path):
    make_user("alice")
    spa = tmp_path / "spa"
    (spa / "assets").mkdir(parents=True)
    (spa / "index.html").write_text("<!doctype html><div id=root></div>", encoding="utf-8")
    (spa / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("no", encoding="utf-8")
    client = TestClient(create_app("alice", root, spawn=_no_spawn, spa=spa))
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/app/"
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/classic").status_code == 404  # the classic pages are gone
    for url in ("/app/", "/app/matches", "/app/reviews/abc"):
        assert client.get(url).text.startswith("<!doctype html>"), url
    js = client.get("/app/assets/app.js")
    assert js.text == "console.log(1)" and "immutable" in js.headers["cache-control"]
    assert client.get("/app/../secret.txt").text != "no"
    assert client.get("/app/%2e%2e/secret.txt").text.startswith("<!doctype html>")
    # without a build, the app says how to build it
    plain = TestClient(create_app("alice", root, spawn=_no_spawn, spa=tmp_path / "none"))
    assert plain.get("/app/").status_code == 404 and "npm run build" in plain.get("/app/").text


def test_answers_list_edit_and_delete(api):
    from jobagent.qa.memory import AnswersRepo
    from jobagent.qa.types import FormField

    client, h, alice, conn, *_ = api
    repo = AnswersRepo(alice, conn)
    yes = repo.add(
        FormField("Do you have .NET experience?", "radio", ("Yes", "No")),
        "has_skill:dotnet",
        "Yes",
        "user",
        approved=True,
    )
    ref = repo.add(
        FormField("Were you referred by an employee?", "radio", ("Yes", "No")),
        None,
        "No",
        "user",
        approved=True,
        company="Acme",
        job_id="J1",
        job_only=True,
    )
    rows = client.get("/api/answers").json()["answers"]
    assert {r["id"] for r in rows} == {yes, ref}
    assert next(r for r in rows if r["id"] == ref)["job_only"] is True

    bad = client.post(f"/api/answers/{yes}", json={"answer": "Maybe"}, headers=h).json()
    assert bad["kind"] == "bad" and "Choose one of" in bad["message"]
    assert client.post(f"/api/answers/{yes}", json={"answer": "no"}, headers=h).json()["ok"]
    assert repo.get(yes).answer == "No"
    assert client.post(f"/api/answers/{yes}", json={"job_only": True}, headers=h).json()["kind"] == "bad"  # no job
    assert client.post(f"/api/answers/{ref}", json={"job_only": False}, headers=h).json()["ok"]
    assert repo.get(ref).job_only is False
    assert {r["id"] for r in client.get("/api/answers").json()["answers"]} == {yes, ref}

    assert client.post(f"/api/answers/{ref}/delete", headers=h).json()["ok"]
    assert repo.get(ref) is None
    assert client.post(f"/api/answers/{ref}/delete", headers=h).json()["kind"] == "bad"


@pytest.mark.parametrize(
    ("kind", "status", "stats", "when", "clears"),
    [
        ("search", "done", {"cards": 40}, "2026-12-21 20:00:00", True),
        ("apply", "done", {"results": {"1": "SUBMITTED"}}, "2026-12-21 20:00:00", True),
        ("search", "done", {"cards": 0}, "2026-12-21 20:00:00", False),
        ("apply", "done", {"results": {}}, "2026-12-21 20:00:00", False),
        ("apply", "done", {"results": {"1": "FAILED"}}, "2026-12-21 20:00:00", False),
        ("apply", "failed", {"results": {"1": "APPROVED"}}, "2026-12-21 20:00:00", False),
        ("match", "done", {"jobs": 3}, "2026-12-21 20:00:00", False),
        ("search", "done", {"cards": 40}, "2026-12-21 15:00:00", False),  # before the block
    ],
)
def test_a_blocked_daily_run_is_cleared_by_linkedin_working_again(make_user, kind, status, stats, when, clears):
    import json

    from jobagent.web.queries import today

    ctx, conn = make_user("alice")
    add = "INSERT INTO runs(id, user_id, kind, started_at, ended_at, status, stats_json) VALUES (?,?,?,?,?,?,?)"
    conn.execute(add, ("d", "alice", "daily", "2026-12-21 16:13:00", "2026-12-21 16:20:00", "blocked", "{}"))
    assert today(ctx, conn)["last_run"]["worked_again_at"] is None
    conn.execute(add, ("x", "alice", kind, when, when, status, json.dumps(stats)))
    assert today(ctx, conn)["last_run"]["worked_again_at"] == (when if clears else None)
