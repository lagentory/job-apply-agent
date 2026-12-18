"""Years of experience from work-history dates (design §4.2 "derived data"). Code only, no LLM.

A skill counts for a role if it appears in that role's title, skills line, summary or bullets.
Overlapping roles are merged, so parallel jobs are not double-counted.
"""

from __future__ import annotations

import re
from datetime import date

from jobagent.profile.schema import Profile, ProfileExperience
from jobagent.qa.types import slug

_MONTHS = {
    m: i
    for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)
}
_CURRENT = {"present", "current", "now", "today"}

Month = tuple[int, int]  # (year, month)


def parse_month(text: str | None, *, end: bool, today: date) -> Month | None:
    if not text:
        return None
    t = text.strip().lower()
    if t in _CURRENT:
        return today.year, today.month
    year = re.search(r"(19|20)\d{2}", t)
    if not year:
        return None
    month = next((n for name, n in _MONTHS.items() if re.search(rf"\b{name}", t)), None)
    return int(year.group(0)), month or (12 if end else 1)


def _span(e: ProfileExperience, today: date) -> tuple[Month, Month] | None:
    start = parse_month(e.start, end=False, today=today)
    end = parse_month("present" if e.current and not e.end else e.end, end=True, today=today)
    if start is None or end is None or end < start:
        return None
    return start, end


def _months(spans: list[tuple[Month, Month]]) -> int:
    """Total months covered, counting each month once."""
    covered: set[Month] = set()
    for (y, m), end in spans:
        while (y, m) <= end:
            covered.add((y, m))
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return len(covered)


def _role_text(e: ProfileExperience) -> str:
    return " ".join([e.title, e.summary or "", *e.bullets, *e.skills]).lower()


def _skill_names(profile: Profile) -> set[str]:
    names: set[str] = set()
    for item in [*profile.skills, *(s for e in profile.experience for s in e.skills)]:
        for part in re.split(r"[/,]| and ", item):
            part = re.sub(r"\(.*?\)", "", part).strip()
            if 1 < len(part) <= 40:
                names.add(part)
    return names


def _mentions(text: str, skill: str) -> bool:
    s = re.escape(skill.lower())
    return re.search(rf"(?<![a-z0-9]){s}(?![a-z0-9])", text) is not None


def years_by_skill(profile: Profile, today: date | None = None) -> dict[str, float]:
    """{'total': 25.1, 'python': 8.2, 'csharp': ...}: years rounded to 0.1, keyed by skill slug."""
    today = today or date.today()
    roles = [(e, sp) for e in profile.experience if (sp := _span(e, today))]
    out = {"total": round(_months([sp for _, sp in roles]) / 12, 1)}
    for name in sorted(_skill_names(profile)):
        key = slug(name)
        spans = [sp for e, sp in roles if _mentions(_role_text(e), name)]
        if key and spans:
            out[key] = max(out.get(key, 0.0), round(_months(spans) / 12, 1))
    return out


def evidence_roles(profile: Profile, skill_key: str, today: date | None = None) -> list[str]:
    """Profile pointers of the roles counted for a skill, for the answer's evidence."""
    today = today or date.today()
    if skill_key == "total":
        return [f"profile:experience[{i}]" for i, e in enumerate(profile.experience) if _span(e, today)]
    names = [n for n in _skill_names(profile) if slug(n) == skill_key]
    return [
        f"profile:experience[{i}]"
        for i, e in enumerate(profile.experience)
        if _span(e, today) and any(_mentions(_role_text(e), n) for n in names)
    ]
