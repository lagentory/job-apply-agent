"""Local time for people, UTC for storage.

Timestamps are stored in UTC (SQLite `datetime('now')`: "YYYY-MM-DD HH:MM:SS"; logs: ISO with an offset). "Today"
(the daily cap, the LLM budget, the daily report, the web UI) is your local day. Your time zone comes from, in order:
the Time zone on Settings (daily.time_zone; the web app fills it from your browser the first time you open it), TZ in
.env, else the machine's own zone (UTC in Docker).
"""

from __future__ import annotations

import os
import re
import time as _time
import zoneinfo
from datetime import UTC, date, datetime, time, timedelta

_SQL = "%Y-%m-%d %H:%M:%S"
_STARTED_TZ = os.environ.get("TZ", "")  # TZ as the process started (.env / docker-compose.yml), "" = not set
_ZONE_NAME = re.compile(r"^[A-Za-z_]+(?:/[A-Za-z0-9_+\-]+)*$")
_applied = False


def valid_time_zone(name: str) -> bool:
    """An IANA name such as 'America/Vancouver' (checked against the time zone database when one is installed)."""
    if not name or not _ZONE_NAME.match(name):
        return False
    known = zoneinfo.available_timezones()
    return name in known if known else True


def time_zone_source(saved: str) -> tuple[str, str]:
    """(zone, where it comes from): ('America/Vancouver', 'settings' | 'env'), or ('', 'none') = the machine's own."""
    if saved:
        return saved, "settings"
    if _STARTED_TZ:
        return _STARTED_TZ, "env"
    return "", "none"


def apply_time_zone(saved: str) -> str:
    """Make this process (and the commands it starts) use your time zone. Returns its source, as time_zone_source."""
    global _applied
    zone, source = time_zone_source(saved)
    if not hasattr(_time, "tzset"):  # Windows: Python can't switch zones; the machine's own zone is used
        return source
    if zone and os.environ.get("TZ") != zone:
        os.environ["TZ"] = zone
        _time.tzset()
        _applied = True
    elif not zone and _applied:  # the setting was cleared: back to how the process started
        if _STARTED_TZ:
            os.environ["TZ"] = _STARTED_TZ
        else:
            os.environ.pop("TZ", None)
        _time.tzset()
        _applied = False
    return source


def local_today(now: datetime | None = None) -> str:
    """Today's date where you are, e.g. '2026-12-08'."""
    return (now or datetime.now(UTC)).astimezone().date().isoformat()


def day_bounds_utc(day: str) -> tuple[str, str]:
    """Your local day as a UTC range [start, end) in the stored format, for `ts >= ? AND ts < ?` in SQL."""
    d = date.fromisoformat(day)
    start = datetime.combine(d, time.min).astimezone()  # local midnight (naive -> local zone)
    end = datetime.combine(d + timedelta(days=1), time.min).astimezone()
    return start.astimezone(UTC).strftime(_SQL), end.astimezone(UTC).strftime(_SQL)


def parse_utc(ts: str | datetime | None) -> datetime | None:
    """A stored timestamp as an aware datetime; one without a zone is UTC. None for empty or unreadable."""
    if ts is None or ts == "":
        return None
    if isinstance(ts, datetime):
        dt = ts
    else:
        try:
            dt = datetime.fromisoformat(str(ts).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def local_day_of(ts: str | datetime | None) -> str | None:
    dt = parse_utc(ts)
    return dt.astimezone().date().isoformat() if dt else None


def fmt_local(ts: str | datetime | None, *, seconds: bool = False) -> str:
    """A stored timestamp in your time zone, e.g. '2026-12-08 13:23 PST'. Unreadable values pass through."""
    dt = parse_utc(ts)
    if dt is None:
        return "" if ts is None else str(ts)
    local = dt.astimezone()
    # TZ_LABEL (in .env) names the zone the way you say it, e.g. "PST" for BC's year-round UTC-7, which the
    # time zone database labels "MST".
    zone = os.environ.get("TZ_LABEL") or local.tzname() or ""
    if zone and not zone.isascii():  # a localized Windows zone name: show the offset instead
        off = local.utcoffset() or timedelta(0)
        mins = int(off.total_seconds() // 60)
        zone = f"UTC{'+' if mins >= 0 else '-'}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"
    if " " in zone:  # Windows says "Pacific Standard Time": show "PST"
        zone = "".join(w[0] for w in zone.split() if w[:1].isalpha())
    return local.strftime("%Y-%m-%d %H:%M" + (":%S" if seconds else "")) + (f" {zone}" if zone else "")
