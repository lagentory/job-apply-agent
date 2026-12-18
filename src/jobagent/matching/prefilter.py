"""Rule pre-filter in code (tech-design 11 §4): drop obviously excluded jobs before paying for the Matcher.

Checks run in order and the first failure wins. A rule whose job field is unknown (no salary, no seniority...)
passes: the Matcher looks at the job instead.
"""

from __future__ import annotations

import re
from typing import Any

from jobagent.config import Preferences

HOURS_PER_YEAR = 2080
_AMOUNT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*([kKmM])?")
_PERIOD = re.compile(r"/\s*(yr|year|hr|hour|mo|month|wk|week)\b", re.I)
_PER_YEAR = {
    "yr": 1,
    "year": 1,
    "hr": HOURS_PER_YEAR,
    "hour": HOURS_PER_YEAR,
    "mo": 12,
    "month": 12,
    "wk": 52,
    "week": 52,
}


def salary_top(text: str | None) -> int | None:
    """Top of a salary range as a yearly amount: '180K CAD/yr - 300K CAD/yr' -> 300000, '65 CAD/hr - 75 CAD/hr'
    -> 156000. Currency is ignored (min_salary is compared as written). None if no amount is found."""
    if not text:
        return None
    amounts = []
    for num, unit in _AMOUNT.findall(text):
        value = float(num.replace(",", ""))
        value *= {"k": 1_000, "m": 1_000_000}.get(unit.lower(), 1) if unit else 1
        amounts.append(value)
    if not amounts:
        return None
    period = _PERIOD.search(text)
    factor = _PER_YEAR[period.group(1).lower()] if period else 1
    top = max(amounts) * factor
    return int(top) if top >= 1_000 else None  # "3 days" etc. is not a salary


def seniority_slug(text: str | None) -> str | None:
    """'Mid-Senior level' -> 'mid-senior', 'Entry level' -> 'entry'."""
    if not text:
        return None
    return re.sub(r"\s+", "-", re.sub(r"\blevel\b", "", text.lower()).strip()) or None


def _words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.lower()))


def prefilter_reason(job: dict[str, Any], prefs: Preferences) -> str | None:
    """None = send the job to the Matcher; otherwise the reason it is FILTERED_OUT. `job` is a jobs-table row."""
    rules, search = prefs.rules, prefs.search
    if search.easy_apply_only and not job.get("easy_apply"):
        return "not Easy Apply"
    if job.get("already_applied"):
        return "already applied"
    company = (job.get("company") or "").strip().lower()
    for excluded in rules.exclude_companies:
        if company and company == excluded.strip().lower():
            return f"excluded company {excluded}"
    haystack = f" {_words(job.get('title') or '')} {_words(job.get('description') or '')} "
    for kw in rules.exclude_keywords:
        if kw.strip() and f" {_words(kw)} " in haystack:
            return f"excluded keyword {kw}"
    wt = job.get("workplace_type")
    if search.workplace_types and wt and wt not in search.workplace_types:
        return f"workplace {wt}"
    level = seniority_slug(job.get("seniority"))
    wanted = {seniority_slug(s) for s in rules.seniority}
    if wanted and level and level not in wanted:
        return f"seniority {job.get('seniority')}"
    top = salary_top(job.get("salary_text"))
    if rules.min_salary and top is not None and top < rules.min_salary:
        return f"salary {job.get('salary_text')} below {rules.min_salary}"
    return None
