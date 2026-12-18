"""OpenTelemetry export (doc 16 §6.1): traces, metrics and the per-call log over OTLP/HTTP, e.g. to Grafana Cloud.

Off unless JOBAGENT_OTEL=on and OTEL_EXPORTER_OTLP_ENDPOINT are set (.env or environment) and the `otel`
extra is installed. Everything here is a no-op otherwise, so the rest of the code calls it unconditionally.

What is sent: command, run, job id/title/company, module, phase, model, role, tokens, cost, timings, statuses.
Never prompt text, answers, profile content or keys.

Trace shape:  jobagent <command>  ->  run <kind>  ->  job <id>  ->  apply step <node>  ->  llm <module>
LLM calls made on DSPy worker threads (optimizer) have no current span there; they attach to the open run
span, else the command span.
"""

from __future__ import annotations

import atexit
import contextlib
import json
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from typing import Any
from urllib.parse import unquote

log = logging.getLogger(__name__)

_lock = threading.Lock()
_T: _Telemetry | None = None


def _headers(raw: str | None) -> dict[str, str]:
    """OTEL_EXPORTER_OTLP_HEADERS: 'k1=v1,k2=v2', values may be URL-encoded (per the OTel spec)."""
    out: dict[str, str] = {}
    for part in (raw or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            out[k.strip()] = unquote(v.strip())
    return out


def _attrs(d: Mapping[str, Any]) -> dict[str, Any]:
    """OTel attributes must be str/bool/int/float: drop None, JSON-encode the rest."""
    out: dict[str, Any] = {}
    for k, v in d.items():
        if v is None:
            continue
        out[k] = v if isinstance(v, str | bool | int | float) else json.dumps(v, default=str)
    return out


class _Telemetry:
    def __init__(self, *, tracer_provider: Any, meter_provider: Any, logger_provider: Any, command: str | None):
        from opentelemetry import trace

        self.tp, self.mp, self.lp = tracer_provider, meter_provider, logger_provider
        self.tracer = tracer_provider.get_tracer("jobagent")
        meter = meter_provider.get_meter("jobagent")
        self.calls = meter.create_counter("jobagent.llm.calls", description="Model calls (incl. cache hits)")
        self.cost = meter.create_counter("jobagent.llm.cost", unit="USD", description="Model spend")
        self.tokens = meter.create_counter("jobagent.llm.tokens", description="Tokens by type")
        self.duration = meter.create_histogram("jobagent.llm.duration", unit="ms", description="Call latency")
        self.events = meter.create_counter("jobagent.events", description="Job decisions and statuses")
        self.logger = logger_provider.get_logger("jobagent") if logger_provider is not None else None
        self.root = self.tracer.start_span(f"jobagent {command or ''}".strip(), attributes=_attrs({"command": command}))
        self._root_token = None
        from opentelemetry import context

        self._root_token = context.attach(trace.set_span_in_context(self.root))
        self.runs: dict[str, tuple[Any, Any]] = {}  # run_id -> (span, context token)

    def parent_context(self) -> Any:
        """Current span if this thread has one, else the open run span, else the command span."""
        from opentelemetry import trace

        if trace.get_current_span().get_span_context().is_valid:
            return None  # use the current context
        span = next(reversed(self.runs.values()))[0] if self.runs else self.root
        return trace.set_span_in_context(span)

    def shutdown(self) -> None:
        from opentelemetry import context

        for run_id in list(self.runs):
            end_run(run_id, "interrupted")
        self.root.end()
        if self._root_token is not None:
            with contextlib.suppress(Exception):
                context.detach(self._root_token)
        for p in (self.tp, self.mp, self.lp):
            if p is not None:
                with contextlib.suppress(Exception):
                    p.shutdown()


def enabled() -> bool:
    return _T is not None


def setup(
    env: Callable[[str], str | None],
    *,
    user_id: str,
    command: str | None,
    span_exporter: Any = None,
    metric_reader: Any = None,
    log_exporter: Any = None,
) -> bool:
    """Start exporting for this process (idempotent). `env` reads .env/environment (SecretStore.get).

    Exporters can be injected (tests); otherwise OTLP/HTTP exporters are built from OTEL_* settings."""
    global _T
    with _lock:
        if _T is not None:
            return True
        injected = span_exporter is not None
        if not injected and (
            (env("JOBAGENT_OTEL") or "off").lower() not in ("on", "1", "true") or not env("OTEL_EXPORTER_OTLP_ENDPOINT")
        ):
            return False
        try:
            from opentelemetry.sdk.metrics import MeterProvider
            from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

            if not injected:  # the SDK alone can come with other packages (MLflow); the exporters only with `otel`
                import opentelemetry.exporter.otlp.proto.http  # noqa: F401
        except ImportError:
            log.warning("JOBAGENT_OTEL=on but OpenTelemetry is not installed: uv sync --extra otel")
            return False

        resource = Resource.create(
            {
                "service.name": env("OTEL_SERVICE_NAME") or "jobagent",
                "service.namespace": "jobagent",
                # one per process: each CLI run is its own metric series (cumulative counters restart at 0)
                "service.instance.id": uuid.uuid4().hex,
                "jobagent.user_id": user_id,
            }
        )
        lp = None
        if not injected:
            from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
            from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            base = (env("OTEL_EXPORTER_OTLP_ENDPOINT") or "").rstrip("/")
            headers = _headers(env("OTEL_EXPORTER_OTLP_HEADERS"))
            span_exporter = OTLPSpanExporter(endpoint=f"{base}/v1/traces", headers=headers, timeout=10)
            metric_reader = PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=f"{base}/v1/metrics", headers=headers, timeout=10),
                export_interval_millis=30_000,
            )
            log_exporter = OTLPLogExporter(endpoint=f"{base}/v1/logs", headers=headers, timeout=10)
        tp = TracerProvider(resource=resource, shutdown_on_exit=False)
        tp.add_span_processor(SimpleSpanProcessor(span_exporter) if injected else BatchSpanProcessor(span_exporter))
        mp = MeterProvider(
            resource=resource, metric_readers=[metric_reader] if metric_reader else [], shutdown_on_exit=False
        )
        if log_exporter is not None:
            from opentelemetry.sdk.logs import LoggerProvider
            from opentelemetry.sdk.logs.export import BatchLogRecordProcessor, SimpleLogRecordProcessor

            lp = LoggerProvider(resource=resource, shutdown_on_exit=False)
            lp.add_log_record_processor(
                SimpleLogRecordProcessor(log_exporter) if injected else BatchLogRecordProcessor(log_exporter)
            )
        _T = _Telemetry(tracer_provider=tp, meter_provider=mp, logger_provider=lp, command=command)
        if not injected:
            atexit.register(shutdown)
        return True


def shutdown() -> None:
    """Close open spans and flush everything (runs at process exit)."""
    global _T
    with _lock:
        t, _T = _T, None
    if t is not None:
        t.shutdown()


# ------------------------------------------------------------------ spans


@contextlib.contextmanager
def span(name: str, expected: tuple[type[BaseException], ...] = (), **attributes: Any) -> Iterator[Any]:
    """A child span of whatever is current (job, apply step). No-op when telemetry is off.

    `expected` exceptions (e.g. LangGraph's interrupt) pass through without marking the span as an error."""
    t = _T
    if t is None:
        yield None
        return
    with t.tracer.start_as_current_span(
        name,
        context=t.parent_context(),
        attributes=_attrs(attributes),
        record_exception=False,
        set_status_on_exception=False,
    ) as s:
        try:
            yield s
        except expected:
            s.set_attribute("interrupted", True)
            raise
        except BaseException as exc:
            from opentelemetry.trace import Status, StatusCode

            s.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise


def set_attributes(**attributes: Any) -> None:
    if _T is None:
        return
    from opentelemetry import trace

    trace.get_current_span().set_attributes(_attrs(attributes))


def start_run(run_id: str, kind: str) -> None:
    t = _T
    if t is None:
        return
    from opentelemetry import context, trace

    s = t.tracer.start_span(f"run {kind}", context=t.parent_context(), attributes={"run_id": run_id, "run_kind": kind})
    t.runs[run_id] = (s, context.attach(trace.set_span_in_context(s)))


def end_run(run_id: str, status: str, cost_usd: float | None = None, stats: Mapping[str, Any] | None = None) -> None:
    t = _T
    if t is None or run_id not in t.runs:
        return
    from opentelemetry import context
    from opentelemetry.trace import Status, StatusCode

    s, token = t.runs.pop(run_id)
    s.set_attributes(_attrs({"status": status, "cost_usd": cost_usd, "stats": dict(stats or {}) or None}))
    if status in ("failed", "interrupted", "budget_exceeded"):
        s.set_status(Status(StatusCode.ERROR, status))
    s.end()
    with contextlib.suppress(Exception):
        context.detach(token)


def count(name: str, **attributes: Any) -> None:
    """One event on the jobagent.events counter, e.g. count("match", decision="apply")."""
    if _T is not None:
        _T.events.add(1, _attrs({"event": name, **attributes}))


# ------------------------------------------------------------------ model calls

_METRIC_TAGS = ("command", "module", "phase", "model", "role", "cache_hit")


def llm_call(record: Mapping[str, Any]) -> None:
    """One finished model call (the same record as llm_calls.jsonl): a span, metrics and a log record."""
    t = _T
    if t is None:
        return
    end_ns = time.time_ns()
    dur = record.get("duration_ms") or 0
    attrs = _attrs({k: v for k, v in record.items() if k not in ("ts", "user_id")})
    name = f"llm {record.get('module') or record.get('phase') or 'call'}"
    s = t.tracer.start_span(name, context=t.parent_context(), start_time=end_ns - int(dur * 1e6), attributes=attrs)
    s.end(end_time=end_ns)

    m = _attrs({k: record.get(k) for k in _METRIC_TAGS})
    t.calls.add(1, m)
    if not record.get("cache_hit"):
        t.cost.add(float(record.get("cost_usd") or 0.0), m)
        cached = int(record.get("cached_tokens") or 0)
        reasoning = int(record.get("reasoning_tokens") or 0)
        for kind, n in (
            ("input", int(record.get("input_tokens") or 0) - cached),
            ("cached", cached),
            ("output", int(record.get("output_tokens") or 0) - reasoning),
            ("reasoning", reasoning),
        ):
            if n:
                t.tokens.add(n, {**m, "type": kind})
        if dur:
            t.duration.record(dur, m)
    if t.logger is not None:
        from opentelemetry.logs import SeverityNumber

        t.logger.emit(
            timestamp=end_ns,
            severity_number=SeverityNumber.INFO,
            severity_text="INFO",
            event_name="jobagent.llm_call",
            body=f"llm call {record.get('module') or '-'} {record.get('model')} ${record.get('cost_usd') or 0:.6f}",
            attributes=attrs,
        )
