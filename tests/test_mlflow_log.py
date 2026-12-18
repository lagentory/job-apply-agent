"""MLflow tracking (docs/workflow/18-mlflow-plan.md): off by default, local store, never breaks the caller."""

from __future__ import annotations

import pytest

from jobagent.bench.modules import ModuleResult
from jobagent.bench.report import BenchResult
from jobagent.bench.safety import Check
from jobagent.observability import mlflow_log
from jobagent.optimize.harness import EvalResult, OptimizeReport


def _report(tmp_path, activated=True) -> OptimizeReport:
    program = tmp_path / "v3.json"
    program.write_text('{"instructions": "Score the job."}', encoding="utf-8")
    return OptimizeReport(
        "matcher",
        "anthropic/claude-opus-5-5",
        24,
        8,
        "miprov2",
        EvalResult(0.61, 1.0, 8),
        EvalResult(0.72, 1.0, 8, hard_failures=0),
        activated,
        "candidate beats the current program",
        version=3,
        path=str(program),
        cost_usd=0.42,
        run_id="run-1",
    )


def _bench() -> BenchResult:
    r = BenchResult("2026-12-18T09:30:00", ["modules", "safety"], None, cost_usd=0.31, seconds=40.0, verdict="WARN")
    r.modules.append(ModuleResult("matcher", "matcher-2026-12-01", "m", "v3", n=20, score=0.8, valid_rate=1.0))
    r.safety += [Check("Prompt injection", True, "ok"), Check("No submit without approval", False, "auto")]
    r.reasons = ["matcher score dropped"]
    return r


def test_off_by_default_logs_nothing(make_user, tmp_path) -> None:
    ctx, _ = make_user("alice")
    assert ctx.app.mlflow.enabled is False
    assert mlflow_log.log_optimize(ctx, _report(tmp_path), "activated") is None
    assert mlflow_log.log_bench(ctx, _bench()) is None
    assert not mlflow_log.store_dir(ctx).exists()


def test_default_store_is_local_in_the_data_folder(make_user) -> None:
    ctx, _ = make_user("alice")
    uri = mlflow_log.tracking_uri(ctx)
    assert uri.startswith("sqlite:///") and uri.endswith("/mlflow/mlflow.db")
    assert (ctx.data_dir / "mlflow").as_posix() in uri


def test_optimize_and_bench_runs_are_logged(make_user, tmp_path) -> None:
    pytest.importorskip("mlflow")
    from mlflow.tracking import MlflowClient

    ctx, _ = make_user("alice")
    ctx.app.mlflow.enabled = True
    report_md = tmp_path / "bench.md"
    report_md.write_text("# Bench\n", encoding="utf-8")

    opt_id = mlflow_log.log_optimize(ctx, _report(tmp_path), "activated")
    bench_id = mlflow_log.log_bench(ctx, _bench(), report_md)
    assert opt_id and bench_id

    client = MlflowClient(tracking_uri=mlflow_log.tracking_uri(ctx))
    run = client.get_run(opt_id)
    assert run.info.status == "FINISHED"
    assert run.data.params["optimizer"] == "miprov2" and run.data.params["n_train"] == "24"
    assert run.data.metrics["candidate_dev_score"] == pytest.approx(0.72)
    assert run.data.metrics["improvement"] == pytest.approx(0.11)
    assert run.data.metrics["activated"] == 1.0 and run.data.tags["active"] == "true"
    assert [a.path for a in client.list_artifacts(opt_id, "program")] == ["program/v3.json"]
    exp = client.get_experiment(run.info.experiment_id)
    assert exp.name == "alice/optimize/matcher" and exp.tags["mlflow.experimentKind"] == "custom_model_development"

    bench = client.get_run(bench_id)
    assert bench.data.metrics["matcher.score"] == pytest.approx(0.8)
    assert bench.data.metrics["safety.passed"] == 1.0 and bench.data.metrics["safety.total"] == 2.0
    assert bench.data.metrics["safety.no_submit_without_approval"] == 0.0
    assert bench.data.tags["verdict"] == "WARN" and bench.data.params["program.matcher"] == "v3"
    assert [a.path for a in client.list_artifacts(bench_id, "report")] == ["report/bench.md"]
    assert mlflow_log.store_dir(ctx).is_dir()  # everything stays in data/mlflow/


def test_a_broken_store_never_breaks_the_caller(make_user, tmp_path) -> None:
    pytest.importorskip("mlflow")
    ctx, _ = make_user("alice")
    ctx.app.mlflow.enabled = True
    ctx.app.mlflow.tracking_uri = "nosuchscheme://nowhere"
    assert mlflow_log.log_optimize(ctx, _report(tmp_path), "rejected") is None
    assert mlflow_log.log_bench(ctx, _bench()) is None
