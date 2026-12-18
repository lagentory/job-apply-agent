"""Learn from your labels: re-optimize the Matcher once enough new decisions have built up.

Your Apply / Skip on Matches and your approve / decline in Review are saved as Matcher examples. Only
*informative* decisions count toward re-learning: a skip (on Matches, or a decline in Review) and an apply on a job
the Matcher had skipped. Approving what the Matcher already let through teaches it little, and you approve almost
everything, so counting those made it re-learn (about $0.45 each time) nearly every day. When at least
`daily.learn_after_labels` informative decisions exist since the last attempt, the Matcher is optimized on all
your examples (few-shot demos picked from your decisions). The new program only takes over when it agrees with
your held-out labels better than the current one (the optimize harness decides that); otherwise nothing changes.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from jobagent.core.user_context import UserContext
from jobagent.matching.label import user_label
from jobagent.memory.repos import ExamplesRepo
from jobagent.search.repo import JobsRepo

OPTIMIZER = "bootstrap_fewshot"  # cheap: about one Matcher call per example plus two evaluations of the dev set
MIN_LABELS = 8  # fewer gives no dev set worth trusting


def _state_path(ctx: UserContext):
    return ctx.paths.root / "learn_state.json"


def informative(decision: str | None, matcher_decision: str | None) -> bool:
    """A decision that tells the Matcher something new: a skip, or an apply on a job it had skipped."""
    return decision == "skip" or (decision == "apply" and matcher_decision == "skip")


def count_informative(ctx: UserContext, conn: sqlite3.Connection) -> int:
    n = 0
    for job in JobsRepo(ctx, conn).list():
        label = user_label(job)
        if label and informative(label.get("decision"), label.get("matcher_decision")):
            n += 1
    return n


def learn_state(ctx: UserContext, conn: sqlite3.Connection) -> dict[str, Any]:
    """Labels now, informative decisions since the last attempt ("new"), and that attempt's outcome."""
    path = _state_path(ctx)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    labels = ExamplesRepo(ctx, conn).count("matcher")
    info = count_informative(ctx, conn)
    if "informative_at" not in state:
        # first look since informative counting began: start counting from now rather than re-learning at once
        state["informative_at"] = info
        if path.parent.exists():
            path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return {**state, "labels": labels, "informative": info, "new": info - int(state["informative_at"])}


def maybe_learn(
    ctx: UserContext, conn: sqlite3.Connection, *, after: int, force: bool = False, optimize_fn=None
) -> dict[str, Any]:
    """Optimize the Matcher when `after` new labels exist since the last attempt (or `force`)."""
    state = learn_state(ctx, conn)
    if state["labels"] < MIN_LABELS:
        return {"skipped": f"{state['labels']} label(s); learning starts at {MIN_LABELS}"}
    if not force and (not after or state["new"] < after):
        return {"skipped": f"{state['new']} new skip(s) or correction(s) since last time; learns at {after}"}
    if optimize_fn is None:
        from jobagent.optimize.harness import optimize as optimize_fn
    r = optimize_fn(ctx, conn, "matcher", optimizer=OPTIMIZER)
    out = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "labels_at": state["labels"],
        "informative_at": state["informative"],
        "activated": bool(r.activated),
        "baseline": round(r.baseline.score, 3),
        "candidate": round(r.candidate.score, 3) if r.candidate else None,
        "reason": r.reason,
        "cost_usd": round(r.cost_usd, 4),
    }
    _state_path(ctx).write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out
