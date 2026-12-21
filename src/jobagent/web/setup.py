"""What still stops the agent, for the sidebar's Profile and Settings items and the Settings checklist
(docs/workflow/20-profile-settings-redesign.md §0).

Only things that block the agent count, so this never nags. Every check is a file read or a cached Chrome check:
no model is ever called. The sidebar polls this through /api/nav."""

from __future__ import annotations

import json
import threading
import time
from datetime import UTC, datetime
from typing import Any

from jobagent.core.user_context import UserContext

CHROME_TTL_S = 60
_chrome: dict[str, tuple[float, bool]] = {}
_chrome_lock = threading.Lock()


def _item(key: str, text: str, to: str, fix: str) -> dict[str, str]:
    return {"key": key, "text": text, "to": to, "fix": fix}


def _chrome_ok(cdp_url: str | None) -> bool:
    from jobagent.browser.chrome import status

    key = cdp_url or ""
    with _chrome_lock:
        hit = _chrome.get(key)
        if hit and time.monotonic() - hit[0] < CHROME_TTL_S:
            return hit[1]
    ok = bool(status(cdp_url, timeout=1.5)["ok"])
    with _chrome_lock:
        _chrome[key] = (time.monotonic(), ok)
    return ok


def forget_chrome() -> None:
    """Check Job Agent Chrome again on the next poll (after the user opens it)."""
    with _chrome_lock:
        _chrome.clear()


# ------------------------------------------------------------------ model tests


def _tests_path(ctx: UserContext):
    return ctx.paths.root / "model_tests.json"


def record_model_test(ctx: UserContext, model: str, ok: bool, message: str) -> None:
    """Remember the last test of a saved key, so a failed one shows in the sidebar until it passes."""
    path = _tests_path(ctx)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError:
        data = {}
    data[model] = {"ok": ok, "at": datetime.now(UTC).isoformat(timespec="seconds"), "message": message[:200]}
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")


def _failed_tests(ctx: UserContext) -> dict[str, dict[str, Any]]:
    path = _tests_path(ctx)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except ValueError:
        return {}
    return {m: r for m, r in data.items() if isinstance(r, dict) and not r.get("ok")}


# ------------------------------------------------------------------ the checks


def setup_items(ctx: UserContext) -> dict[str, list[dict[str, str]]]:
    from jobagent.config import load_preferences
    from jobagent.llm.roles import PROVIDER_KEY_VARS, api_key_for, provider_of

    profile: list[dict[str, str]] = []
    settings: list[dict[str, str]] = []

    try:
        prefs = load_preferences(ctx.paths.preferences)
        ready = [t for t in prefs.targets if t.enabled and t.titles and t.locations]
        if not ready:
            profile.append(
                _item(
                    "targets",
                    "No job target is turned on: the agent has nothing to search.",
                    "/profile/targets",
                    "Turn one on",
                )
            )
    except Exception:  # noqa: BLE001  any broken preferences file stops the search
        profile.append(_item("targets", "The job targets file can't be read.", "/profile/targets", "Open it"))
    if not ctx.paths.profile.is_file():
        profile.append(
            _item(
                "resume",
                "No resume yet: the agent can't judge or apply to jobs without one.",
                "/profile/resume",
                "Add your resume",
            )
        )

    missing = ctx.llm.missing()
    if missing:
        settings.append(_item("models", f"Not chosen yet: {', '.join(missing)}.", "/settings/ai", "Choose models"))
    else:
        models = list(dict.fromkeys(ctx.llm.model_for(r) for r in ("judge", "fast")))
        for provider in dict.fromkeys(provider_of(m) for m in models):
            model = next(m for m in models if provider_of(m) == provider)
            if provider in PROVIDER_KEY_VARS and not api_key_for(ctx, model):
                settings.append(_item(f"key:{provider}", f"No API key for {provider}.", "/settings/ai", "Add the key"))
        failed = _failed_tests(ctx)
        for m in models:
            if m in failed:
                settings.append(
                    _item(
                        f"test:{m}",
                        f"The last test of {m} failed ({failed[m]['at'][:16].replace('T', ' ')} UTC).",
                        "/settings/ai",
                        "Fix",
                    )
                )
    if not _chrome_ok(ctx.app.browser.cdp_url):
        settings.append(
            _item(
                "chrome",
                "Job Agent Chrome isn't reachable: open it from its desktop shortcut.",
                "/settings/browser",
                "Check",
            )
        )
    return {"profile": profile, "settings": settings}
