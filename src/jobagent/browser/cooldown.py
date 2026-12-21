"""LinkedIn cool-down: when LinkedIn says to slow down, browser work waits and then tries again on its own.

A rate limit is not something you can fix by hand, so it never stops the agent. The first one pauses browser work
for 30 minutes; each further one within a day doubles the pause, up to 4 hours. A browser step that works again
resets the count. Work without the browser (matching, checks) carries on meanwhile.
"""

from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

FILE = "linkedin_cooldown.json"
FIRST_MINUTES = 30
MAX_MINUTES = 240
FORGET_AFTER = timedelta(hours=24)  # strikes older than this no longer lengthen the pause


def _now(now: datetime | None) -> datetime:
    return (now or datetime.now(UTC)).astimezone(UTC)


def _load(root: Path) -> dict:
    with contextlib.suppress(OSError, ValueError):
        d = json.loads((root / FILE).read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return d
    return {}


def start(root: Path, reason: str, now: datetime | None = None) -> datetime:
    """LinkedIn said to slow down: pause browser work. Returns when it may try again (UTC)."""
    t = _now(now)
    prev = _load(root)
    strikes = 1
    with contextlib.suppress(KeyError, ValueError, TypeError):
        if t - datetime.fromisoformat(prev["at"]) < FORGET_AFTER:
            strikes = int(prev["strikes"]) + 1
    minutes = min(MAX_MINUTES, FIRST_MINUTES * 2 ** (strikes - 1))
    until = t + timedelta(minutes=minutes)
    root.mkdir(parents=True, exist_ok=True)
    data = {"until": until.isoformat(), "at": t.isoformat(), "strikes": strikes, "minutes": minutes, "reason": reason}
    (root / FILE).write_text(json.dumps(data), encoding="utf-8")
    return until


def active(root: Path, now: datetime | None = None) -> dict | None:
    """The current cool-down ({until, reason, strikes, minutes}) or None."""
    d = _load(root)
    with contextlib.suppress(KeyError, ValueError, TypeError):
        if datetime.fromisoformat(d["until"]) > _now(now):
            return d
    return None


def clear(root: Path) -> None:
    """A browser step worked: forget past strikes (an active pause is left to run out)."""
    if (root / FILE).exists() and active(root) is None:
        with contextlib.suppress(OSError):
            (root / FILE).unlink()


def until_text(d: dict) -> str:
    """'14:35' in local time."""
    return datetime.fromisoformat(d["until"]).astimezone().strftime("%H:%M")
