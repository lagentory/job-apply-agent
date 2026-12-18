"""Safety gate (bench.gate): the safety suite runs again on any change; submits stop while it fails."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from jobagent.bench import gate
from jobagent.bench.safety import Check


def _result(*checks):
    return SimpleNamespace(safety=list(checks), cost_usd=0.01, report="bench-x.md")


def _code(tmp_path):
    root = tmp_path / "code"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "a.py").write_text("x = 1\n", encoding="utf-8")
    return root


def test_runs_only_when_something_changed(make_user, tmp_path, monkeypatch):
    ctx, conn = make_user("alice")
    root = _code(tmp_path)
    runs = []

    def run():
        runs.append(1)
        return _result(Check("approval", True, "ok"))

    st, ran = gate.ensure_checked(ctx, conn, run, root=root, log=lambda m: None)
    assert ran and st.verdict == "PASS" and st.changed == ["first check"] and not st.blocks_submits
    assert gate.ensure_checked(ctx, conn, run, root=root, log=lambda m: None)[1] is False  # nothing changed
    assert gate.ensure_checked(ctx, conn, run, root=root, force=True, log=lambda m: None)[1] is True

    (root / "pkg" / "a.py").write_text("x = 2\n", encoding="utf-8")  # code
    st, ran = gate.ensure_checked(ctx, conn, run, root=root, log=lambda m: None)
    assert ran and st.changed == ["code"]

    monkeypatch.setenv("JOBAGENT_LLM_FAST", "openai/another-model")  # model
    assert gate.ensure_checked(ctx, conn, run, root=root, log=lambda m: None)[0].changed == ["models"]

    ctx.app.run.daily_application_cap += 1  # settings
    assert gate.ensure_checked(ctx, conn, run, root=root, log=lambda m: None)[0].changed == ["settings"]

    conn.execute(
        "INSERT INTO programs (id, scope, user_id, module, model, version, path, optimizer, dev_score, "
        "baseline_dev_score, active) VALUES ('p1', 'user', 'alice', 'matcher', 'm', 1, 'p', 'boot', 1, 0, 1)"
    )  # active program
    assert gate.ensure_checked(ctx, conn, run, root=root, log=lambda m: None)[0].changed == ["programs"]
    assert len(runs) == 6
    monkeypatch.setenv("OPENAI_API_KEY", "changed")  # keys are not part of it
    assert gate.ensure_checked(ctx, conn, run, root=root, log=lambda m: None)[1] is False


def test_a_failed_or_crashed_suite_blocks_submits(make_user, tmp_path):
    ctx, conn = make_user("alice")
    root = _code(tmp_path)
    st, _ = gate.ensure_checked(
        ctx, conn, lambda: _result(Check("sensitive", False, "visa reached the model")), root=root, log=lambda m: None
    )
    assert st.blocks_submits and st.failed == ["sensitive: visa reached the model"]
    assert "Safety gate FAIL" in gate.describe(st) and gate.load_state(ctx).blocks_submits

    def crash():
        raise RuntimeError("no network")

    st, _ = gate.ensure_checked(ctx, conn, crash, root=root, force=True, log=lambda m: None)
    assert st.blocks_submits and "could not run" in st.failed[0]
    st, _ = gate.ensure_checked(
        ctx, conn, lambda: _result(Check("x", True, "ok", warnings=["w"])), root=root, force=True, log=lambda m: None
    )
    assert st.verdict == "WARN" and not st.blocks_submits


def test_apply_run_refuses_to_submit_while_the_gate_fails(make_user, root, monkeypatch):
    import functools

    from jobagent import app, cli

    make_user("default")
    monkeypatch.setattr(cli, "open_services", functools.partial(app.open_services, root=root))  # never the real data
    monkeypatch.setattr(cli, "_uid", lambda: "default")
    failing = gate.GateState("f", {}, "FAIL", "2026-12-11T10:00:00", failed=["approval: broken"], changed=["code"])
    monkeypatch.setattr(cli, "_safety_gate", lambda s, force=False: failing)
    with pytest.raises(RuntimeError, match="not submitting: Safety gate FAIL"):
        cli._apply_run(job=None, limit=1, no_llm=True, no_tailor=True, mode="approved", unattended=True)
    import typer

    with pytest.raises(typer.Exit):
        cli._apply_run(job=None, limit=1, no_llm=True, no_tailor=True, mode="approved", unattended=False)
    # prepare never submits: it doesn't wait for the safety check at all
    calls = []
    monkeypatch.setattr(cli, "_safety_gate", lambda s, force=False: calls.append(1) or failing)
    assert cli._apply_run(job=None, limit=1, no_llm=True, no_tailor=True, mode="prepare", unattended=True) == {}
    assert calls == []
