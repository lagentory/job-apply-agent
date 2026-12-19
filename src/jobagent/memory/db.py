"""SQLite schema and migrations (design §5).

Every per-user table has `user_id NOT NULL` with ON DELETE CASCADE to `users`, so deleting a
user removes all their rows. Shared tables: `question_catalog`, and `programs` rows with
scope='shared'. Postgres later: same columns, plus row-level security on user_id.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

# Each entry is one migration; append only, never edit a released one.
MIGRATIONS: list[str] = [
    """
    CREATE TABLE users (
        user_id       TEXT PRIMARY KEY,
        display_name  TEXT,
        settings_json TEXT NOT NULL DEFAULT '{}',
        created_at    TEXT NOT NULL DEFAULT (datetime('now'))
    );

    -- Shared: questions only, never answers.
    CREATE TABLE question_catalog (
        canonical_key          TEXT PRIMARY KEY,
        category               TEXT NOT NULL,
        example_phrasings_json TEXT NOT NULL DEFAULT '[]'
    );

    CREATE TABLE jobs (
        user_id        TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        job_id         TEXT NOT NULL,
        url            TEXT,
        title          TEXT,
        company        TEXT,
        location       TEXT,
        workplace_type TEXT,
        posted_at      TEXT,
        description    TEXT,
        easy_apply     INTEGER,
        status         TEXT NOT NULL DEFAULT 'DISCOVERED',
        match_score    REAL,
        match_json     TEXT,
        created_at     TEXT NOT NULL DEFAULT (datetime('now')),
        updated_at     TEXT NOT NULL DEFAULT (datetime('now')),
        PRIMARY KEY (user_id, job_id)
    );

    CREATE TABLE applications (
        id                 TEXT PRIMARY KEY,
        user_id            TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        job_id             TEXT NOT NULL,
        mode               TEXT NOT NULL,
        started_at         TEXT NOT NULL DEFAULT (datetime('now')),
        submitted_at       TEXT,
        result             TEXT,
        screenshot_path    TEXT,
        answers_json       TEXT,
        resume_path        TEXT,
        cover_letter_path  TEXT,
        tailoring_approved INTEGER,
        FOREIGN KEY (user_id, job_id) REFERENCES jobs(user_id, job_id) ON DELETE CASCADE
    );

    CREATE TABLE answers (
        id                 TEXT PRIMARY KEY,
        user_id            TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        question_raw       TEXT NOT NULL,
        question_canonical TEXT,
        field_type         TEXT,
        options_json       TEXT,
        answer             TEXT NOT NULL,
        source             TEXT NOT NULL CHECK (source IN ('user','profile','history','llm_inferred')),
        confidence         REAL,
        job_id             TEXT,
        company            TEXT,
        approved_by_user   INTEGER NOT NULL DEFAULT 0,
        created_at         TEXT NOT NULL DEFAULT (datetime('now')),
        last_used_at       TEXT,
        use_count          INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX answers_user_canonical ON answers(user_id, question_canonical);

    CREATE TABLE pending_questions (
        id              TEXT PRIMARY KEY,
        user_id         TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        job_id          TEXT,
        field_json      TEXT NOT NULL,
        best_guess_json TEXT,
        created_at      TEXT NOT NULL DEFAULT (datetime('now')),
        resolved_at     TEXT
    );

    CREATE TABLE runs (
        id         TEXT PRIMARY KEY,
        user_id    TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        kind       TEXT NOT NULL,
        started_at TEXT NOT NULL DEFAULT (datetime('now')),
        ended_at   TEXT,
        status     TEXT NOT NULL DEFAULT 'running',
        stats_json TEXT NOT NULL DEFAULT '{}',
        cost_usd   REAL NOT NULL DEFAULT 0
    );

    -- Training / eval data for prompt optimization (design §6.3).
    CREATE TABLE examples (
        id         TEXT PRIMARY KEY,
        user_id    TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        module     TEXT NOT NULL,
        input_json TEXT NOT NULL,
        gold_json  TEXT NOT NULL,
        source     TEXT NOT NULL CHECK (source IN ('seed','user_label','user_correction')),
        split      TEXT CHECK (split IN ('train','dev')),  -- NULL = assigned automatically
        created_at TEXT NOT NULL DEFAULT (datetime('now'))
    );
    CREATE INDEX examples_user_module ON examples(user_id, module);

    -- Compiled DSPy programs. scope='shared' rows have no user and contain no personal demos.
    CREATE TABLE programs (
        id                 TEXT PRIMARY KEY,
        scope              TEXT NOT NULL CHECK (scope IN ('shared','user')),
        user_id            TEXT REFERENCES users(user_id) ON DELETE CASCADE,
        module             TEXT NOT NULL,
        model              TEXT NOT NULL,
        version            INTEGER NOT NULL,
        path               TEXT NOT NULL,
        optimizer          TEXT NOT NULL,
        dev_score          REAL NOT NULL,
        baseline_dev_score REAL NOT NULL,
        cost_usd           REAL NOT NULL DEFAULT 0,
        active             INTEGER NOT NULL DEFAULT 0,
        created_at         TEXT NOT NULL DEFAULT (datetime('now')),
        CHECK ((scope = 'user') = (user_id IS NOT NULL))
    );
    CREATE INDEX programs_lookup ON programs(scope, user_id, module, model);

    CREATE TABLE vectors (
        user_id      TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        namespace    TEXT NOT NULL,
        key          TEXT NOT NULL,
        model        TEXT NOT NULL,
        dim          INTEGER NOT NULL,
        vector       BLOB NOT NULL,
        payload_json TEXT NOT NULL DEFAULT '{}',
        PRIMARY KEY (user_id, namespace, key, model)
    );
    """,
    # 2: fields read from LinkedIn's job page (tech-design 11 §2)
    """
    ALTER TABLE jobs ADD COLUMN salary_text TEXT;
    ALTER TABLE jobs ADD COLUMN employment_type TEXT;
    ALTER TABLE jobs ADD COLUMN applicants TEXT;
    ALTER TABLE jobs ADD COLUMN seniority TEXT;
    ALTER TABLE jobs ADD COLUMN already_applied INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE jobs ADD COLUMN card_json TEXT;
    ALTER TABLE jobs ADD COLUMN search_json TEXT;
    CREATE INDEX jobs_user_status ON jobs(user_id, status);
    """,
    # Phase 7a: review packets you approve or decline before a later run submits them (tech-design 17 §3).
    """
    CREATE TABLE reviews (
        id           TEXT PRIMARY KEY,
        user_id      TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        job_id       TEXT NOT NULL,
        app_id       TEXT,
        packet_json  TEXT NOT NULL,
        answers_hash TEXT NOT NULL,
        status       TEXT NOT NULL DEFAULT 'pending',  -- pending|approved|declined|expired|used|superseded
        created_at   TEXT NOT NULL DEFAULT (datetime('now')),
        decided_at   TEXT,
        expires_at   TEXT,
        note         TEXT,
        FOREIGN KEY (user_id, job_id) REFERENCES jobs(user_id, job_id) ON DELETE CASCADE
    );
    CREATE INDEX reviews_user_status ON reviews(user_id, status);
    """,
    # Where a suggested answer came from (an earlier answer to a similar question, or the model).
    """
    ALTER TABLE pending_questions ADD COLUMN guess_note TEXT;
    """,
    # Per-step log of each application (docs/workflow/11-step-logs.md): counts, time and cost only, never answer,
    # question or profile text.
    """
    CREATE TABLE app_steps (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id      TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        run_id       TEXT,
        job_id       TEXT NOT NULL,
        app_id       TEXT,
        mode         TEXT,
        seq          INTEGER NOT NULL,
        node         TEXT NOT NULL,
        page         INTEGER,
        started_at   TEXT NOT NULL,
        ms_total     INTEGER NOT NULL DEFAULT 0,
        ms_pacing    INTEGER NOT NULL DEFAULT 0,
        model_calls  INTEGER NOT NULL DEFAULT 0,
        cache_hits   INTEGER NOT NULL DEFAULT 0,
        cost_usd     REAL NOT NULL DEFAULT 0,
        fields       INTEGER NOT NULL DEFAULT 0,
        filled       INTEGER NOT NULL DEFAULT 0,
        from_memory  INTEGER NOT NULL DEFAULT 0,
        from_model   INTEGER NOT NULL DEFAULT 0,
        asked        INTEGER NOT NULL DEFAULT 0,
        form_errors  INTEGER NOT NULL DEFAULT 0,
        outcome      TEXT NOT NULL
    );
    CREATE INDEX app_steps_job ON app_steps(user_id, job_id, id);
    CREATE INDEX app_steps_time ON app_steps(user_id, started_at);
    """,
    """
    -- The agent loop's decisions (docs/workflow/16-agent-loop.md): one row per turn.
    -- Counts only, no job text or answers.
    CREATE TABLE agent_decisions (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id     TEXT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
        at          TEXT NOT NULL,
        day         TEXT NOT NULL,
        action      TEXT NOT NULL,
        reason      TEXT NOT NULL,
        target      TEXT,
        args_json   TEXT NOT NULL DEFAULT '[]',
        state_json  TEXT NOT NULL DEFAULT '{}',
        ended_at    TEXT,
        result      TEXT,
        detail      TEXT,
        cost_usd    REAL NOT NULL DEFAULT 0
    );
    CREATE INDEX agent_decisions_day ON agent_decisions(user_id, day, id);
    """,
    """
    -- Answers about one company or one posting ("worked here before?"): kept with that job only, never reused
    -- for other jobs and not part of your reusable answers.
    ALTER TABLE answers ADD COLUMN job_only INTEGER NOT NULL DEFAULT 0;
    """,
]

# Tables holding per-user rows (used by export / delete and isolation tests).
USER_TABLES = (
    "jobs",
    "applications",
    "answers",
    "pending_questions",
    "reviews",
    "runs",
    "examples",
    "programs",
    "vectors",
    "agent_decisions",
)


MMAP_BYTES = 256 * 1024 * 1024  # more than the database needs; only what's read is mapped


def connect(path: Path) -> sqlite3.Connection:
    import contextlib
    import os

    from jobagent.config import ConfigError

    with contextlib.suppress(PermissionError):  # reported below, with the fix
        path.parent.mkdir(parents=True, exist_ok=True)
    if not os.access(path.parent, os.W_OK) or (path.exists() and not os.access(path, os.W_OK)):
        raise ConfigError(
            f"Can't write to the data folder ({path.parent}). In Docker this happens when Docker created the data "
            "folder itself: it then belongs to root and the app's user can't write to it. Stop the container, delete "
            "the empty data folder next to docker-compose.yml, create it again yourself (mkdir data), and run the "
            "command again. The setup scripts in scripts/ do this for you."
        )
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    # Read the database through memory mapping. In Docker on Windows, data/ is a 9p mount from the Windows drive
    # where plain reads are never cached: every page load re-read the whole file (1.2 s per jobs scan, 0.02 s
    # mapped). Stress-tested there against concurrent writers and checkpoints: no stale reads (2026-12-18).
    conn.execute(f"PRAGMA mmap_size = {MMAP_BYTES}")
    migrate(conn)
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    """Apply pending migrations. Returns the schema version."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for i, sql in enumerate(MIGRATIONS[version:], start=version + 1):
        with conn:
            conn.executescript(sql)
            conn.execute(f"PRAGMA user_version = {i}")
    return len(MIGRATIONS)
