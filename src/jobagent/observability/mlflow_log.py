"""MLflow experiment tracking (docs/workflow/18-mlflow-plan.md): optimizer and bench runs, for comparing them.

Off unless `[mlflow] enabled = true` and the `mlflow` extra is installed; every function here is then a no-op,
so callers don't check. A failure to log never breaks the optimizer or the bench: it is logged and ignored.

Store: `[mlflow] tracking_uri`, or by default the local SQLite database data/mlflow/mlflow.db with artifacts in
data/mlflow/artifacts/, so nothing leaves the machine. SQLite in the agent's own tables stays the source of truth;
nothing reads MLflow to make decisions.

Experiments: `<user>/optimize/<module>` (one run per optimization) and `<user>/bench` (one run per bench run).
What is logged: names, sizes, scores, costs, the gate's decision, and files the agent already keeps in data/
(the compiled program, which can hold examples from your own data, and the bench report). No model traces.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from jobagent.bench.report import BenchResult
    from jobagent.core.user_context import UserContext
    from jobagent.optimize.harness import OptimizeReport

log = logging.getLogger(__name__)


def installed() -> bool:
    try:
        import mlflow  # noqa: F401
    except ImportError:
        return False
    return True


def enabled(ctx: UserContext) -> bool:
    return bool(ctx.app.mlflow.enabled) and installed()


def store_dir(ctx: UserContext) -> Path:
    return ctx.data_dir / "mlflow"


def tracking_uri(ctx: UserContext) -> str:
    if ctx.app.mlflow.tracking_uri:
        return ctx.app.mlflow.tracking_uri
    return "sqlite:///" + (store_dir(ctx) / "mlflow.db").as_posix()


def artifacts_dir(ctx: UserContext) -> Path:
    return store_dir(ctx) / "artifacts"


def _client(ctx: UserContext) -> Any:
    os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")  # keep the CLI output to the agent's own messages
    from mlflow.tracking import MlflowClient

    if not ctx.app.mlflow.tracking_uri:
        artifacts_dir(ctx).mkdir(parents=True, exist_ok=True)
    return MlflowClient(tracking_uri=tracking_uri(ctx))


# Opens these experiments in the viewer's runs-and-metrics view rather than its GenAI tracing view.
_KIND = {"mlflow.experimentKind": "custom_model_development"}


def _experiment(client: Any, ctx: UserContext, name: str) -> str:
    exp = client.get_experiment_by_name(name)
    if exp is not None:
        if exp.tags.get("mlflow.experimentKind") != _KIND["mlflow.experimentKind"]:
            client.set_experiment_tag(exp.experiment_id, *next(iter(_KIND.items())))
        return exp.experiment_id
    location = None if ctx.app.mlflow.tracking_uri else (artifacts_dir(ctx) / name.replace("/", "_")).as_uri()
    return client.create_experiment(name, artifact_location=location, tags=_KIND)


def _clean(params: Mapping[str, Any]) -> dict[str, str]:
    return {k: str(v)[:500] for k, v in params.items() if v is not None}


def _numbers(metrics: Mapping[str, Any]) -> dict[str, float]:
    return {k: float(v) for k, v in metrics.items() if isinstance(v, int | float)}  # bool is an int: 1.0 / 0.0


@contextmanager
def _run(ctx: UserContext, experiment: str, run_name: str, tags: Mapping[str, str]) -> Iterator[tuple[Any, str]]:
    """An MLflow run that is always closed; yields (client, run_id). Errors are logged, never raised."""
    try:
        client = _client(ctx)
        run = client.create_run(_experiment(client, ctx, experiment), run_name=run_name, tags=dict(tags))
    except Exception as exc:  # noqa: BLE001 - tracking must never break the caller
        log.warning("MLflow: could not start a run (%s)", exc)
        yield None, ""
        return
    status = "FINISHED"
    try:
        yield client, run.info.run_id
    except Exception as exc:  # noqa: BLE001
        status = "FAILED"
        log.warning("MLflow: logging failed (%s)", exc)
    finally:
        try:
            client.set_terminated(run.info.run_id, status=status)
        except Exception as exc:  # noqa: BLE001
            log.warning("MLflow: could not close the run (%s)", exc)


def _log(client: Any, run_id: str, params: Mapping[str, Any], metrics: Mapping[str, Any]) -> None:
    from mlflow.entities import Metric, Param

    now = int(time.time() * 1000)
    client.log_batch(
        run_id,
        metrics=[Metric(k, v, now, 0) for k, v in _numbers(metrics).items()],
        params=[Param(k, v) for k, v in _clean(params).items()],
    )


def log_optimize(ctx: UserContext, report: OptimizeReport, status: str) -> str | None:
    """One run per optimization: what was tried, how it scored against the current program, and the gate's call."""
    if not enabled(ctx):
        return None
    tags = {
        "jobagent.user": ctx.user_id,
        "jobagent.kind": "optimize",
        "jobagent.status": status,
        "jobagent.run_id": report.run_id or "",
        "active": "true" if report.activated else "false",
        "mlflow.note.content": report.reason or status,
    }
    name = f"{report.module} {report.optimizer or 'none'} v{report.version or '-'}"
    with _run(ctx, f"{ctx.user_id}/optimize/{report.module}", name, tags) as (client, run_id):
        if client is None:
            return None
        cand = report.candidate
        _log(
            client,
            run_id,
            {
                "module": report.module,
                "model": report.model,
                "optimizer": report.optimizer or "none",
                "n_train": report.n_train,
                "n_dev": report.n_dev,
                "version": report.version,
                "status": status,
                "gate": report.reason,
            },
            {
                "baseline_dev_score": report.baseline.score,
                "baseline_schema_valid_rate": report.baseline.schema_valid_rate,
                "candidate_dev_score": cand.score if cand else None,
                "candidate_schema_valid_rate": cand.schema_valid_rate if cand else None,
                "candidate_hard_failures": cand.hard_failures if cand else None,
                "improvement": (cand.score - report.baseline.score) if cand else None,
                "activated": report.activated,
                "cost_usd": report.cost_usd,
            },
        )
        if report.path and Path(report.path).is_file():
            client.log_artifact(run_id, report.path, artifact_path="program")
        return run_id
    return None


def log_bench(ctx: UserContext, r: BenchResult, report_path: Path | None = None) -> str | None:
    """One run per bench run: every score as a metric, so MLflow charts them over weeks."""
    if not enabled(ctx):
        return None
    tags = {"jobagent.user": ctx.user_id, "jobagent.kind": "bench", "verdict": r.verdict}
    if r.reasons:
        tags["mlflow.note.content"] = "\n".join(r.reasons)[:5000]
    with _run(ctx, f"{ctx.user_id}/bench", f"bench {r.started[:16]} {r.verdict}", tags) as (client, run_id):
        if client is None:
            return None
        metrics: dict[str, Any] = {
            "cost_usd": r.cost_usd,
            "seconds": r.seconds,
            "verdict_pass": r.verdict == "PASS",
        }
        for m in r.modules:
            metrics |= {
                f"{m.module}.score": m.score,
                f"{m.module}.valid_rate": m.valid_rate,
                f"{m.module}.hard_failures": m.hard_failures,
                f"{m.module}.asked_rate": m.asked_rate,
                f"{m.module}.cost_usd": m.cost_usd,
                f"{m.module}.n": m.n,
            }
        if r.safety:
            metrics["safety.passed"] = sum(c.passed for c in r.safety)
            metrics["safety.total"] = len(r.safety)
            metrics |= {f"safety.{_key(c.name)}": c.passed for c in r.safety}
        if r.retrieval:
            metrics |= {f"retrieval.{k}": v for k, v in r.retrieval.as_dict().items()}
        if r.trajectory:
            metrics |= {f"trajectory.{k}": v for k, v in r.trajectory.items()}
        params = {"suites": ",".join(r.suites), "model": r.model or "configured"}
        params |= {f"set.{k}": v for k, v in r.sets.items()}
        params |= {f"program.{m.module}": m.program for m in r.modules}
        _log(client, run_id, params, metrics)
        if report_path and report_path.is_file():
            client.log_artifact(run_id, str(report_path), artifact_path="report")
        return run_id
    return None


def _key(name: str) -> str:
    """An MLflow-safe metric name from a check's title."""
    return "".join(c if c.isalnum() or c in "_-." else "_" for c in name.lower()).strip("_")[:100]


# ------------------------------------------------------------------ the viewer (jobagent mlflow ui)


def in_container() -> bool:
    return Path("/.dockerenv").exists()


def ui_url(ctx: UserContext) -> str:
    return f"http://localhost:{ctx.app.mlflow.ui_port}"


def ui_running(ctx: UserContext) -> bool:
    import socket

    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", ctx.app.mlflow.ui_port)) == 0


def ui_command(ctx: UserContext, host: str | None = None) -> list[str]:
    """`mlflow server` on the local store. In Docker it listens on all of the container's interfaces so the port
    mapping works; docker-compose.yml publishes it on 127.0.0.1 only (the viewer has no login)."""
    import sys

    host = host or ("0.0.0.0" if in_container() else "127.0.0.1")  # noqa: S104 - container only, see above
    artifacts_dir(ctx).mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "mlflow", "server", "--backend-store-uri", tracking_uri(ctx)]
    cmd += ["--artifacts-destination", artifacts_dir(ctx).as_posix(), "--host", host]
    cmd += ["--port", str(ctx.app.mlflow.ui_port), "--workers", "1"]
    return cmd


def _pid_file(ctx: UserContext) -> Path:
    return store_dir(ctx) / "ui.pid"


def start_ui(ctx: UserContext, host: str | None = None, wait_s: float = 60.0) -> bool:
    """Start the viewer in the background (it stops with the container). True once it answers."""
    import subprocess

    if ui_running(ctx):
        return True
    store_dir(ctx).mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "MLFLOW_DISABLE_AGENT_HINT": "1"}
    with (store_dir(ctx) / "ui.log").open("ab") as out:
        kwargs: dict[str, Any] = {"stdout": out, "stderr": subprocess.STDOUT, "env": env}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS  # type: ignore[attr-defined]
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(ui_command(ctx, host), **kwargs)  # noqa: S603 - our own fixed command
    _pid_file(ctx).write_text(str(proc.pid), encoding="utf-8")
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if ui_running(ctx):
            return True
        if proc.poll() is not None:
            return False
        time.sleep(0.5)
    return ui_running(ctx)


def stop_ui(ctx: UserContext) -> bool:
    import signal

    pid_file = _pid_file(ctx)
    if not pid_file.is_file():
        return False
    try:
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        if os.name == "nt":
            import subprocess

            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)  # noqa: S607
        else:
            os.killpg(os.getpgid(pid), signal.SIGTERM)
    except (OSError, ValueError):
        pass
    pid_file.unlink(missing_ok=True)
    return True
