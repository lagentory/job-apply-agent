"""Phase 7c/7d: the web UI's actions through its JSON API (the React app's only back end). Screenshots are served
only from that user's folder; report Markdown is escaped; review edit/approve/decline; approve-all-safe; questions
answered (remembered) or given up; background runs one at a time. Reads and the CSRF and host checks: test_api.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from jobagent.apply.repo import ApplyRepo  # noqa: E402
from jobagent.apply.review import ReviewsRepo, build_packet  # noqa: E402
from jobagent.memory.repos import RunsRepo  # noqa: E402
from jobagent.search.models import JobPosting  # noqa: E402
from jobagent.search.repo import JobsRepo  # noqa: E402
from jobagent.web.app import create_app  # noqa: E402
from jobagent.web.queries import markdown_lite  # noqa: E402


def _seed(ctx, conn, job_id: str, title: str):
    JobsRepo(ctx, conn).save(
        JobPosting(
            job_id=job_id,
            url=f"https://www.linkedin.com/jobs/view/{job_id}/",
            title=title,
            company="Acme",
            easy_apply=True,
            description="x",
        ),
        status="DISCOVERED",
    )
    conn.execute("UPDATE jobs SET status = 'READY_TO_SUBMIT' WHERE user_id = ? AND job_id = ?", (ctx.user_id, job_id))
    conn.commit()
    repo = ApplyRepo(ctx, conn)
    app_id = repo.start(job_id, "prepare")
    shot = ctx.paths.root / "screenshots" / f"{job_id}.png"
    shot.parent.mkdir(parents=True, exist_ok=True)
    shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    answers = [
        {"question": "Years of Go?", "type": "number", "value": "3", "source": "user", "action": "fill"},
        {
            "question": "Why us?",
            "type": "textarea",
            "value": "<script>alert(1)</script>Because.",
            "source": "llm_inferred",
            "confidence": 0.7,
            "action": "fill",
        },
    ]
    repo.finish(app_id, result="AWAITING_APPROVAL: ready for your review", answers=answers, screenshot=str(shot))
    state = {"job_id": job_id, "job": {"title": title, "company": "Acme", "url": "u"}, "answers": answers}
    packet = build_packet(
        state, resume=None, tailored=False, needs_review=["Why us?: written by the model"], screenshot=str(shot)
    )
    rid = ReviewsRepo(ctx, conn).create(job_id, app_id, packet)
    return app_id, rid, shot


@pytest.fixture
def two_users(make_user, root):
    alice, conn = make_user("alice")
    bob, conn_b = make_user("bob")
    a = _seed(alice, conn, "111", "Platform Engineer")
    b = _seed(bob, conn_b, "222", "Bob Secret Job")
    runs = RunsRepo(alice, conn)
    rid = runs.start("daily")
    runs.finish(
        rid,
        "partial",
        0.12,
        {
            "submitted": 1,
            "to_review": 1,
            "questions": 0,
            "browser": "unreachable",
            "steps": [{"name": "match", "status": "done", "detail": "", "stats": {}}],
        },
    )
    (alice.paths.root / "reports").mkdir(parents=True, exist_ok=True)
    (alice.paths.root / "reports" / "2026-12-08.md").write_text(
        "# Job applications - 2026-12-08 (alice)\n\n- Submitted: **1** of a daily cap of 15\n\n## Failed\n\n"
        "- <b>x</b> (`1`)\n  https://www.linkedin.com/jobs/view/1/\n",
        encoding="utf-8",
    )
    client = TestClient(create_app("alice", root, spawn=_no_spawn))
    return client, alice, a, b


def test_other_users_records_and_files_are_not_served(two_users):
    client, alice, (_, _, shot), (bob_app, bob_review, bob_shot) = two_users
    assert client.get(f"/api/reviews/{bob_review}").status_code == 404
    assert client.get(f"/api/applications/{bob_app}").status_code == 404
    assert client.get("/files", params={"path": str(shot)}).status_code == 200
    assert client.get("/files", params={"path": str(bob_shot)}).status_code == 404
    env = alice.paths.root / "secret.txt"
    env.write_text("x")
    assert client.get("/files", params={"path": str(env)}).status_code == 404  # not an image
    assert client.get("/files", params={"path": str(alice.paths.root / ".." / "bob" / "x.png")}).status_code == 404


def test_paths_are_checked_against_the_folder_before_the_file_system(tmp_path):
    from jobagent.web import queries

    base = tmp_path / "base"
    (base / "sub").mkdir(parents=True)
    (base / "sub" / "a.png").write_text("x")
    (tmp_path / "outside.png").write_text("x")
    assert queries.inside(base, "sub/a.png") == (base / "sub" / "a.png").resolve()
    assert queries.inside(base, str(base / "sub" / "a.png")) is not None  # absolute, but inside
    for raw in ("../outside.png", str(tmp_path / "outside.png"), "sub/../../outside.png", str(tmp_path / "base2")):
        assert queries.inside(base, raw) is None, raw
    assert queries.inside(base, "../not-there.png") is None  # decided from the path alone, file or not


def test_messages_never_carry_keys():
    from jobagent.web.api import done

    fake_key = "sk" + "-ant-api03-" + "x" * 20  # built here so secret scanners don't take it for a real key
    msg = done(f"Provider: bad x-api-key {fake_key} (Bearer abcdefghij0123456789)", "bad")
    assert fake_key not in msg["message"] and "abcdefghij0123456789" not in msg["message"]
    assert done("Not saved: hours must be HH:MM-HH:MM", "bad")["message"] == "Not saved: hours must be HH:MM-HH:MM"


def test_report_markdown_is_escaped():
    out = markdown_lite("# T\n\n- <b>x</b> **bold** `code`\n  https://a.example/x\n")
    assert "<h2>T</h2>" in out and "&lt;b&gt;" in out and "<strong>bold</strong>" in out
    assert '<a href="https://a.example/x"' in out and "<code>code</code>" in out
    assert json.dumps(out)  # plain string


def test_run_summary_is_readable():
    from jobagent.web.queries import run_summary

    line = run_summary("match", {"jobs": 32, "cost_usd": 0.04955470500000025, "stopped": None, "rate": 0.123456})
    assert line == "jobs 32 · rate 0.123"
    daily = run_summary("daily", {"submitted": 2, "to_review": 3, "questions": 1})
    assert daily == "2 sent · 3 to review · 1 questions"
    assert run_summary("apply", {"results": {"123": "HELD"}}) == "123: HELD"


# ------------------------------------------------------------------------- 7d


class FakeProc:
    def __init__(self):
        self.code = None

    def poll(self):
        return self.code


def _no_spawn(args, log, env):  # tests never start a real background command
    log.write_text("", encoding="utf-8")
    proc = FakeProc()
    proc.code = 0
    return proc


def _post(client, url, data=None):
    """A change through the API, as the React app sends it; returns the JSON answer (ok, kind, message)."""
    r = client.post(f"/api{url}", json=data or {}, headers={"X-CSRF-Token": client.app.state.csrf})
    return r.json() if r.status_code == 200 else r


def _msg(client, url, data=None) -> str:
    return _post(client, url, data)["message"]


def test_review_edit_approve_and_decline(two_users, make_user):
    client, alice, (_, rid, _), (_, bob_rid, _) = two_users
    _, conn = make_user("alice")
    reviews = ReviewsRepo(alice, conn)
    before = reviews.get(rid)

    r = _post(client, f"/reviews/{rid}/answers/0", {"value": "lots"})  # a number field
    assert not r["ok"] and "doesn" in r["message"] and reviews.get(rid)["packet"]["answers"][0]["value"] == "3"
    assert "Answer changed" in _msg(client, f"/reviews/{rid}/answers/1", {"value": "I like your <product>."})
    after = reviews.get(rid)
    a = after["packet"]["answers"][1]
    assert a["value"] == "I like your <product>." and a["source"] == "user" and a["edited"]
    assert after["answers_hash"] != before["answers_hash"] == before["packet"]["answers_hash"]
    assert after["answers_hash"] == after["packet"]["answers_hash"]
    with pytest.raises(ValueError, match="choices"):  # an old packet without the options
        conn.execute(
            "UPDATE reviews SET packet_json = json_set(packet_json, '$.answers[0].type', 'radio') WHERE id = ?", (rid,)
        )
        conn.commit()
        reviews.edit_answer(rid, 0, "Yes")
    conn.execute(
        "UPDATE reviews SET packet_json = json_set(packet_json, '$.answers[0].type', 'number') WHERE id = ?", (rid,)
    )
    conn.commit()

    assert "Approved" in _msg(client, f"/reviews/{rid}/approve")
    assert reviews.get(rid)["status"] == "approved" and ApplyRepo(alice, conn).status("111") == "APPROVED"
    assert "not pending" in _msg(client, f"/reviews/{rid}/approve")
    assert "only pending reviews" in _msg(client, f"/reviews/{rid}/answers/1", {"value": "late"})

    # another user's review: refused, and untouched
    assert not _post(client, f"/reviews/{bob_rid}/approve")["ok"]
    bob, conn_b = make_user("bob")
    assert ReviewsRepo(bob, conn_b).get(bob_rid)["status"] == "pending"

    _, rid2, _ = _seed(alice, conn, "333", "Second Job")
    assert "Declined" in _msg(client, f"/reviews/{rid2}/decline", {"note": "too far"})
    d = reviews.get(rid2)
    assert d["status"] == "declined" and d["note"] == "too far" and ApplyRepo(alice, conn).status("333") == "SKIPPED"
    assert "333" in reviews.declined_job_ids()  # never picked up again by a run


def test_approve_safe_skips_anything_to_check(two_users, make_user):
    client, alice, (_, flagged_rid, _), _ = two_users
    _, conn = make_user("alice")
    _, safe_rid, _ = _seed(alice, conn, "444", "Safe Job")
    reviews = ReviewsRepo(alice, conn)
    packet = reviews.get(safe_rid)["packet"]
    packet.update(needs_review=[], answers=packet["answers"][:1])
    conn.execute("UPDATE reviews SET packet_json = ? WHERE id = ?", (json.dumps(packet), safe_rid))
    conn.commit()
    assert client.get("/api/reviews").json()["safe"] == 1
    assert "Approved 1 review" in _msg(client, "/reviews/approve-safe")
    assert reviews.get(safe_rid)["status"] == "approved" and reviews.get(flagged_rid)["status"] == "pending"
    assert "Nothing to approve" in _msg(client, "/reviews/approve-safe")


def test_questions_answered_once_for_every_waiting_job_or_given_up(two_users, make_user):
    from jobagent.qa.memory import AnswersRepo

    client, alice, *_ = two_users
    _, conn = make_user("alice")
    repo = ApplyRepo(alice, conn)
    for job_id in ("111", "333", "555"):
        if job_id != "111":
            _seed(alice, conn, job_id, f"Job {job_id}")
        conn.execute("UPDATE jobs SET status = 'WAITING_FOR_USER' WHERE user_id = 'alice' AND job_id = ?", (job_id,))
    conn.commit()
    sponsor = {"label": "Do you need visa sponsorship?", "type": "radio", "options": ["Yes", "No"]}
    p1 = repo.park("111", sponsor, "No")
    repo.park("333", {**sponsor, "label": "Do you need  visa sponsorship"}, None)  # same question, other job
    p3 = repo.park("555", {"label": "Clearance level?", "type": "text", "options": []}, None)

    rows = client.get("/api/questions").json()["rows"]
    assert len(rows) == 2 and {j["title"] for q in rows for j in q["jobs"]} >= {"Job 333", "Platform Engineer"}

    assert "doesn" in _msg(client, f"/questions/{p1}/answer", {"value": "Maybe"})
    r = _msg(client, f"/questions/{p1}/answer", {"value": "no"})
    assert "Saved" in r and "2 job(s)" in r
    saved = AnswersRepo(alice, conn).by_question("Do you need visa sponsorship?")
    assert saved and saved[0].answer == "No" and saved[0].approved
    assert {r["job_id"] for r in repo.pending()} == {"555"}
    assert "already answered" in _msg(client, f"/questions/{p1}/answer", {"value": "No"})

    assert "1 job(s)" in _msg(client, f"/questions/{p3}/give-up")
    assert repo.status("555") == "ABANDONED" and repo.pending() == []
    assert repo.status("111") == "WAITING_FOR_USER"  # answered jobs wait for the next run


def test_question_about_one_employer_answers_only_its_job(two_users, make_user):
    from jobagent.qa.memory import AnswersRepo

    client, alice, *_ = two_users
    _, conn = make_user("alice")
    repo = ApplyRepo(alice, conn)
    _seed(alice, conn, "333", "Job 333")
    for job_id in ("111", "333"):
        conn.execute("UPDATE jobs SET status = 'WAITING_FOR_USER' WHERE user_id = 'alice' AND job_id = ?", (job_id,))
    conn.commit()
    q = {"label": "Were you referred by a current employee?", "type": "radio", "options": ["Yes", "No"]}
    p1 = repo.park("111", q, None)
    repo.park("333", q, None)
    assert "1 job(s)" in _msg(client, f"/questions/{p1}/answer", {"value": "No"})
    assert {r["job_id"] for r in repo.pending()} == {"333"}  # the other employer still asks
    answers = AnswersRepo(alice, conn)
    assert answers.list() == [] and answers.for_job("111", q["label"])[0].answer == "No"


def test_background_runs_one_at_a_time(two_users, root):
    _, alice, *_ = two_users
    calls, procs = [], []

    def spawn(args, log, env):
        calls.append(args)
        procs.append(FakeProc())
        log.write_text("Sending 1 approved ...\n", encoding="utf-8")
        return procs[-1]

    client = TestClient(create_app("alice", root, spawn=spawn))
    assert "Send approved started" in _msg(client, "/run/submit")
    job = client.get("/api/run").json()["job"]
    assert job["running"] and "Sending 1 approved" in job["tail"]
    assert calls[0][-4:] == ["--user", "alice", "submit-approved", "--unattended"]
    assert "still running" in _msg(client, "/run/daily") and len(calls) == 1
    procs[0].code = 0
    assert client.get("/api/run").json()["job"]["running"] is False
    _post(client, "/pause")
    assert "resume first" in _msg(client, "/run/daily") and len(calls) == 1
    _post(client, "/resume")
    assert "Daily run started" in _msg(client, "/run/daily") and calls[1][-1] == "daily"
    assert "unknown run" in _msg(client, "/run/rm")


def test_matches_page_lists_reasons_and_sends_jobs_to_apply_or_skip(two_users, make_user, root):
    from jobagent.profile.store import save_profile
    from jobagent.programs.matcher import Gap, MatchResult
    from tests.test_matching import _profile

    _, alice, *_ = two_users
    calls, procs = [], []

    def spawn(args, log, env):
        calls.append(args)
        procs.append(FakeProc())
        log.write_text("Mode: prepare\n", encoding="utf-8")
        return procs[-1]

    client = TestClient(create_app("alice", root, spawn=spawn))
    _, conn = make_user("alice")
    save_profile(alice, _profile())
    repo = JobsRepo(alice, conn)
    jobs = (("701", "Staff Engineer", 64), ("702", "Data Analyst", 55), ("703", "Platform Lead", 52))
    for job_id, title, score in jobs:
        repo.save(
            JobPosting(
                job_id=job_id,
                url=f"https://www.linkedin.com/jobs/view/{job_id}/",
                title=title,
                company="Initech",
                easy_apply=True,
                description="Build things.",
            ),
            status="DISCOVERED",
        )
        result = MatchResult(
            decision="review",
            score=score,
            summary=f"{title}: partial fit.",
            gaps=[Gap(requirement="Go", must_have=True), Gap(requirement="Rust")],
        )
        repo.set_match(job_id, "NEEDS_REVIEW", score, {"result": result.model_dump()})

    m = client.get("/api/matches").json()
    assert [j["job_id"] for j in m["rows"]] == ["701", "702", "703"]  # best first
    top = m["rows"][0]
    assert top["why"] == "Staff Engineer: partial fit. | missing: Go" and top["gaps"] == [["Go", True], ["Rust", False]]
    assert m["counts"]["NEEDS_REVIEW"] == 3 and "Bob Secret Job" not in json.dumps(m)

    # Apply: prepared right away (nothing sent).
    assert "preparing it now" in _msg(client, "/matches/701/label", {"decision": "apply", "note": "worth a try"})
    assert repo.get("701")["status"] == "MATCHED"
    assert calls[0][-8:] == ["apply", "--mode", "prepare", "--unattended", "--limit", "1", "--job", "701"]

    # A second Apply while that runs is queued, and starts by itself when the first one ends.
    assert "queued" in _msg(client, "/matches/702/label", {"decision": "apply"}) and len(calls) == 1
    procs[0].code = 0
    client.get("/api/run")
    assert len(calls) == 2 and calls[1][-2:] == ["--job", "702"]

    assert "701" in [j["job_id"] for j in client.get("/api/matches?status=MATCHED").json()["rows"]]
    procs[1].code = 0  # both done; a job marked apply earlier (MATCHED, never prepared) goes with "Prepare all"
    conn.execute("UPDATE jobs SET status = 'MATCHED' WHERE user_id = 'alice' AND job_id = '702'")
    conn.commit()
    assert len(client.get("/api/matches?status=MATCHED").json()["rows"]) == 2
    assert "2 job(s): preparing them now" in _msg(client, "/matches/prepare-all")
    assert calls[2][-5:-4] == ["2"] and sorted(calls[2][-3::2]) == ["701", "702"]
    procs[2].code = 0
    assert "skipped" in _msg(client, "/matches/703/label", {"decision": "skip"})
    assert repo.get("703")["status"] == "SKIPPED"
    assert client.get("/api/matches").json()["rows"] == []
    assert _post(client, "/matches/222/label", {"decision": "apply"}).status_code == 404  # bob's job
    assert "be relabelled here" in _msg(client, "/matches/111/label", {"decision": "apply"})
    assert client.get("/api/matches?status=SUBMITTED").status_code == 404


def test_applied_by_you_undecide_and_one_row_per_job(two_users, make_user):
    from jobagent.apply.review import ReviewsRepo

    client, alice, *_ = two_users
    _, conn = make_user("alice")
    repo = ApplyRepo(alice, conn)
    for job_id, title in (("801", "Waiting Job"), ("802", "Applied By Hand"), ("803", "Prepared Job")):
        _seed(alice, conn, job_id, title)
    conn.execute("UPDATE jobs SET status = 'WAITING_FOR_USER' WHERE user_id = 'alice' AND job_id IN ('801', '802')")
    conn.execute("UPDATE jobs SET status = 'AWAITING_APPROVAL' WHERE user_id = 'alice' AND job_id = '803'")
    conn.commit()
    weird = {"label": "Describe your favourite colour in binary", "type": "text", "options": []}
    p1 = repo.park("801", weird, None)
    repo.park("802", {"label": "Anything?", "type": "text", "options": []}, None)
    review_id = ReviewsRepo(alice, conn).list("pending")[0]["id"]
    conn.execute("UPDATE reviews SET job_id = '803' WHERE id = ?", (review_id,))
    conn.commit()

    # Applied by hand on LinkedIn: marked, its questions closed, its review packet set aside; sent jobs untouched.
    conn.execute("UPDATE jobs SET status = 'SUBMITTED' WHERE user_id = 'alice' AND job_id = '111'")
    conn.commit()
    assert repo.mark_applied_by_you(["802", "803", "111", "nope"]) == ["802", "803"]
    assert repo.status("802") == "APPLIED_ELSEWHERE" and repo.status("803") == "APPLIED_ELSEWHERE"
    assert ReviewsRepo(alice, conn).get(review_id)["status"] == "superseded"
    assert [q["job_id"] for q in repo.pending()] == ["801"]
    assert repo.mark_applied_by_you(["802"]) == []

    # A weird question: back to Matches, "needs your call", nothing remembered.
    assert "1 job(s) moved back to Matches" in _msg(client, f"/questions/{p1}/undecide")
    assert repo.status("801") == "NEEDS_REVIEW" and repo.pending() == []

    # Applications: one row per job with its status now; "every attempt" lists each one.
    rows = client.get("/api/applications").json()["rows"]
    assert [r["title"] for r in rows].count("Applied By Hand") == 1
    assert len(client.get("/api/applications?status=APPLIED_ELSEWHERE").json()["rows"]) == 2
    assert len(client.get("/api/applications?every=1").json()["rows"]) >= len(rows)


def test_a_broken_form_fails_that_job_and_the_run_goes_on(make_user, tmp_path):
    from jobagent.browser.pages.easy_apply import EasyApplyError
    from jobagent.workflow import apply_graph as g

    ctx, conn = make_user("alice")
    _seed(ctx, conn, "901", "Odd Form")
    repo = ApplyRepo(ctx, conn)
    conn.execute("UPDATE jobs SET status = 'MATCHED' WHERE user_id = 'alice' AND job_id = '901'")
    conn.commit()
    shot = tmp_path / "failed.png"

    class Modal:
        discarded = False

        def open(self, url):
            raise EasyApplyError("no Next or Review button on this step")

        def discard(self):
            Modal.discarded = True

    class Graph:
        def invoke(self, state, config):
            repo.set_status("901", "APPLYING")
            self.app_id = repo.start("901", "prepare")
            Modal().open("x")

        def get_state(self, config):
            return type("S", (), {"values": {"app_id": self.app_id, "answers": []}})()

    rt = g.Runtime(Modal(), None, repo, None, capture=lambda label: [shot])
    graph = Graph()
    out = g.apply_one(graph, rt, user_id="alice", run_id="r", job={"job_id": "901"}, mode="prepare", ask=lambda q: "")
    assert out["result"] == "FAILED" and "no Next or Review button" in out["reason"] and Modal.discarded
    app = next(a for a in repo.applications("901") if a["id"] == graph.app_id)
    assert app["result"].startswith("FAILED: EasyApplyError") and app["screenshot_path"] == str(shot)
    assert repo.status("901") == "FAILED"


def test_answered_jobs_are_prepared_now_not_left_waiting(two_users, make_user, root):
    _, alice, *_ = two_users
    calls = []

    def spawn(args, log, env):
        calls.append(args)
        log.write_text("", encoding="utf-8")
        return FakeProc()

    client = TestClient(create_app("alice", root, spawn=spawn))
    _, conn = make_user("alice")
    repo = ApplyRepo(alice, conn)
    for job_id in ("611", "612", "613"):
        _seed(alice, conn, job_id, f"Job {job_id}")
    conn.execute(
        "UPDATE jobs SET status = 'WAITING_FOR_USER' WHERE user_id = 'alice' AND job_id IN ('611', '612', '613')"
    )
    conn.commit()
    p1 = repo.park("611", {"label": "Years of Go?", "type": "number", "options": []}, None)
    repo.park("612", {"label": "Years of Go?", "type": "number", "options": []}, None)
    repo.park("612", {"label": "Clearance?", "type": "text", "options": []}, None)
    # 613 has nothing open (answered earlier): shown as ready, one click prepares it.
    assert [j["title"] for j in client.get("/api/questions").json()["ready"]] == ["Job 613"]
    waiting = client.get("/api/applications?status=WAITING_FOR_USER").json()["rows"]
    assert [r.get("now") for r in waiting].count("ANSWERED") == 1

    # Answering the last question of 611 prepares it right away; 612 still waits on another question.
    r = _msg(client, f"/questions/{p1}/answer", {"value": "4"})
    assert "1 job(s) have all their answers: preparing them now" in r and "1 job(s) still wait" in r
    assert calls[-1][-2:] == ["--job", "611"]
    assert "queued" in _msg(client, "/questions/prepare-ready")  # 613 waits for 611's run to finish


def test_every_job_shows_when_it_was_found(two_users):
    client, *_ = two_users
    assert all(a["found_at"] for a in client.get("/api/today").json()["t"]["attempts"])
    assert all(r["found_at"] for r in client.get("/api/reviews").json()["rows"])
    assert all(r["found_at"] for r in client.get("/api/applications").json()["rows"])


def test_a_job_without_easy_apply_is_skipped_not_failed(make_user):
    from jobagent.browser.pages.easy_apply import NO_EASY_APPLY, EasyApplyError
    from jobagent.workflow import apply_graph as g

    ctx, conn = make_user("alice")
    _seed(ctx, conn, "951", "Company Site Only")
    conn.execute("UPDATE jobs SET status = 'MATCHED' WHERE user_id = 'alice' AND job_id = '951'")
    conn.commit()
    repo = ApplyRepo(ctx, conn)

    class Modal:
        def open(self, url):
            raise EasyApplyError(NO_EASY_APPLY + ": apply on the company's site if you want it")

    tid = "t:noea"
    g.RUNTIMES[tid] = g.Runtime(Modal(), None, repo, None)
    try:
        state = {"job_id": "951", "mode": "prepare", "job": {"url": "u"}}
        out = g.open_node(state, {"configurable": {"thread_id": tid}})
    finally:
        g.RUNTIMES.pop(tid, None)
    assert out["result"] == "SKIPPED" and "company's site" in out["reason"]
    assert conn.execute("SELECT easy_apply FROM jobs WHERE job_id = '951'").fetchone()[0] == 0
    repo.set_status("951", "SKIPPED")  # the record step can store it: APPLYING -> SKIPPED is allowed
    assert repo.status("951") == "SKIPPED"


def test_approving_sends_now_or_right_after_the_current_run(two_users, make_user, root):
    _, alice, (_, rid, _), _ = two_users
    calls = []

    def spawn(args, log, env):
        calls.append(args)
        log.write_text("", encoding="utf-8")
        return FakeProc()

    app = create_app("alice", root, spawn=spawn)
    client = TestClient(app)
    _, conn = make_user("alice")
    _, rid2, _ = _seed(alice, conn, "444", "Another Job")
    r = _msg(client, f"/reviews/{rid}/approve")
    assert "Sending it now" in r and calls[-1][-2:] == ["submit-approved", "--unattended"]
    assert "sent as soon as the current run finishes" in _msg(client, f"/reviews/{rid2}/approve")
    assert len(calls) == 1  # one run at a time: the second send waits


def test_good_undecided_jobs_are_prepared_for_review(two_users, make_user, root):
    _, alice, *_ = two_users
    calls = []

    def spawn(args, log, env):
        calls.append(args)
        log.write_text("", encoding="utf-8")
        return FakeProc()

    from jobagent.core.user_settings import save_settings

    save_settings(make_user("alice")[0], root, {"run.daily_application_cap": 15})  # room for both jobs
    client = TestClient(create_app("alice", root, spawn=spawn))
    _, conn = make_user("alice")
    for job_id, score in (("701", 72), ("702", 61), ("703", 45)):
        _seed(alice, conn, job_id, f"Job {job_id}")
        conn.execute(
            "UPDATE jobs SET status = 'NEEDS_REVIEW', easy_apply = 1, match_score = ?, match_json = '{}' "
            "WHERE user_id = 'alice' AND job_id = ?",
            (score, job_id),
        )
    conn.commit()
    m = client.get("/api/matches").json()
    assert m["floor"]["floor"] == 50 and m["likely"] == 2 and m["now_n"] == 2
    assert "preparing them now" in _msg(client, "/matches/prepare-likely")
    assert calls[-1][-4:] == ["--job", "701", "--job", "702"]


def test_suggestions_come_from_your_earlier_answers_first(make_user):
    from types import SimpleNamespace

    from jobagent.qa.memory import AnswersRepo
    from jobagent.qa.suggest import history_suggestion
    from jobagent.qa.types import FormField

    ctx, conn = make_user("alice")
    answers = AnswersRepo(ctx, conn)
    answers.add(
        FormField("Proficiency with cloud platforms such as AWS or GCP", "text", (), True),
        "skill_cloud",
        "Yes: AWS daily for 6 years",
        "user",
        approved=True,
    )
    qa = SimpleNamespace(answers=answers, embedder=None, ctx=ctx)
    hit = history_suggestion(qa, FormField("Proficiency with cloud platforms (AWS, Azure, or GCP)", "text", (), True))
    assert hit and hit[0] == "Yes: AWS daily for 6 years" and "earlier answer" in hit[1] and "check it fits" in hit[1]
    # a choice field gets the earlier answer mapped to one of its options, or nothing
    radio = FormField("Proficiency with cloud platforms", "radio", ("Yes", "No"), True)
    assert history_suggestion(qa, radio)[0] == "Yes"
    assert history_suggestion(qa, FormField("Proficiency with cloud platforms", "select", ("A", "B"), True)) is None
    assert history_suggestion(qa, FormField("What is your favourite colour?", "text", (), True)) is None


def test_review_decisions_become_labels_and_learning_waits_for_enough(two_users, make_user, monkeypatch):
    from types import SimpleNamespace

    from jobagent.matching import learn
    from jobagent.memory.repos import ExamplesRepo
    from jobagent.web import actions

    _, alice, *_ = two_users
    ctx, conn = make_user("alice")
    _seed(alice, conn, "811", "Labelled Job")
    conn.execute("UPDATE jobs SET description = 'Build things', status = 'APPROVED' WHERE job_id = '811'")
    conn.commit()
    monkeypatch.setattr("jobagent.profile.store.load_profile", lambda c: None)
    import jobagent.matching.label as label_mod

    monkeypatch.setattr(label_mod, "match_inputs", lambda *a, **k: {"job": "x"})
    before = ExamplesRepo(ctx, conn).count("matcher")
    assert actions.label_from_review(ctx, conn, "811", "apply")
    assert ExamplesRepo(ctx, conn).count("matcher") == before + 1
    assert ApplyRepo(ctx, conn).status("811") == "APPROVED"  # the label never moves the job back

    calls = []

    def fake_optimize(c, cn, module, optimizer):
        calls.append((module, optimizer))
        base, cand = SimpleNamespace(score=0.5), SimpleNamespace(score=0.7)
        return SimpleNamespace(activated=True, baseline=base, candidate=cand, reason="ok", cost_usd=0.1)

    monkeypatch.setattr(learn, "MIN_LABELS", 1)
    out = learn.maybe_learn(ctx, conn, after=10, optimize_fn=fake_optimize)
    assert "skipped" in out and calls == []
    out = learn.maybe_learn(ctx, conn, after=10, force=True, optimize_fn=fake_optimize)
    assert out["activated"] and calls == [("matcher", "bootstrap_fewshot")]
    assert learn.learn_state(ctx, conn)["new"] == 0


def test_application_page_shows_its_steps(make_user, root):
    from jobagent.apply.steps import StepsRepo

    alice, conn = make_user("alice")
    app_id, _, _ = _seed(alice, conn, "111", "Platform Engineer")
    repo = StepsRepo(alice, conn)
    for i, (node, out) in enumerate((("open", "ok"), ("decide", "ok"), ("advance", "stuck"), ("record", "held")), 1):
        repo.add(
            job_id="111",
            app_id=app_id,
            seq=i,
            node=node,
            page=1,
            started_at="2026-12-11 09:00:00",
            ms_total=3000,
            ms_pacing=2000,
            model_calls=1,
            cost_usd=0.001,
            fields=3 if node == "decide" else 0,
            outcome=out,
        )
    d = TestClient(create_app("alice", root, spawn=_no_spawn)).get(f"/api/applications/{app_id}").json()
    assert [s["node"] for s in d["steps"]] == ["open", "decide", "advance", "record"]
    trip = d["trip"]
    assert trip["ms_pacing"] == 8000 and round(trip["cost_usd"], 4) == 0.004


def test_matches_sort_by_newest_or_score(make_user, root):
    """Sorted by newest, the list follows posting date, not score; a bad value falls back to score."""
    from jobagent.profile.store import save_profile
    from jobagent.programs.matcher import MatchResult
    from tests.test_matching import _profile

    client = TestClient(create_app("alice", root, spawn=lambda args, log, env: FakeProc()))
    alice, conn = make_user("alice")
    save_profile(alice, _profile())
    repo = JobsRepo(alice, conn)
    # score order: 901 (80), 902 (70), 903 (60); newest order: 903 (today), 901 (2 days), 902 (5 days)
    for job_id, score, posted in (
        ("901", 80, "Posted 2 days ago"),
        ("902", 70, "Posted 5 days ago"),
        ("903", 60, None),
    ):
        repo.save(
            JobPosting(
                job_id=job_id,
                url=f"https://www.linkedin.com/jobs/view/{job_id}/",
                title=f"Job {job_id}",
                company="Initech",
                easy_apply=True,
                posted=posted,
            ),
            status="DISCOVERED",
        )
        result = MatchResult(decision="review", score=score, summary="partial fit.")
        repo.set_match(job_id, "NEEDS_REVIEW", score, {"result": result.model_dump()})
    ids = lambda sort: [j["job_id"] for j in client.get(f"/api/matches?sort={sort}").json()["rows"]]  # noqa: E731
    assert ids("newest") == ["903", "901", "902"]
    assert ids("score") == ids("bogus") == ["901", "902", "903"]


def test_only_skips_and_corrections_from_skip_count_toward_relearning(two_users, make_user, monkeypatch):
    """Approving what the Matcher let through teaches it little; skips and rescued skips do."""
    from jobagent.matching import learn

    _, alice, *_ = two_users
    ctx, conn = make_user("alice")
    jobs = JobsRepo(ctx, conn)
    assert learn.learn_state(ctx, conn)["new"] == 0  # counting starts from the first look
    cases = {
        "701": ("apply", "review"),  # approved a "needs your call" job: not informative
        "702": ("apply", "apply"),  # agreed with the Matcher: not informative
        "703": ("skip", "review"),  # a skip: informative
        "704": ("skip", "apply"),  # a decline of an "apply": informative
        "705": ("apply", "skip"),  # rescued a job it skipped: informative
    }
    for job_id, (decision, matcher) in cases.items():
        _seed(alice, conn, job_id, f"Job {job_id}")
        jobs.set_label(job_id, None, {"decision": decision, "matcher_decision": matcher})
    st = learn.learn_state(ctx, conn)
    assert st["informative"] == 3 and st["new"] == 3
    monkeypatch.setattr(learn, "MIN_LABELS", 0)
    assert "3 new skip" in learn.maybe_learn(ctx, conn, after=10)["skipped"]


def test_approvals_of_jobs_that_closed_are_closed_and_not_counted_as_waiting(two_users, make_user):
    """A send skipped closed jobs but left their approvals 'approved': Today said 3 waiting while nothing could go."""
    from jobagent.web.queries import today as today_summary

    _, alice, *_ = two_users
    ctx, conn = make_user("alice")
    reviews = ReviewsRepo(ctx, conn)
    for job_id in ("901", "902"):
        _, rid, _ = _seed(alice, conn, job_id, f"Job {job_id}")
        reviews.approve(rid, expiry_days=7)
    conn.execute("UPDATE jobs SET status = 'SKIPPED' WHERE job_id = '902'")  # the send found it closed
    conn.commit()
    assert today_summary(ctx, conn)["approved"] == 1  # only what a send can still use
    assert reviews.expire_old() == []
    assert [r["job_id"] for r in reviews.list("approved")] == ["901"]
    closed = reviews.list("closed")
    assert [r["job_id"] for r in closed] == ["902"] and "no longer" in closed[0]["note"]


def test_reviews_scoring_above_70_with_nothing_to_check_are_approved_without_you(two_users, make_user):
    _, alice, *_ = two_users
    ctx, conn = make_user("alice")
    ctx.app.apply.auto_approve_above = 70  # new installs start with 0 (off)
    reviews = ReviewsRepo(ctx, conn)
    rids = {}
    for job_id, score, flagged in (("801", 75, False), ("802", 75, True), ("803", 70, False), ("804", 92, False)):
        _, old, _ = _seed(alice, conn, job_id, f"Job {job_id}")
        conn.execute("UPDATE jobs SET match_score = ? WHERE job_id = ?", (score, job_id))
        conn.execute("UPDATE reviews SET status = 'superseded' WHERE id = ?", (old,))
        conn.commit()
        state = {"job_id": job_id, "job": {"title": "t", "company": "Acme", "url": "u"}, "answers": []}
        packet = build_packet(
            state,
            resume=None,
            tailored=False,
            needs_review=["Why us?: written by the model"] if flagged else [],
            screenshot=None,
        )
        rids[job_id] = reviews.create(job_id, None, packet)
    assert sorted(reviews.auto_approve()) == ["801", "804"]
    status = {j: reviews.get(r)["status"] for j, r in rids.items()}
    assert status == {"801": "approved", "802": "pending", "803": "pending", "804": "approved"}
    assert ApplyRepo(ctx, conn).status("801") == "APPROVED"
    assert "approved automatically: score 75" in reviews.get(rids["801"])["note"]
    assert reviews.auto_approve() == []  # nothing left that qualifies

    ctx.app.apply.auto_approve_above = 0  # off: everything waits for you
    _, rid, _ = _seed(alice, conn, "805", "Job 805")
    conn.execute("UPDATE jobs SET match_score = 99 WHERE job_id = '805'")
    conn.commit()
    assert reviews.auto_approve() == []


def test_questions_show_job_scores_and_each_job_can_be_decided_alone(two_users, make_user):
    from jobagent.web import actions

    _client, alice, *_ = two_users
    _, conn = make_user("alice")
    repo = ApplyRepo(alice, conn)
    for job_id, score in (("111", 82), ("333", 55), ("555", 64)):
        if job_id != "111":
            _seed(alice, conn, job_id, f"Job {job_id}")
        conn.execute(
            "UPDATE jobs SET status = 'WAITING_FOR_USER', match_score = ? WHERE user_id = 'alice' AND job_id = ?",
            (score, job_id),
        )
    conn.commit()
    sponsor = {"label": "Do you need visa sponsorship?", "type": "radio", "options": ["Yes", "No"]}
    repo.park("333", sponsor, None)
    repo.park("111", sponsor, None)
    repo.park("111", {"label": "Clearance level?", "type": "text", "options": []}, None)
    repo.park("555", {"label": "Years of Rust?", "type": "number", "options": []}, None)

    groups = actions.pending_questions(alice, conn)
    assert [g["best_score"] for g in groups] == [82, 82, 64]  # best job score first
    visa = next(g for g in groups if g["question"].startswith("Do you need"))
    assert [(j["job_id"], j["score"]) for j in visa["jobs"]] == [("111", 82), ("333", 55)]
    assert next(j for j in visa["jobs"] if j["job_id"] == "111")["other_questions"] == 1

    jobs = actions.waiting_jobs(alice, conn)
    assert [(j["job_id"], j["score"], len(j["questions"])) for j in jobs] == [
        ("111", 82, 2),
        ("555", 64, 1),
        ("333", 55, 1),
    ]
    assert "description" not in jobs[0]

    actions.give_up_job(alice, conn, "333")  # only the weak job: 111 still waits on the same question
    assert repo.status("333") == "ABANDONED" and repo.status("111") == "WAITING_FOR_USER"
    assert {r["job_id"] for r in repo.pending()} == {"111", "555"}
    actions.undecide_job(alice, conn, "555")
    assert repo.status("555") == "NEEDS_REVIEW" and {r["job_id"] for r in repo.pending()} == {"111"}
    try:
        actions.give_up_job(alice, conn, "555")
        raise AssertionError("expected KeyError")
    except KeyError:
        pass


def test_every_theme_in_the_list_has_its_colours_in_the_stylesheet():
    import re

    ui = Path(__file__).resolve().parents[1] / "web-ui" / "src"
    ids = re.findall(r'\bid: "([a-z-]+)",\s+name:', (ui / "lib" / "prefs.ts").read_text(encoding="utf-8"))
    css = (ui / "styles.css").read_text(encoding="utf-8")
    assert len(ids) == len(set(ids)) >= 15
    for theme in ids:
        assert f'[data-theme="{theme}"]' in css, theme
    dark = re.search(r"@custom-variant dark \((.*?)\);", css).group(1)
    assert '"rose-pine-dawn"' not in dark and '"dracula"' in dark  # light themes stay out of Tailwind's dark:
