"""Two users on one machine must never see or change each other's data (design §9.2)."""

from __future__ import annotations

import json
import sqlite3

import pytest

from jobagent.core.ids import thread_id
from jobagent.llm.embeddings import HashEmbedder
from jobagent.memory.db import USER_TABLES
from jobagent.memory.repos import ExamplesRepo, ProgramsRepo, RunsRepo, SqliteVectorStore, UsersRepo


def _seed(ctx, conn, tag: str) -> str:
    ExamplesRepo(ctx, conn).add("toy_question_category", {"question": f"{tag} q"}, {"category": "preference"}, "seed")
    run_id = RunsRepo(ctx, conn).start("test")
    path = ctx.paths.compiled / "toy_question_category" / "m" / "v1.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    ProgramsRepo(ctx, conn).add(
        module="toy_question_category",
        model="p/m",
        version=1,
        path=path,
        optimizer="labeled_fewshot",
        dev_score=1,
        baseline_dev_score=0,
        cost_usd=0,
        activate=True,
    )
    emb = HashEmbedder(16)
    SqliteVectorStore(ctx, conn).upsert(
        "answers", f"{tag}-key", emb.embed([f"{tag} answer"])[0], emb.model, {"tag": tag}
    )
    from jobagent.workflow.agent_loop import Decision, DecisionsRepo, Observation

    DecisionsRepo(ctx, conn).add(Observation("t", "2026-12-15", 30, 0, 0.0, 3.0), Decision("idle", tag))
    return run_id


def test_reads_are_scoped(make_user) -> None:
    a, conn = make_user("alice")
    b, _ = make_user("bob")
    run_a = _seed(a, conn, "alice")
    _seed(b, conn, "bob")

    assert [r.inputs["question"] for r in ExamplesRepo(b, conn).list("toy_question_category")] == ["bob q"]
    assert RunsRepo(b, conn).get(run_a) is None
    assert {p.user_id for p in ProgramsRepo(b, conn).list()} == {"bob"}
    assert ProgramsRepo(b, conn).active("toy_question_category", "p/m").user_id == "bob"
    hits = SqliteVectorStore(b, conn).search("answers", HashEmbedder(16).embed(["alice answer"])[0], "hash/16")
    assert [h.payload["tag"] for h in hits] == ["bob"]


def test_cannot_activate_other_users_program(make_user) -> None:
    a, conn = make_user("alice")
    b, _ = make_user("bob")
    _seed(a, conn, "alice")
    alice_prog = ProgramsRepo(a, conn).list()[0]
    with pytest.raises(KeyError):
        ProgramsRepo(b, conn).activate(alice_prog.id)


def test_user_files_are_separate(make_user) -> None:
    a, _ = make_user("alice")
    b, _ = make_user("bob")
    assert a.paths.root != b.paths.root
    assert a.paths.root.parent == b.paths.root.parent
    assert a.paths.preferences.is_file() and b.paths.preferences.is_file()


def test_shared_program_is_fallback_and_user_program_wins(make_user) -> None:
    a, conn = make_user("alice")
    b, _ = make_user("bob")
    with conn:
        conn.execute(
            "INSERT INTO programs(id, scope, user_id, module, model, version, path, optimizer, dev_score, "
            "baseline_dev_score, active) VALUES ('s1','shared',NULL,'toy_question_category','p/m',1,'x','base',.5,.4,1)"
        )
    assert ProgramsRepo(b, conn).active("toy_question_category", "p/m").scope == "shared"
    _seed(a, conn, "alice")
    assert ProgramsRepo(a, conn).active("toy_question_category", "p/m").scope == "user"
    assert ProgramsRepo(b, conn).active("toy_question_category", "p/m").scope == "shared"


def test_shared_program_cannot_have_a_user(make_user) -> None:
    _, conn = make_user("alice")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO programs(id, scope, user_id, module, model, version, path, optimizer, dev_score, "
            "baseline_dev_score) VALUES ('x','shared','alice','m','p/m',1,'x','o',0,0)"
        )


def test_delete_removes_only_that_user(make_user) -> None:
    a, conn = make_user("alice")
    b, _ = make_user("bob")
    _seed(a, conn, "alice")
    _seed(b, conn, "bob")
    cp = sqlite3.connect(a.data_dir / "checkpoints.db")
    cp.execute("CREATE TABLE checkpoints (thread_id TEXT, v TEXT)")
    cp.execute("CREATE TABLE writes (thread_id TEXT, v TEXT)")
    for uid in ("alice", "bob", "alice_x"):
        cp.execute("INSERT INTO checkpoints VALUES (?, '')", (thread_id(uid, "r", "j"),))
        cp.execute("INSERT INTO writes VALUES (?, '')", (thread_id(uid, "r", "j"),))
    cp.commit()
    cp.close()

    counts = UsersRepo(conn).delete(a)
    assert counts["examples"] == 1 and counts["checkpoint_rows"] == 2

    for table in USER_TABLES:
        assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id='alice'").fetchone()[0] == 0
        if table not in ("jobs", "applications", "answers", "pending_questions", "reviews"):
            assert conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id='bob'").fetchone()[0] >= 1
    assert not a.paths.root.exists() and b.paths.root.exists()
    cp = sqlite3.connect(a.data_dir / "checkpoints.db")
    remaining = {r[0] for r in cp.execute("SELECT thread_id FROM checkpoints")}
    cp.close()
    assert remaining == {"bob:r:j", "alice_x:r:j"}  # 'alice_x' is a different user; '_' is not a wildcard
    assert UsersRepo(conn).list() == ["bob"]


def test_export_contains_only_that_user(make_user, tmp_path) -> None:
    a, conn = make_user("alice")
    b, _ = make_user("bob")
    _seed(a, conn, "alice")
    _seed(b, conn, "bob")
    out = UsersRepo(conn).export(a, tmp_path / "export")
    rows = json.loads((out / "rows.json").read_text(encoding="utf-8"))
    assert rows["users"][0]["user_id"] == "alice"
    for table in USER_TABLES:
        assert all(r["user_id"] == "alice" for r in rows[table])
    assert (out / "files" / "preferences.yaml").is_file()
