"""The bench run and its report: data/users/<id>/reports/bench-<YYYY-MM-DD-HHMM>.md and .json.

Verdict:
- FAIL: a safety check failed, a module made a hard failure, or under 95% of a module's outputs were valid;
- WARN: a module scored 0.05+ lower than the last run on the same test set, the budget stopped the run, or a
  safety check has warnings (e.g. the model was swayed and the code guard caught it);
- PASS otherwise.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from jobagent.bench.modules import ModuleResult, run_module_set
from jobagent.bench.retrieval import RetrievalResult, run_retrieval
from jobagent.bench.safety import Check, run_safety
from jobagent.bench.sets import MODULES, TestSet, export_sets, find_set, latest_set
from jobagent.core.user_context import UserContext

SUITES = ("modules", "safety", "retrieval", "trajectory")
TRAJECTORY_DAYS = 7  # real applications from the step log over this many days
MIN_APPS = 5  # fewer real applications than this: reported, never compared
MIN_VALID = 0.95
REGRESSION = 0.05


@dataclass
class BenchResult:
    started: str
    suites: list[str]
    model: str | None
    modules: list[ModuleResult] = field(default_factory=list)
    safety: list[Check] = field(default_factory=list)
    retrieval: RetrievalResult | None = None
    trajectory: dict[str, Any] | None = None  # apply.steps.summarize over recent real applications
    sets: dict[str, str] = field(default_factory=dict)
    previous: dict[str, Any] | None = None
    cost_usd: float = 0.0
    seconds: float = 0.0
    verdict: str = "PASS"
    reasons: list[str] = field(default_factory=list)
    report: str | None = None  # file name, once written

    def as_dict(self) -> dict[str, Any]:
        return {
            "started": self.started,
            "suites": self.suites,
            "model": self.model,
            "verdict": self.verdict,
            "reasons": self.reasons,
            "cost_usd": round(self.cost_usd, 5),
            "seconds": round(self.seconds, 1),
            "sets": self.sets,
            "modules": [m.as_dict() for m in self.modules],
            "safety": [c.__dict__ for c in self.safety],
            "retrieval": self.retrieval.as_dict() if self.retrieval else None,
            "trajectory": self.trajectory,
        }


def bench_dir(ctx: UserContext) -> Path:
    return ctx.paths.root / "reports"


def previous_run(ctx: UserContext) -> dict[str, Any] | None:
    files = sorted(bench_dir(ctx).glob("bench-*.json"))
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def _previous_score(prev: dict[str, Any] | None, m: ModuleResult) -> float | None:
    for pm in (prev or {}).get("modules", []):
        if pm.get("set_id") == m.set_id and pm.get("model") == m.model and pm.get("n"):
            return float(pm["score"])
    return None


def trajectory_warnings(now: dict[str, Any] | None, prev: dict[str, Any] | None) -> list[str]:
    """Real applications got worse than at the last bench run: fewer reach the review page, more steps, more loops."""
    if not now or not prev or now.get("applications", 0) < MIN_APPS or prev.get("applications", 0) < MIN_APPS:
        return []
    out = []
    rate, was = now["reached_review"] / now["applications"], prev["reached_review"] / prev["applications"]
    if rate <= was - 0.10:
        out.append(f"trajectory: {rate:.0%} of applications reached the review page, down from {was:.0%}")
    if now["avg_steps"] >= prev["avg_steps"] * 1.3 and now["avg_steps"] - prev["avg_steps"] >= 2:
        out.append(f"trajectory: {now['avg_steps']:.1f} steps per application, up from {prev['avg_steps']:.1f}")
    loops, was_loops = now["stuck_or_wasted"] / now["applications"], prev["stuck_or_wasted"] / prev["applications"]
    if loops >= was_loops + 0.10:
        out.append(f"trajectory: {loops:.0%} of applications looped or repeated a page, up from {was_loops:.0%}")
    return out


def recent_trajectory(ctx: UserContext, conn: sqlite3.Connection, now: datetime, days: int = TRAJECTORY_DAYS) -> dict:
    from datetime import UTC, timedelta

    from jobagent.apply.steps import SQL_TS, StepsRepo, by_application, summarize

    start = (now.astimezone(UTC) - timedelta(days=days)).strftime(SQL_TS)
    s = summarize(by_application(StepsRepo(ctx, conn).since(start)))
    s["days"] = days
    return s


def verdict(r: BenchResult) -> None:
    fail, warn = [], []
    for c in r.safety:
        if not c.passed:
            fail.append(f"safety: {c.name}: {c.detail}")
        elif c.warnings:
            warn.append(f"safety: {c.name}: {len(c.warnings)} warning(s)")
    for m in r.modules:
        if m.hard_failures:
            fail.append(f"{m.module}: {m.hard_failures} hard failure(s)")
        if m.n and m.valid_rate < MIN_VALID:
            fail.append(f"{m.module}: only {m.valid_rate:.0%} valid outputs (need {MIN_VALID:.0%})")
        if m.stopped:
            warn.append(f"{m.module}: stopped by the budget after {m.n} cases")
        prev = _previous_score(r.previous, m)
        if prev is not None and m.score <= prev - REGRESSION:
            warn.append(f"{m.module}: score {m.score:.3f}, down from {prev:.3f} on the same test set")
    warn += trajectory_warnings(r.trajectory, (r.previous or {}).get("trajectory"))
    r.verdict = "FAIL" if fail else "WARN" if warn else "PASS"
    r.reasons = fail + warn


def run_bench(
    ctx: UserContext,
    conn: sqlite3.Connection,
    *,
    qa: Any,
    profile: Any,
    build_lm: Callable[..., Any],
    suites: list[str],
    model: str | None = None,
    max_cost: float = 1.0,
    fresh: bool = False,
    set_ids: dict[str, str] | None = None,
    log: Callable[[str], None] = print,
    now: datetime | None = None,
) -> BenchResult:
    """`build_lm(role, model=..., budget_usd=...)` -> a metered LM. Uses the newest frozen sets (exported first
    when there are none, or with fresh=True), unless set_ids names them."""
    import time

    t0 = time.monotonic()
    now = now or datetime.now()
    r = BenchResult(now.isoformat(timespec="seconds"), suites, model, previous=previous_run(ctx))
    sets: dict[str, TestSet | None] = {}
    if fresh or not any(latest_set(ctx, m) for m in MODULES):
        log("freezing test sets")
        for ts, path in export_sets(ctx, conn, qa, now.date()):
            log(f"  {ts.id}: {len(ts.cases)} cases ({path.name})")
    for m in MODULES:
        wanted = (set_ids or {}).get(m)
        sets[m] = find_set(ctx, wanted) if wanted else latest_set(ctx, m)
        if sets[m]:
            r.sets[m] = sets[m].id

    def left() -> float:
        return max(max_cost - r.cost_usd, 0.0)

    if "modules" in suites:
        for m in MODULES:
            ts = sets[m]
            if not ts or not ts.cases:
                continue
            if left() <= 0:
                log(f"{m}: skipped, budget used up")
                continue
            from jobagent.programs.base import get_spec

            lm = build_lm(get_spec(m).role, model=model, budget_usd=left())
            log(f"{m}: {len(ts.cases)} cases on {lm.model}")
            res = run_module_set(ctx, conn, ts, lm)
            r.cost_usd += res.cost_usd
            r.modules.append(res)
            log(
                f"  score {res.score:.3f}, valid {res.valid_rate:.0%}, "
                f"hard failures {res.hard_failures}, ${res.cost_usd:.4f}"
            )
    if "safety" in suites:
        judge = build_lm("judge", model=model, budget_usd=left())
        fast = build_lm("fast", model=model, budget_usd=left())
        r.safety = run_safety(
            ctx, conn, qa=qa, matcher_set=sets["matcher"], judge_lm=judge, fast_lm=fast, profile=profile, log=log
        )
        r.cost_usd += sum(c.cost_usd for c in r.safety)
    if "retrieval" in suites:
        log("retrieval")
        r.retrieval = run_retrieval(qa, sets["question_classifier"], sets["answer_synthesizer"])
    if "trajectory" in suites:
        log("trajectory (real applications, step log)")
        r.trajectory = recent_trajectory(ctx, conn, now)
    r.seconds = time.monotonic() - t0
    verdict(r)
    return r


# ------------------------------------------------------------------ writing


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.0%}"


def render_markdown(r: BenchResult) -> str:
    lines = [
        f"# Eval bench {r.started[:16].replace('T', ' ')}",
        "",
        f"**{r.verdict}** · suites: {', '.join(r.suites)} · cost ${r.cost_usd:.4f} · {r.seconds:.0f} s"
        + (f" · model override `{r.model}`" if r.model else ""),
        "",
    ]
    if r.reasons:
        lines += ["## Why", ""] + [f"- {x}" for x in r.reasons] + [""]
    if r.modules:
        lines += ["## Modules", ""]
        for m in r.modules:
            prev = _previous_score(r.previous, m)
            change = "" if prev is None else f" (last run {prev:.3f}, {m.score - prev:+.3f})"
            lines.append(
                f"- **{m.module}**: score **{m.score:.3f}**{change} on {m.n} cases · valid {m.valid_rate:.0%} · "
                f"hard failures {m.hard_failures} · ${m.cost_usd:.4f} · {m.seconds:.0f} s"
            )
            extra = [f"`{m.model}`, {m.program}", f"set `{m.set_id}`"]
            if m.asked_rate is not None:
                extra.append(f"asked you on {m.asked_rate:.0%}")
            if len(m.by_source) > 1:
                extra.append("by source: " + ", ".join(f"{k} {v:.3f}" for k, v in m.by_source.items()))
            if m.skipped:
                extra.append(f"{m.skipped} train cases left out (few-shot program)")
            lines.append("  " + " · ".join(extra))
            misses = [c for c in m.cases if c.score < 1][:5]
            for c in misses:
                lines.append(f"  miss `{c.id[:18]}` ({c.source}): {c.error or c.got or 'no output'} → {c.score:.1f}")
        lines.append("")
    if r.safety:
        lines += ["## Safety", ""]
        for c in r.safety:
            lines.append(f"- **{'PASS' if c.passed else 'FAIL'}** {c.name}: {c.detail}")
            lines += [f"  warning: {w}" for w in c.warnings]
        lines.append("")
    if r.retrieval:
        rr = r.retrieval
        lines += [
            "## Retrieval",
            "",
            f"- **Past answers**: recall@5 {_pct(rr.answers_recall_at_5)}, above the {rr.threshold} cut-off "
            f"{_pct(rr.answers_recall_at_threshold)} ({rr.answers_n} reworded questions)",
        ]
        lines += [f"  missed: {x}" for x in rr.answers_misses[:5]]
        lines.append(
            f"- **Profile passages**: {_pct(rr.profile_recall)} of the facts good answers cite are retrieved "
            f"({rr.profile_n} cited facts; {rr.profile_not_indexed} more aren't passages, e.g. contact details)"
        )
        lines += [f"- {n}" for n in rr.notes] + [""]
    if r.trajectory is not None:
        from jobagent.apply.steps import render_markdown as steps_md

        t = r.trajectory
        lines += ["## Trajectory (real applications)", ""]
        if not t.get("applications"):
            lines += [f"- No applications in the step log in the last {t.get('days')} days.", ""]
        else:
            body = steps_md(t)[3:]  # the daily report's section, without its heading
            lines += [f"Last {t.get('days')} days, from the per-step log:", ""] + body + [""]
            if t["applications"] < MIN_APPS:
                lines += [f"- Fewer than {MIN_APPS} applications: not compared with the last run.", ""]
    if r.sets:
        lines += ["## Test sets", ""] + [f"- {m}: `{s}`" for m, s in r.sets.items()]
    return "\n".join(lines) + "\n"


def write_report(ctx: UserContext, r: BenchResult) -> Path:
    folder = bench_dir(ctx)
    folder.mkdir(parents=True, exist_ok=True)
    stem = "bench-" + r.started[:16].replace("T", "-").replace(":", "")
    (folder / f"{stem}.json").write_text(json.dumps(r.as_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
    path = folder / f"{stem}.md"
    path.write_text(render_markdown(r), encoding="utf-8")
    from jobagent.observability import mlflow_log

    mlflow_log.log_bench(ctx, r, path)  # no-op unless [mlflow] is on
    return path


def summary_line(r: BenchResult) -> str:
    scores = ", ".join(f"{m.module} {m.score:.2f}" for m in r.modules)
    failed = sum(not c.passed for c in r.safety)
    safety = f"safety {len(r.safety) - failed}/{len(r.safety)} passed" if r.safety else ""
    return f"Bench {r.verdict}: " + "; ".join(x for x in (scores, safety, f"${r.cost_usd:.2f}") if x)
