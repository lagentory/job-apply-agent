"""OpenTelemetry export: off by default; when on, traces/metrics/logs carry tags, tokens and cost, never text."""

from __future__ import annotations

import pytest

pytest.importorskip("opentelemetry.sdk", reason="needs the otel extra: uv sync --extra otel")

from langgraph.errors import GraphInterrupt  # noqa: E402
from opentelemetry.sdk.logs.export import InMemoryLogRecordExporter  # noqa: E402
from opentelemetry.sdk.metrics.export import InMemoryMetricReader  # noqa: E402
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter  # noqa: E402

from jobagent.llm.usage import CallLog, MeteredLM, call_tags  # noqa: E402
from jobagent.memory.repos import RunsRepo  # noqa: E402
from jobagent.observability import telemetry  # noqa: E402
from tests.test_observability import _entry  # noqa: E402


@pytest.fixture
def otel():
    spans, metrics, logs = InMemorySpanExporter(), InMemoryMetricReader(), InMemoryLogRecordExporter()
    assert telemetry.setup(
        lambda k: None, user_id="alice", command="match", span_exporter=spans, metric_reader=metrics, log_exporter=logs
    )
    yield spans, metrics, logs
    telemetry.shutdown()


def test_off_unless_switched_on():
    env = {"OTEL_EXPORTER_OTLP_ENDPOINT": "https://example.invalid/otlp"}
    assert not telemetry.setup(env.get, user_id="alice", command="x")  # JOBAGENT_OTEL not set
    assert not telemetry.setup({"JOBAGENT_OTEL": "on"}.get, user_id="alice", command="x")  # no endpoint
    assert not telemetry.enabled()
    with telemetry.span("nothing") as s:  # every hook is a no-op
        assert s is None
    telemetry.llm_call({"cost_usd": 1.0})
    telemetry.start_run("r", "match")
    telemetry.end_run("r", "done")


def test_headers_are_parsed_and_url_decoded():
    assert telemetry._headers("Authorization=Basic%20abc=,X-Scope=1") == {"Authorization": "Basic abc=", "X-Scope": "1"}


def test_trace_tree_metrics_and_logs_without_text(otel, make_user, tmp_path):
    spans, metrics, logs = otel
    ctx, conn = make_user("alice")
    lm = MeteredLM("openai/gpt-6-luna", call_log=CallLog(tmp_path / "c.jsonl", "alice"), role="judge")
    runs = RunsRepo(ctx, conn)
    run_id = runs.start("match")
    with telemetry.span("job", job_id="42", title="Architect", company="Acme"), call_tags(module="matcher"):
        lm.update_history(_entry(model="openai/gpt-6-luna", cost=0.001))
        telemetry.set_attributes(decision="apply")
        telemetry.count("match", decision="apply")
    with pytest.raises(GraphInterrupt), telemetry.span("apply step ask_user", expected=(GraphInterrupt,)):
        raise GraphInterrupt()
    runs.finish(run_id, "done", 0.001, {"jobs": 1})
    telemetry.shutdown()

    by_name = {s.name: s for s in spans.get_finished_spans()}
    root, run, job, call = by_name["jobagent match"], by_name["run match"], by_name["job"], by_name["llm matcher"]
    assert run.parent.span_id == root.context.span_id
    assert job.parent.span_id == run.context.span_id and call.parent.span_id == job.context.span_id
    assert job.attributes["decision"] == "apply" and run.attributes["status"] == "done"
    assert call.attributes["model"] == "openai/gpt-6-luna" and call.attributes["reasoning_tokens"] == 150
    assert call.attributes["run_id"] == run_id and call.attributes["module"] == "matcher"
    step = by_name["apply step ask_user"]
    assert step.attributes["interrupted"] and step.status.is_ok  # waiting for you is not an error
    assert root.resource.attributes["jobagent.user_id"] == "alice"

    points = {
        m.name: m for rm in metrics.get_metrics_data().resource_metrics for sm in rm.scope_metrics for m in sm.metrics
    }
    cost = points["jobagent.llm.cost"].data.data_points[0]
    assert cost.value == pytest.approx(0.001) and cost.attributes["module"] == "matcher"
    assert "run_id" not in cost.attributes  # metrics stay low-cardinality
    tokens = {p.attributes["type"]: p.value for p in points["jobagent.llm.tokens"].data.data_points}
    assert tokens == {"input": 1000, "output": 50, "reasoning": 150}
    assert points["jobagent.events"].data.data_points[0].attributes == {"event": "match", "decision": "apply"}

    (rec,) = [r.log_record for r in logs.get_finished_logs()]
    assert rec.event_name == "jobagent.llm_call" and rec.attributes["cost_usd"] == pytest.approx(0.001)
    sent = str([s.attributes for s in by_name.values()]) + str(rec.attributes) + str(rec.body)
    assert "xxxx" not in sent and "yyyy" not in sent and "secret" not in sent  # no prompt text, no keys


def test_worker_thread_calls_attach_to_the_open_run(otel, make_user):
    from dspy.utils.parallelizer import ParallelExecutor

    spans, _, _ = otel
    ctx, conn = make_user("alice")
    lm = MeteredLM("openai/gpt-6-luna")
    runs = RunsRepo(ctx, conn)
    run_id = runs.start("optimize:matcher")
    ParallelExecutor(num_threads=3, disable_progress_bar=True).execute(
        lambda i: lm.update_history(_entry()), list(range(3))
    )
    runs.finish(run_id, "done", 0.0)
    finished = spans.get_finished_spans()
    run = next(s for s in finished if s.name == "run optimize:matcher")
    calls = [s for s in finished if s.name.startswith("llm")]
    assert len(calls) == 3 and all(c.parent.span_id == run.context.span_id for c in calls)
