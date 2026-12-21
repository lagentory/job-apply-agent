"""The local web UI (tech-design 17 §4): the React app (built from web-ui/, served at /app) and its JSON API
(web/api.py) for Today, Matches, Review, Questions, Applications, Runs, Reports, Profile and Settings.

Run with `jobagent ui` (127.0.0.1:8765). Only localhost host names are accepted (TrustedHostMiddleware), so a web
page elsewhere can't read it through DNS rebinding. Every change through the API needs this server's random token
in a header and, when the browser sends one, a localhost Origin, so another site can't make changes here. Each
request opens its own SQLite connection.
"""

from __future__ import annotations

import logging
import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from jobagent.config import PROJECT_ROOT
from jobagent.core.user_settings import LiveContext
from jobagent.memory.db import connect
from jobagent.web import queries
from jobagent.web.actions import Runner, Spawn
from jobagent.web.api import build_api

log = logging.getLogger("jobagent.web")

SPA = Path(__file__).parent / "spa"  # the React app, built from web-ui/ (npm run build, or the Docker build)
STATUS_NAMES = {
    "APPLIED_ELSEWHERE": "applied by you",
    "AWAITING_APPROVAL": "awaiting approval",
    "WAITING_FOR_USER": "needs your answer",
    "ANSWERED": "answered: ready to prepare",
    "NEEDS_REVIEW": "needs your call",
    "UNFINISHED": "unfinished",
}
STATUS_CLASS = {
    "SUBMITTED": "good",
    "APPROVED": "good",
    "AWAITING_APPROVAL": "info",
    "pending": "info",
    "approved": "good",
    "HELD": "muted",
    "WAITING_FOR_USER": "warn",
    "FAILED": "bad",
    "blocked": "bad",
    "failed": "bad",
    "partial": "warn",
    "budget": "warn",
    "done": "good",
    "ABANDONED": "muted",
}
LOCAL_HOSTS = ["localhost", "127.0.0.1", "[::1]", "testserver"]


def create_app(
    user_id: str, root: Path = PROJECT_ROOT, *, spawn: Spawn | None = None, spa: Path = SPA, daily_schedule: bool = True
) -> FastAPI:
    """The web UI: / opens the React app; the JSON API is under /api. daily_schedule: start the daily run at
    daily.at from this process (off with `jobagent ui --no-daily` when `jobagent worker` runs it instead)."""
    ctx = LiveContext(user_id, root)  # the Settings page reloads it in place
    try:
        from jobagent.web.profile import migrate_file

        if migrate_file(ctx):  # old shared search/rules blocks -> per-target (docs/workflow/20 §1); keeps a backup
            log.info("preferences.yaml converted to per-target job targets")
    except Exception as exc:  # noqa: BLE001  a broken file is reported on the Profile page instead
        log.warning("preferences.yaml not converted: %s", exc)
    app = FastAPI(title="Job Agent", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS)
    token = secrets.token_urlsafe(24)
    runner = Runner(ctx, spawn=spawn) if spawn else Runner(ctx)
    from jobagent.workflow.agent_loop import AgentLoop

    def _notify(n) -> None:
        from jobagent.core.notify import notifier

        notifier(ctx.app.notify, ctx.secrets.get, lambda m: None)(n)

    runner.agent = AgentLoop(runner, notify=_notify)
    if spawn is None:  # the agent loop (docs/workflow/16-agent-loop.md); when it's off, the Review refill as before
        threading.Thread(target=runner.agent.run_forever, daemon=True, name="agent-loop").start()
        if daily_schedule:  # the daily run at daily.at, in this process (workflow/schedule.py): no worker needed
            from jobagent.workflow.schedule import DailySchedule

            sched = DailySchedule(runner, log=lambda m: print(m, flush=True))
            threading.Thread(target=sched.run_forever, daemon=True, name="daily-schedule").start()
    app.state.runner, app.state.csrf = runner, token

    @contextmanager
    def db() -> Iterator:
        conn = connect(ctx.db_path)
        try:
            yield conn
        finally:
            conn.close()

    app.include_router(build_api(ctx, runner, db, token, LOCAL_HOSTS, STATUS_NAMES, STATUS_CLASS, root))

    @app.get("/", include_in_schema=False)
    def home():
        return RedirectResponse("/app/", status_code=307)

    @app.get("/app", include_in_schema=False)
    @app.get("/app/{path:path}", include_in_schema=False)
    def spa_app(path: str = ""):
        """The React app: its built files, and index.html for every page route (the app routes in the browser)."""
        base = spa.resolve()
        if path:
            f = queries.inside(base, path)
            if f is not None and f.is_file():
                cache = "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
                return FileResponse(f, headers={"Cache-Control": cache})
        index = base / "index.html"
        if not index.is_file():
            raise HTTPException(404, "The new web app isn't built: run npm run build in web-ui/, or rebuild Docker.")
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    @app.get("/files")
    def files(path: str):
        f = queries.safe_file(ctx, path)
        if f is None:
            raise HTTPException(404, "Not available")
        return FileResponse(f)

    return app
