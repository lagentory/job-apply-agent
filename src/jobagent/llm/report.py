"""Where the model spend went: group the per-call log (llm_calls.jsonl) and point out the usual causes."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

GROUPS = ("command", "run_id", "run_kind", "module", "phase", "model", "role", "day", "attempt")


@dataclass
class Group:
    key: str
    calls: int = 0
    cache_hits: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0
    duration_ms: int = 0
    runs: set[str] = field(default_factory=set)

    def add(self, c: dict[str, Any]) -> None:
        if c.get("cache_hit"):
            self.cache_hits += 1
            return
        self.calls += 1
        self.input_tokens += c.get("input_tokens") or 0
        self.cached_tokens += c.get("cached_tokens") or 0
        self.output_tokens += c.get("output_tokens") or 0
        self.reasoning_tokens += c.get("reasoning_tokens") or 0
        self.cost_usd += c.get("cost_usd") or 0.0
        self.duration_ms += c.get("duration_ms") or 0
        if c.get("run_id"):
            self.runs.add(c["run_id"])

    @property
    def per_call(self) -> float:
        return self.cost_usd / self.calls if self.calls else 0.0


def parse_since(text: str | None, now: datetime | None = None) -> datetime | None:
    """'today', '7d', '12h', or an ISO date. None = everything."""
    if not text:
        return None
    now = now or datetime.now(UTC)
    if text == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if text[-1] in "dh" and text[:-1].isdigit():
        n = int(text[:-1])
        return now - (timedelta(days=n) if text[-1] == "d" else timedelta(hours=n))
    dt = datetime.fromisoformat(text)
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def select(calls: list[dict[str, Any]], *, since: datetime | None = None, **equals: Any) -> list[dict[str, Any]]:
    out = []
    for c in calls:
        if since and datetime.fromisoformat(c["ts"]) < since:
            continue
        if any(v is not None and str(c.get(k)) != str(v) for k, v in equals.items()):
            continue
        out.append(c)
    return out


def _key(c: dict[str, Any], by: str) -> str:
    if by == "day":
        return c["ts"][:10]
    return str(c.get(by) or "-")


def group(calls: list[dict[str, Any]], by: str) -> list[Group]:
    if by not in GROUPS:
        raise ValueError(f"--by must be one of {', '.join(GROUPS)}")
    groups: dict[str, Group] = {}
    for c in calls:
        k = _key(c, by)
        groups.setdefault(k, Group(k)).add(c)
    return sorted(groups.values(), key=lambda g: -g.cost_usd)


def total(calls: list[dict[str, Any]]) -> Group:
    g = Group("total")
    for c in calls:
        g.add(c)
    return g


def findings(calls: list[dict[str, Any]]) -> list[str]:
    """Plain-language causes of high spend, biggest first. Only what the log shows."""
    t = total(calls)
    if not t.calls or t.cost_usd <= 0:
        return []
    out: list[tuple[float, str]] = []

    def share(x: float) -> str:
        return f"{100 * x / t.cost_usd:.0f}%"

    # 1. Optimization and evaluation runs: many calls per run, by design.
    opt = [c for c in calls if str(c.get("phase") or "").startswith(("optimize", "eval"))]
    if opt:
        cost = sum(c.get("cost_usd") or 0 for c in opt)
        n = sum(1 for c in opt if not c.get("cache_hit"))
        out.append(
            (
                cost,
                f"Optimization/evaluation: ${cost:.2f} ({share(cost)}) in {n} calls. Each `optimize` replays every "
                "example many times (MIPROv2 'light' ~ 10-20 trials x the dev set) on top of instruction proposals.",
            )
        )

    # 2. Reasoning tokens: hidden thinking billed as output.
    by_model: dict[str, list[dict[str, Any]]] = {}
    for c in calls:
        if not c.get("cache_hit"):
            by_model.setdefault(str(c.get("model")), []).append(c)
    for model, cs in by_model.items():
        out_tok = sum(c.get("output_tokens") or 0 for c in cs)
        reas = sum(c.get("reasoning_tokens") or 0 for c in cs)
        if out_tok and reas / out_tok >= 0.3:
            cost_out = sum(c.get("cost_usd") or 0 for c in cs) * _output_share(cs)
            out.append(
                (
                    cost_out * reas / out_tok,
                    f"Reasoning tokens on {model}: {reas:,} of {out_tok:,} output tokens ({100 * reas / out_tok:.0f}%) "
                    "are hidden thinking, billed at the output rate. A lower reasoning effort or a non-reasoning "
                    "model for that role cuts this.",
                )
            )

    # 3. Retries: run_module's second attempt after an invalid answer.
    retry = [c for c in calls if str(c.get("attempt")) == "2" and not c.get("cache_hit")]
    if retry:
        cost = sum(c.get("cost_usd") or 0 for c in retry)
        out.append((cost, f"Retries after an invalid answer: {len(retry)} calls, ${cost:.2f} ({share(cost)})."))

    # 4. The most expensive module per call: large inputs (profile/job text, demos) repeated on every call.
    mods = [g for g in group(calls, "module") if g.key != "-" and g.calls]
    if mods:
        top = max(mods, key=lambda g: g.cost_usd)
        avg_in = top.input_tokens // max(top.calls, 1)
        cached = top.cached_tokens / top.input_tokens if top.input_tokens else 0
        out.append(
            (
                top.cost_usd,
                f"Most expensive module: {top.key}, ${top.cost_usd:.2f} ({share(top.cost_usd)}), {top.calls} calls, "
                f"~{avg_in:,} input tokens per call ({100 * cached:.0f}% from the provider's prompt cache), "
                f"${top.per_call:.4f} per call.",
            )
        )

    # 5. Calls made outside any module (no tag): usually ad-hoc commands.
    untagged = [c for c in calls if not c.get("module") and not c.get("cache_hit")]
    if untagged:
        cost = sum(c.get("cost_usd") or 0 for c in untagged)
        if cost > 0.05 * t.cost_usd:
            out.append((cost, f"Calls with no module tag: {len(untagged)}, ${cost:.2f} ({share(cost)})."))

    unpriced = sum(1 for c in calls if c.get("priced") is False)
    if unpriced:
        out.append((0, f"{unpriced} calls had no known price and are counted as $0: the real spend is higher."))
    return [text for _, text in sorted(out, key=lambda x: -x[0])]


def _output_share(cs: list[dict[str, Any]]) -> float:
    """Rough share of cost that is output (by list price ratio ~6x input): used only to size a finding."""
    inp = sum((c.get("input_tokens") or 0) - (c.get("cached_tokens") or 0) for c in cs)
    out = sum(c.get("output_tokens") or 0 for c in cs)
    weighted_out = 6 * out
    return weighted_out / (weighted_out + inp) if (weighted_out + inp) else 0.0
