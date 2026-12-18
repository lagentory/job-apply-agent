"""Keep Review stocked: which undecided jobs get prepared, and how many (docs/workflow/12-review-queue.md).

The Matcher only says "apply" at score >= matching.apply_threshold, so most jobs land in "Needs your call".
Instead of leaving them on Matches, the agent prepares the best of them for Review, where you decide once
with the filled form in front of you. Two things are dynamic:

* **How many**: what can still be sent today (the daily application cap minus today's submits; or
  `daily.review_target` when set and smaller), minus what is already in Review (pending or approved, not yet
  sent), at most `daily.prepare_limit` per run.
* **How low**: the score floor starts at `daily.prepare_review_min_score` and follows your own decisions, in
  5-point bands. It goes down a band (never below `daily.review_floor_min`) unless you turned down most jobs
  that low, and goes up a band when you turned down most jobs at the floor. "Turned down" = you skipped the
  job or declined its review; "took" = you said Apply, approved it, or it was sent (or you applied yourself).
  A band needs MIN_DECISIONS of your decisions before it counts against the floor.

Best scores are always prepared first, so a lower floor only matters when the better jobs run out.
Nothing here sends anything: prepared jobs wait in Review for your approval.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from jobagent.core.user_context import UserContext

BAND = 5
MIN_DECISIONS = 5  # your decisions in a band before it can stop the floor
MIN_TAKE_RATE = 0.25  # below this share of "took", a band is "turned down"
TOOK_STATUSES = {"SUBMITTED", "APPLIED_ELSEWHERE", "APPROVED"}


@dataclass
class Band:
    low: int
    took: int = 0
    turned_down: int = 0

    @property
    def decided(self) -> int:
        return self.took + self.turned_down

    @property
    def rate(self) -> float | None:
        return self.took / self.decided if self.decided else None

    @property
    def rejected(self) -> bool:
        return self.decided >= MIN_DECISIONS and (self.rate or 0) < MIN_TAKE_RATE


@dataclass
class Floor:
    floor: float  # 0 = only Matched jobs are prepared
    start: float  # daily.prepare_review_min_score
    why: str
    bands: dict[int, Band] = field(default_factory=dict)


def _band(score: float) -> int:
    return int(score) // BAND * BAND


def your_bands(ctx: UserContext, conn: sqlite3.Connection) -> dict[int, Band]:
    """Per 5-point score band: how many jobs you took vs turned down (one vote per job)."""
    declined = {
        r[0]
        for r in conn.execute(
            "SELECT job_id FROM reviews r WHERE user_id = ? AND status = 'declined' AND id = "
            "(SELECT id FROM reviews r2 WHERE r2.user_id = r.user_id AND r2.job_id = r.job_id "
            "ORDER BY created_at DESC, id DESC LIMIT 1)",
            (ctx.user_id,),
        )
    }
    bands: dict[int, Band] = {}
    for job_id, status, score, match_json in conn.execute(
        "SELECT job_id, status, match_score, match_json FROM jobs WHERE user_id = ? AND match_score IS NOT NULL",
        (ctx.user_id,),
    ):
        label = (json.loads(match_json or "{}").get("user_label") or {}).get("decision")
        if job_id in declined or label == "skip":
            vote = "turned_down"
        elif label == "apply" or status in TOOK_STATUSES:
            vote = "took"
        else:
            continue
        b = bands.setdefault(_band(score), Band(_band(score)))
        setattr(b, vote, getattr(b, vote) + 1)
    return bands


def review_floor(ctx: UserContext, conn: sqlite3.Connection) -> Floor:
    d = ctx.app.daily
    start = float(d.prepare_review_min_score)
    if not start:
        return Floor(0, 0, "off: only jobs the Matcher said apply to are prepared")
    bands = your_bands(ctx, conn)
    lowest = min(float(d.review_floor_min), start)
    ceiling = float(ctx.app.matching.apply_threshold)
    f = start

    def rejected(low: float) -> bool:
        b = bands.get(_band(low))
        return bool(b and b.rejected)

    raised = False
    while f < ceiling and rejected(f):  # you turned down most jobs at the floor: go up
        f += BAND
        raised = True
    if not raised:
        while f - BAND >= lowest and not rejected(f - BAND):  # you haven't turned these down: go lower
            f -= BAND
    if f < start:
        stop = bands.get(_band(f - BAND))
        why = f"lowered from {start:g}: you took enough jobs scoring {f:g}-{start - 1:g}" + (
            f"; stops above {f - BAND:g}-{f - 1:g}, where you turned down {stop.turned_down} of {stop.decided}"
            if stop and stop.rejected
            else f" (never below {lowest:g})"
        )
    elif f > start:
        b = bands[_band(f - BAND)]
        why = f"raised from {start:g}: you turned down {b.turned_down} of {b.decided} jobs scoring "
        why += f"{f - BAND:g}-{f - 1:g}"
    else:
        why = f"{start:g}, your setting"
    return Floor(f, start, why, bands)


def waiting_in_review(ctx: UserContext, conn: sqlite3.Connection) -> int:
    """Jobs in Review not sent yet: waiting for you, or approved and waiting to be sent."""
    return conn.execute(
        "SELECT COUNT(DISTINCT job_id) FROM reviews WHERE user_id = ? AND status IN ('pending', 'approved')",
        (ctx.user_id,),
    ).fetchone()[0]


def sent_today(ctx: UserContext, conn: sqlite3.Connection) -> int:
    from jobagent.browser.guards import DailyCap

    return DailyCap(conn, ctx.user_id, ctx.app.run.daily_application_cap).used_today()


def review_target(ctx: UserContext, conn: sqlite3.Connection) -> int:
    """Jobs to keep in Review: what can still be sent today (the daily cap minus today's submits), or
    daily.review_target when that is set and smaller."""
    left = max(0, ctx.app.run.daily_application_cap - sent_today(ctx, conn))
    return min(ctx.app.daily.review_target, left) if ctx.app.daily.review_target else left


def slots(ctx: UserContext, conn: sqlite3.Connection) -> int:
    """How many jobs to prepare now: fill Review up to the target, at most prepare_limit per run."""
    return max(0, min(ctx.app.daily.prepare_limit, review_target(ctx, conn) - waiting_in_review(ctx, conn)))


def candidates(ctx: UserContext, conn: sqlite3.Connection, floor: float | None = None) -> list[str]:
    """Undecided Easy Apply jobs scoring at least the floor, best first, not declined before."""
    from jobagent.apply.review import ReviewsRepo

    floor = review_floor(ctx, conn).floor if floor is None else floor
    if not floor:
        return []
    declined = ReviewsRepo(ctx, conn).declined_job_ids()
    rows = conn.execute(
        f"SELECT {_COLS} FROM jobs WHERE user_id = ? AND status = 'NEEDS_REVIEW' "
        "AND easy_apply = 1 AND match_score >= ? ORDER BY CAST(match_score AS INTEGER) DESC, created_at DESC",
        (ctx.user_id, floor),
    ).fetchall()
    return [r[0] for r in _usable(ctx, rows) if r[0] not in declined]


_COLS = "job_id, posted_at, created_at, workplace_type, location, search_json"


def _usable(ctx: UserContext, rows: list) -> list:
    """Rows (_COLS) worth preparing: posted within agent.backlog_max_age_days (older ones have mostly closed),
    and with a workplace type the place that found them allows (LinkedIn's own filter lets others through)."""
    cutoff = datetime.now(UTC) - timedelta(days=ctx.app.agent.backlog_max_age_days)
    place_ok = place_check(ctx)
    out = []
    for r in rows:
        posted = posted_estimate(r[1], r[2])
        if (posted is None or posted >= cutoff) and place_ok(r[3], r[4], r[5]):
            out.append(r)
    return out


def place_check(ctx: UserContext):
    """(workplace_type, location, search_json) -> allowed? A job is allowed if the place whose search found it
    allows its workplace type, or if it lies in another of your places that does (a hybrid job in Vancouver
    found by the remote-only Canada search). Unknown types and places are allowed."""
    from jobagent.config import load_preferences

    places: dict[str, list[str]] = {}  # place label -> workplace types it allows ([] = any)
    cities: list[tuple[str, list[str]]] = []  # (city, types) to recognise a job's location
    try:
        for _, crit in load_preferences(ctx.paths.preferences).search_targets():
            for loc in crit.locations:
                types = list(crit.for_location(loc).workplace_types)
                places[loc.label()] = types
                cities.append((loc.name.split(",")[0].strip().lower(), types))
    except Exception:  # noqa: BLE001  a broken preferences file: don't leave anything out for it
        return lambda *_: True

    def ok(workplace: str | None, location: str | None, search_json: str | None) -> bool:
        if not workplace:
            return True
        try:
            found_in = (json.loads(search_json or "{}") or {}).get("location")
        except ValueError:
            found_in = None
        types = places.get(found_in) if found_in else None
        if types is None or not types or workplace in types:
            return True
        where = (location or "").lower()
        return any(city and city in where and (not t or workplace in t) for city, t in cities)

    return ok


def waiting_jobs(ctx: UserContext, conn: sqlite3.Connection) -> list[str]:
    """Every good job waiting to be prepared, best first (newer first at the same score): what the Matcher said
    apply to, then undecided ones above the floor. Not declined before, not too old. No limit."""
    from jobagent.apply.review import ReviewsRepo

    declined = ReviewsRepo(ctx, conn).declined_job_ids()
    rows = conn.execute(
        f"SELECT {_COLS} FROM jobs WHERE user_id = ? AND status = 'MATCHED' AND easy_apply = 1 "
        "ORDER BY CAST(match_score AS INTEGER) DESC, created_at DESC",
        (ctx.user_id,),
    ).fetchall()
    matched = [r[0] for r in _usable(ctx, rows) if r[0] not in declined]
    return [*matched, *(j for j in candidates(ctx, conn) if j not in matched)]


def stock(ctx: UserContext, conn: sqlite3.Connection) -> dict[str, Any]:
    """The backlog: good jobs waiting for later, and about how many days of sending that is."""
    n = len(waiting_jobs(ctx, conn))
    cap = max(1, ctx.app.run.daily_application_cap)
    return {"waiting": n, "days": round(n / cap, 1), "target": ctx.app.agent.backlog_target}


SPARES = 3  # spare jobs per slot: a closed job (found at the first step) is replaced by the next in line


def to_prepare(
    ctx: UserContext, conn: sqlite3.Connection, skip: set[str] | frozenset = frozenset(), spares: bool = False
) -> list[str]:
    """The jobs to prepare now, best first: those the Matcher said apply to, then undecided ones above the
    floor, leaving out `skip`; as many as Review has room for today (slots). With spares, up to SPARES times as
    many: run them with --limit slots, and closed ones are replaced instead of using up a slot."""
    n = slots(ctx, conn)
    if not n:
        return []
    return [j for j in waiting_jobs(ctx, conn) if j not in skip][: n * SPARES if spares else n]


def in_hours(window: str, now: datetime) -> bool:
    """now (local) inside "HH:MM-HH:MM"; a window ending before it starts runs past midnight."""
    start, end = window.split("-")
    t = now.strftime("%H:%M")
    return start <= t < end if start <= end else (t >= start or t < end)


# ------------------------------------------------------------------ posting dates (Matches sort)

_AGO = re.compile(r"(\d+)\s+(minute|hour|day|week|month|year)s?\s+ago", re.I)
_UNIT = {"minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400, "month": 30 * 86400, "year": 365 * 86400}


def posted_estimate(posted_at: str | None, created_at: str | None) -> datetime | None:
    """When the job was posted, from LinkedIn's "Posted 3 days ago" and when the agent saved it (UTC)."""
    if not created_at:
        return None
    try:
        saved = datetime.strptime(created_at[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None
    m = _AGO.search(posted_at or "")
    return saved - timedelta(seconds=int(m.group(1)) * _UNIT[m.group(2).lower()]) if m else saved
