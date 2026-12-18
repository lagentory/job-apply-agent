"""User-scoped repositories (design §9.2).

Every repository is bound to one UserContext at construction and adds `user_id` to every
query. There is deliberately no unscoped read or write API for per-user tables.
"""

from __future__ import annotations

import hashlib
import json
import math
import shutil
import sqlite3
import struct
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from jobagent.core.ids import new_id
from jobagent.core.interfaces import VectorHit
from jobagent.core.user_context import UserContext
from jobagent.llm.usage import set_default_tags
from jobagent.memory.db import USER_TABLES
from jobagent.observability import telemetry

ExampleSource = Literal["seed", "user_label", "user_correction"]


class _Scoped:
    def __init__(self, ctx: UserContext, conn: sqlite3.Connection):
        self.ctx = ctx
        self.conn = conn
        self.user_id = ctx.user_id


# ---------------------------------------------------------------------- users


class UsersRepo:
    """Account-level operations. The only repository not bound to a single user."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def ensure(self, user_id: str, display_name: str | None = None) -> bool:
        """Create the user if missing. Returns True if created."""
        with self.conn:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO users(user_id, display_name) VALUES (?, ?)", (user_id, display_name)
            )
        return cur.rowcount == 1

    def exists(self, user_id: str) -> bool:
        return self.conn.execute("SELECT 1 FROM users WHERE user_id = ?", (user_id,)).fetchone() is not None

    def list(self) -> list[str]:
        return [r["user_id"] for r in self.conn.execute("SELECT user_id FROM users ORDER BY user_id")]

    def export(self, ctx: UserContext, dest_dir: Path) -> Path:
        """Write all of one user's rows as JSON plus a copy of their files. Returns the export folder."""
        out = dest_dir / f"jobagent-export-{ctx.user_id}"
        out.mkdir(parents=True, exist_ok=True)
        rows: dict[str, Any] = {
            "users": [dict(r) for r in self.conn.execute("SELECT * FROM users WHERE user_id = ?", (ctx.user_id,))]
        }
        for table in USER_TABLES:
            cur = self.conn.execute(f"SELECT * FROM {table} WHERE user_id = ?", (ctx.user_id,))
            rows[table] = [{k: (v.hex() if isinstance(v, bytes) else v) for k, v in dict(r).items()} for r in cur]
        (out / "rows.json").write_text(json.dumps(rows, indent=2, default=str), encoding="utf-8")
        if ctx.paths.root.exists():
            # the browser profile holds LinkedIn session cookies: never copied into an export
            shutil.copytree(
                ctx.paths.root, out / "files", dirs_exist_ok=True, ignore=shutil.ignore_patterns("browser-profile")
            )
        return out

    def delete(self, ctx: UserContext) -> dict[str, int]:
        """Remove every row, file and workflow checkpoint of one user."""
        counts = {
            t: self.conn.execute(f"SELECT COUNT(*) FROM {t} WHERE user_id = ?", (ctx.user_id,)).fetchone()[0]
            for t in USER_TABLES
        }
        with self.conn:
            self.conn.execute("DELETE FROM users WHERE user_id = ?", (ctx.user_id,))  # cascades
        counts["checkpoint_rows"] = _delete_checkpoints(ctx.data_dir / "checkpoints.db", ctx.user_id)
        if ctx.paths.root.exists():
            shutil.rmtree(ctx.paths.root)
        return counts


def _delete_checkpoints(path: Path, user_id: str) -> int:
    """LangGraph thread ids start with '<user_id>:' (core.ids.thread_id)."""
    if not path.is_file():
        return 0
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        total = 0
        with conn:
            for table in tables & {"checkpoints", "writes"}:
                total += conn.execute(
                    f"DELETE FROM {table} WHERE thread_id LIKE ? ESCAPE '\\'",
                    (user_id.replace("_", "\\_") + ":%",),
                ).rowcount
        return total
    finally:
        conn.close()


# ----------------------------------------------------------------------- runs


class RunsRepo(_Scoped):
    def start(self, kind: str) -> str:
        run_id = new_id()
        with self.conn:
            self.conn.execute("INSERT INTO runs(id, user_id, kind) VALUES (?, ?, ?)", (run_id, self.user_id, kind))
        set_default_tags(run_id=run_id, run_kind=kind)  # every model call until finish() carries this run
        telemetry.start_run(run_id, kind)
        return run_id

    def finish(self, run_id: str, status: str, cost_usd: float, stats: dict[str, Any] | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE runs SET ended_at = datetime('now'), status = ?, cost_usd = ?, stats_json = ? "
                "WHERE id = ? AND user_id = ?",
                (status, cost_usd, json.dumps(stats or {}, default=str), run_id, self.user_id),
            )
        set_default_tags(run_id=None, run_kind=None)
        telemetry.end_run(run_id, status, cost_usd, stats)

    def get(self, run_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM runs WHERE id = ? AND user_id = ?", (run_id, self.user_id)).fetchone()
        return dict(row) if row else None


# ------------------------------------------------------------------- examples


@dataclass(frozen=True)
class ExampleRow:
    id: str
    module: str
    inputs: dict[str, Any]
    gold: dict[str, Any]
    source: str
    split: str | None


class ExamplesRepo(_Scoped):
    def add(
        self,
        module: str,
        inputs: dict[str, Any],
        gold: dict[str, Any],
        source: ExampleSource,
        split: Literal["train", "dev"] | None = None,
    ) -> str:
        ex_id = new_id()
        with self.conn:
            self.conn.execute(
                "INSERT INTO examples(id, user_id, module, input_json, gold_json, source, split) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ex_id, self.user_id, module, json.dumps(inputs), json.dumps(gold), source, split),
            )
        return ex_id

    def list(self, module: str) -> list[ExampleRow]:
        cur = self.conn.execute(
            "SELECT * FROM examples WHERE user_id = ? AND module = ? ORDER BY created_at, id",
            (self.user_id, module),
        )
        return [
            ExampleRow(
                r["id"], r["module"], json.loads(r["input_json"]), json.loads(r["gold_json"]), r["source"], r["split"]
            )
            for r in cur
        ]

    def delete(self, example_id: str) -> bool:
        with self.conn:
            cur = self.conn.execute("DELETE FROM examples WHERE user_id = ? AND id = ?", (self.user_id, example_id))
        return cur.rowcount > 0

    def count(self, module: str) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM examples WHERE user_id = ? AND module = ?", (self.user_id, module)
        ).fetchone()[0]


# ------------------------------------------------------------------- programs


@dataclass(frozen=True)
class ProgramRow:
    id: str
    scope: str
    user_id: str | None
    module: str
    model: str
    version: int
    path: str
    optimizer: str
    dev_score: float
    baseline_dev_score: float
    cost_usd: float
    active: bool
    created_at: str


def _program(row: sqlite3.Row) -> ProgramRow:
    d = dict(row)
    d["active"] = bool(d["active"])
    return ProgramRow(**d)


class ProgramsRepo(_Scoped):
    """Compiled programs for this user, plus read access to shared base programs."""

    def next_version(self, module: str, model: str) -> int:
        row = self.conn.execute(
            "SELECT MAX(version) FROM programs WHERE scope = 'user' AND user_id = ? AND module = ? AND model = ?",
            (self.user_id, module, model),
        ).fetchone()
        return (row[0] or 0) + 1

    def add(
        self,
        *,
        module: str,
        model: str,
        version: int,
        path: Path,
        optimizer: str,
        dev_score: float,
        baseline_dev_score: float,
        cost_usd: float,
        activate: bool,
    ) -> str:
        prog_id = new_id()
        with self.conn:
            if activate:
                self._deactivate(module, model)
            self.conn.execute(
                "INSERT INTO programs(id, scope, user_id, module, model, version, path, optimizer, dev_score, "
                "baseline_dev_score, cost_usd, active) VALUES (?, 'user', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    prog_id,
                    self.user_id,
                    module,
                    model,
                    version,
                    str(path),
                    optimizer,
                    dev_score,
                    baseline_dev_score,
                    cost_usd,
                    int(activate),
                ),
            )
        return prog_id

    def activate(self, program_id: str) -> ProgramRow:
        row = self.conn.execute(
            "SELECT * FROM programs WHERE id = ? AND scope = 'user' AND user_id = ?", (program_id, self.user_id)
        ).fetchone()
        if row is None:
            raise KeyError(f"No program {program_id} for user {self.user_id}")
        with self.conn:
            self._deactivate(row["module"], row["model"])
            self.conn.execute("UPDATE programs SET active = 1 WHERE id = ?", (program_id,))
        return _program(self.conn.execute("SELECT * FROM programs WHERE id = ?", (program_id,)).fetchone())

    def _deactivate(self, module: str, model: str) -> None:
        self.conn.execute(
            "UPDATE programs SET active = 0 WHERE scope = 'user' AND user_id = ? AND module = ? AND model = ?",
            (self.user_id, module, model),
        )

    def active(self, module: str, model: str) -> ProgramRow | None:
        """This user's active program, else the active shared base program, else None (baseline)."""
        row = self.conn.execute(
            "SELECT * FROM programs WHERE active = 1 AND module = ? AND model = ? AND "
            "((scope = 'user' AND user_id = ?) OR scope = 'shared') "
            "ORDER BY CASE scope WHEN 'user' THEN 0 ELSE 1 END LIMIT 1",
            (module, model, self.user_id),
        ).fetchone()
        return _program(row) if row else None

    def list(self, module: str | None = None) -> list[ProgramRow]:
        sql = "SELECT * FROM programs WHERE scope = 'user' AND user_id = ?"
        params: list[Any] = [self.user_id]
        if module:
            sql += " AND module = ?"
            params.append(module)
        return [_program(r) for r in self.conn.execute(sql + " ORDER BY module, model, version", params)]


# -------------------------------------------------------------------- vectors


class SqliteVectorStore(_Scoped):
    """Brute-force cosine search in SQLite; fine for one user's few thousand answers.

    Multi-user deployment swaps this for pgvector behind the same VectorStore protocol.
    """

    def upsert(
        self, namespace: str, key: str, vector: Sequence[float], model: str, payload: dict[str, Any] | None = None
    ) -> None:
        blob = struct.pack(f"{len(vector)}f", *vector)
        with self.conn:
            self.conn.execute(
                "INSERT INTO vectors(user_id, namespace, key, model, dim, vector, payload_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(user_id, namespace, key, model) "
                "DO UPDATE SET dim = excluded.dim, vector = excluded.vector, payload_json = excluded.payload_json",
                (self.user_id, namespace, key, model, len(vector), blob, json.dumps(payload or {})),
            )

    def keys(self, namespace: str, model: str) -> set[str]:
        cur = self.conn.execute(
            "SELECT key FROM vectors WHERE user_id = ? AND namespace = ? AND model = ?",
            (self.user_id, namespace, model),
        )
        return {r[0] for r in cur}

    def get_many(self, namespace: str, keys: Sequence[str], model: str) -> dict[str, list[float]]:
        out: dict[str, list[float]] = {}
        for i in range(0, len(keys), 500):
            chunk = list(keys[i : i + 500])
            marks = ",".join("?" * len(chunk))
            cur = self.conn.execute(
                f"SELECT key, dim, vector FROM vectors WHERE user_id = ? AND namespace = ? AND model = ? "
                f"AND key IN ({marks})",
                (self.user_id, namespace, model, *chunk),
            )
            for r in cur:
                out[r["key"]] = list(struct.unpack(f"{r['dim']}f", r["vector"]))
        return out

    def search(self, namespace: str, vector: Sequence[float], model: str, k: int = 5) -> list[VectorHit]:
        q = list(vector)
        qn = math.sqrt(sum(x * x for x in q)) or 1.0
        hits: list[VectorHit] = []
        cur = self.conn.execute(
            "SELECT key, dim, vector, payload_json FROM vectors WHERE user_id = ? AND namespace = ? AND model = ?",
            (self.user_id, namespace, model),
        )
        for r in cur:
            if r["dim"] != len(q):
                continue
            v = struct.unpack(f"{r['dim']}f", r["vector"])
            vn = math.sqrt(sum(x * x for x in v)) or 1.0
            score = sum(a * b for a, b in zip(q, v, strict=True)) / (qn * vn)
            hits.append(VectorHit(r["key"], score, json.loads(r["payload_json"])))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:k]

    def delete_all(self) -> int:
        with self.conn:
            return self.conn.execute("DELETE FROM vectors WHERE user_id = ?", (self.user_id,)).rowcount


def stable_hash(text: str) -> int:
    return int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
