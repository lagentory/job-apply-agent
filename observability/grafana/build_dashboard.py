"""Generate the Grafana dashboard 'jobagent: LLM cost & tokens' (observability/grafana/jobagent-cost-tokens.json).

Panels read the per-call log events in Loki (one `jobagent.llm_call` record per model call, exact cost and
tokens) and the run spans in Tempo. Run: python observability/grafana/build_dashboard.py
Import: Grafana > Dashboards > New > Import > upload the JSON, pick your Loki and Tempo data sources.
"""

from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).with_name("jobagent-cost-tokens.json")
LOKI = {"type": "loki", "uid": "${loki}"}
TEMPO = {"type": "tempo", "uid": "${tempo}"}

# Every model call (cache hits included); filters come from the dashboard variables.
CALLS = '{service_name="$service"} | model != "" | module =~ "$module" | model =~ "$model" | command =~ "$command"'
PAID = CALLS + ' | cache_hit = "false"'


def unwrap(field: str, window: str = "$__range", by: str = "") -> str:
    group = f" by ({by})" if by else ""
    return f"sum{group} (sum_over_time({PAID} | unwrap {field} [{window}]))"


def count(window: str = "$__range", by: str = "", query: str = PAID) -> str:
    group = f" by ({by})" if by else ""
    return f"sum{group} (count_over_time({query} [{window}]))"


def target(expr: str, legend: str = "", ref: str = "A", instant: bool = False) -> dict:
    t = {"datasource": LOKI, "expr": expr, "refId": ref, "legendFormat": legend, "queryType": "range"}
    if instant:
        t["queryType"] = "instant"
    return t


_id = 0


def panel(kind: str, title: str, grid: tuple[int, int, int, int], targets: list[dict], **extra) -> dict:
    global _id
    _id += 1
    x, y, w, h = grid
    p = {
        "id": _id,
        "type": kind,
        "title": title,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "datasource": targets[0]["datasource"] if targets else LOKI,
        "targets": targets,
    }
    p.update(extra)
    return p


def stat(title: str, expr: str, grid, unit: str, decimals: int | None = None, description: str = "") -> dict:
    defaults = {
        "unit": unit,
        "color": {"mode": "thresholds"},
        "thresholds": {"mode": "absolute", "steps": [{"color": "blue", "value": None}]},
    }
    if decimals is not None:
        defaults["decimals"] = decimals
    return panel(
        "stat",
        title,
        grid,
        [target(expr, instant=True)],
        description=description,
        fieldConfig={"defaults": defaults, "overrides": []},
        options={
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "colorMode": "value",
            "graphMode": "none",
            "textMode": "value",
        },
    )


def bars_over_time(title: str, targets: list[dict], grid, unit: str, description: str = "") -> dict:
    return panel(
        "timeseries",
        title,
        grid,
        targets,
        description=description,
        interval="5m",
        fieldConfig={
            "defaults": {
                "unit": unit,
                "custom": {
                    "drawStyle": "bars",
                    "fillOpacity": 80,
                    "lineWidth": 0,
                    "stacking": {"mode": "normal", "group": "A"},
                },
            },
            "overrides": [],
        },
        options={
            "legend": {"displayMode": "table", "placement": "right", "calcs": ["sum"]},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
    )


def bar_gauge(title: str, expr: str, legend: str, grid, unit: str, decimals: int = 4) -> dict:
    return panel(
        "bargauge",
        title,
        grid,
        [target(expr, legend, instant=True)],
        fieldConfig={
            "defaults": {"unit": unit, "decimals": decimals, "min": 0, "color": {"mode": "continuous-BlYlRd"}},
            "overrides": [],
        },
        options={
            "orientation": "horizontal",
            "displayMode": "gradient",
            "showUnfilled": True,
            "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
            "minVizHeight": 16,
            "maxVizHeight": 28,
            "valueMode": "color",
            "namePlacement": "left",
        },
    )


def textbox(name: str, label: str, default: str, description: str) -> dict:
    return {
        "type": "textbox",
        "name": name,
        "label": label,
        "query": default,
        "description": description,
        "current": {"text": default, "value": default},
        "hide": 0,
    }


def build() -> dict:
    panels = [
        stat(
            "Spend",
            unwrap("cost_usd"),
            (0, 0, 4, 4),
            "currencyUSD",
            4,
            "Sum of cost_usd over model calls in the time range (cache hits cost 0).",
        ),
        stat("Model calls", count(), (4, 0, 4, 4), "short", 0, "Paid calls (DSPy cache hits excluded)."),
        stat("Cost per call", f"{unwrap('cost_usd')} / {count()}", (8, 0, 4, 4), "currencyUSD", 5),
        stat("Input tokens", unwrap("input_tokens"), (12, 0, 3, 4), "short"),
        stat(
            "Output tokens", unwrap("output_tokens"), (15, 0, 3, 4), "short", description="Includes reasoning tokens."
        ),
        stat(
            "Reasoning share of output",
            f"{unwrap('reasoning_tokens')} / {unwrap('output_tokens')}",
            (18, 0, 3, 4),
            "percentunit",
            0,
            "Hidden thinking, billed at the output rate.",
        ),
        stat(
            "Cache hits",
            count(query=CALLS + ' | cache_hit = "true"'),
            (21, 0, 3, 4),
            "short",
            0,
            "Answered from DSPy's local cache: no provider call, no cost.",
        ),
        bars_over_time(
            "Spend over time by model",
            [target(unwrap("cost_usd", "$__interval", "model"), "{{model}}")],
            (0, 4, 12, 9),
            "currencyUSD",
        ),
        bars_over_time(
            "Spend over time by module",
            [target(unwrap("cost_usd", "$__interval", "module"), "{{module}}")],
            (12, 4, 12, 9),
            "currencyUSD",
        ),
        bars_over_time(
            "Tokens over time by type",
            [
                target(
                    f"{unwrap('input_tokens', '$__interval')} - {unwrap('cached_tokens', '$__interval')}",
                    "input (fresh)",
                    "A",
                ),
                target(unwrap("cached_tokens", "$__interval"), "input (provider cache)", "B"),
                target(
                    f"{unwrap('output_tokens', '$__interval')} - {unwrap('reasoning_tokens', '$__interval')}",
                    "output (visible)",
                    "C",
                ),
                target(unwrap("reasoning_tokens", "$__interval"), "output (reasoning)", "D"),
            ],
            (0, 13, 12, 9),
            "short",
            "Fresh input is billed at the full input rate, cached input at ~10%, all output (incl. reasoning) "
            "at the output rate.",
        ),
        bars_over_time(
            "Calls over time by command",
            [target(count("$__interval", "command"), "{{command}}")],
            (12, 13, 12, 9),
            "short",
        ),
        bar_gauge("Spend by module", unwrap("cost_usd", by="module"), "{{module}}", (0, 22, 8, 9), "currencyUSD"),
        bar_gauge("Spend by command", unwrap("cost_usd", by="command"), "{{command}}", (8, 22, 8, 9), "currencyUSD"),
        bar_gauge(
            "Spend by phase (optimize / eval)",
            unwrap("cost_usd", by="phase"),
            "{{phase}}",
            (16, 22, 8, 9),
            "currencyUSD",
        ),
        bar_gauge(
            "Cost per call by model",
            f"{unwrap('cost_usd', by='model')} / {count(by='model')}",
            "{{model}}",
            (0, 31, 8, 8),
            "currencyUSD",
            5,
        ),
        bar_gauge(
            "Input tokens per call by module",
            f"{unwrap('input_tokens', by='module')} / {count(by='module')}",
            "{{module}}",
            (8, 31, 8, 8),
            "short",
            0,
        ),
        bar_gauge(
            "Retries (attempt 2) by module",
            count(by="module", query=PAID + ' | attempt = "2"'),
            "{{module}}",
            (16, 31, 8, 8),
            "short",
            0,
        ),
        panel(
            "table",
            "Recent commands (traces)",
            (0, 39, 24, 9),
            [
                {
                    "datasource": TEMPO,
                    "refId": "A",
                    "queryType": "traceql",
                    "limit": 50,
                    "tableType": "traces",
                    "query": '{resource.service.name="$service" && name=~"jobagent .*"}',
                }
            ],
            description="One trace per command. Click a trace id to see its run, jobs, apply steps and every model call with its cost.",
        ),
        panel(
            "logs",
            "Model calls (latest)",
            (0, 48, 24, 10),
            [target(CALLS, "")],
            options={
                "showTime": True,
                "wrapLogMessage": False,
                "sortOrder": "Descending",
                "enableLogDetails": True,
                "dedupStrategy": "none",
            },
        ),
    ]
    return {
        "title": "jobagent: LLM cost & tokens",
        "uid": "jobagent-llm-cost",
        "tags": ["jobagent", "llm", "cost"],
        "description": "Model spend and tokens of the LinkedIn job agent, from its per-call OpenTelemetry logs.",
        "timezone": "browser",
        "editable": True,
        "schemaVersion": 39,
        "time": {"from": "now-7d", "to": "now"},
        "refresh": "",
        "templating": {
            "list": [
                {
                    "type": "datasource",
                    "name": "loki",
                    "label": "Logs",
                    "query": "loki",
                    "hide": 0,
                    "current": {"text": "grafanacloud-logs", "value": "grafanacloud-logs"},
                },
                {
                    "type": "datasource",
                    "name": "tempo",
                    "label": "Traces",
                    "query": "tempo",
                    "hide": 0,
                    "current": {"text": "grafanacloud-traces", "value": "grafanacloud-traces"},
                },
                textbox("service", "Service", "job-agent-linkedin", "OTEL_SERVICE_NAME"),
                textbox("module", "Module (regex)", ".*", "e.g. matcher|answer_synthesizer"),
                textbox("model", "Model (regex)", ".*", "e.g. openai/gpt-6-luna"),
                textbox("command", "Command (regex)", ".*", "e.g. match|apply|optimize"),
            ]
        },
        "annotations": {"list": []},
        "panels": panels,
    }


if __name__ == "__main__":
    OUT.write_text(json.dumps(build(), indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT}")
