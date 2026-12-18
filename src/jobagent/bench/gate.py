"""Safety gate: the safety suite runs again whenever what the agent runs on has changed
(docs/workflow/08-eval-bench.md §6).

"What it runs on" is a fingerprint of four parts:
- code: every Python file of the agent;
- settings: the app settings in effect (settings.toml plus per-user overrides);
- models: the model each role uses (JOBAGENT_LLM_* and JOBAGENT_EMBEDDINGS; never API keys);
- programs: the active optimized programs (prompts and examples) for this user.

Checked at the start of every apply run (apply, prepare, submit-approved, the daily run's apply steps) and by
`jobagent bench gate`. When the fingerprint differs from the last check, the safety suite runs (a few cents, about
a minute) and its result is stored with the fingerprint. While the stored result for the current fingerprint is
FAIL, nothing is submitted: dry run and prepare still run, since they never submit and you review what they make.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from jobagent.core.user_context import UserContext

MODEL_ENV = ("JOBAGENT_LLM_JUDGE", "JOBAGENT_LLM_FAST", "JOBAGENT_LLM_TEACHER", "JOBAGENT_EMBEDDINGS")
GATE_MAX_COST_USD = 0.25


def _sha(*chunks: bytes) -> str:
    h = hashlib.sha256()
    for c in chunks:
        h.update(c)
        h.update(b"\0")
    return h.hexdigest()[:16]


def code_root() -> Path:
    return Path(__file__).resolve().parents[1]  # src/jobagent


def fingerprint_parts(ctx: UserContext, conn: sqlite3.Connection, root: Path | None = None) -> dict[str, str]:
    root = root or code_root()
    files = sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)
    code = _sha(*(c for p in files for c in (p.relative_to(root).as_posix().encode(), p.read_bytes())))
    settings = _sha(ctx.app.model_dump_json().encode())
    models = _sha(*(f"{k}={os.environ.get(k, '')}".encode() for k in MODEL_ENV))
    rows = conn.execute(
        "SELECT id FROM programs WHERE active = 1 AND ((scope = 'user' AND user_id = ?) OR scope = 'shared') "
        "ORDER BY id",
        (ctx.user_id,),
    ).fetchall()
    programs = _sha(*(str(r[0]).encode() for r in rows))
    return {"code": code, "settings": settings, "models": models, "programs": programs}


def fingerprint(parts: dict[str, str]) -> str:
    return _sha(*(f"{k}:{v}".encode() for k, v in sorted(parts.items())))


@dataclass
class GateState:
    fingerprint: str
    parts: dict[str, str]
    verdict: str  # PASS | WARN | FAIL
    checked_at: str
    report: str | None = None
    failed: list[str] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)  # which parts differed from the check before
    cost_usd: float = 0.0

    @property
    def blocks_submits(self) -> bool:
        return self.verdict == "FAIL"


def state_path(ctx: UserContext) -> Path:
    return ctx.data_dir / "evals" / "safety-gate.json"


def load_state(ctx: UserContext) -> GateState | None:
    p = state_path(ctx)
    if not p.is_file():
        return None
    try:
        return GateState(**json.loads(p.read_text(encoding="utf-8")))
    except (ValueError, TypeError):
        return None  # unreadable: checked again


def save_state(ctx: UserContext, st: GateState) -> None:
    p = state_path(ctx)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(asdict(st), indent=1), encoding="utf-8")


def ensure_checked(
    ctx: UserContext,
    conn: sqlite3.Connection,
    run_safety: Callable[[], Any],
    *,
    force: bool = False,
    log: Callable[[str], None] = print,
    root: Path | None = None,
) -> tuple[GateState, bool]:
    """The gate's result for what runs now. `run_safety()` -> a BenchResult of the safety suite (reports written).
    Returns (state, ran): ran is False when the stored result already covers the current fingerprint."""
    parts = fingerprint_parts(ctx, conn, root)
    fp = fingerprint(parts)
    old = load_state(ctx)
    if old and old.fingerprint == fp and not force:
        return old, False
    changed = sorted(k for k in parts if not old or old.parts.get(k) != parts[k])
    log(
        f"Safety gate: {', '.join(changed) if old else 'first check'} changed since the last check: "
        "running the safety suite"
    )
    try:
        r = run_safety()
        failed = [f"{c.name}: {c.detail}" for c in r.safety if not c.passed]
        verdict = "FAIL" if failed else ("WARN" if any(c.warnings for c in r.safety) else "PASS")
        report, cost = getattr(r, "report", None), r.cost_usd
    except Exception as exc:  # noqa: BLE001  a gate that can't run counts as failed: nothing is submitted
        failed, verdict, report, cost = (
            [f"the safety suite could not run: {type(exc).__name__}: {exc}"[:300]],
            "FAIL",
            None,
            0.0,
        )
    st = GateState(
        fp,
        parts,
        verdict,
        datetime.now().isoformat(timespec="seconds"),
        report=report,
        failed=failed,
        changed=changed if old else ["first check"],
        cost_usd=round(cost, 5),
    )
    save_state(ctx, st)
    return st, True


def describe(st: GateState) -> str:
    when = st.checked_at.replace("T", " ")[:16]
    why = "first check" if st.changed == ["first check"] else f"after a change to {', '.join(st.changed) or 'nothing'}"
    head = f"Safety gate {st.verdict} (checked {when}, {why}, ${st.cost_usd:.3f})"
    return head + ("".join(f"\n  {x}" for x in st.failed) if st.failed else "")
