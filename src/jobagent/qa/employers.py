"""'Have you ever worked for <Company>?' answered from your work history, in code, with no model.

Every such question names a different company, so your earlier answers never match it word for word and it used to
come to you each time. The answer is in your approved profile: if none of the companies the question names is one
of your employers, the answer is No; if one is the same employer, Yes (citing that role). Anything less clear
(a partial name match, "any of our clients", relatives working there, a question that also asks for dates) is left
to the normal steps, which end with asking you.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from jobagent.qa.types import FormField, map_to_field, norm_text

KEY = "previously_employed_here"  # company-specific: answers stay with their job (types.company_specific)

# "worked for X", "been employed by X", "interned at X", "an employee of X", "employed at X in the past"
_ASK = re.compile(
    r"\b(?:worked|work(?:ed)?\s+previously|been\s+(?:previously\s+)?employed|employed|interned|been\s+an?\s+"
    r"(?:employee|contractor|intern|consultant))\s+(?:for|at|by|of)\s+(?P<co>[^?]+)",
    re.IGNORECASE,
)
_EMPLOYEE_OF = re.compile(
    r"\b(?:current|former|previous|past)\s+(?:or\s+(?:current|former|previous|past)\s+)?"
    r"(?:employee|contractor|intern)\s+(?:of|at)\s+(?P<co>[^?]+)",
    re.IGNORECASE,
)
# questions this rule must not answer: about other people, or asking for more than yes/no
_NOT_ABOUT_YOU = re.compile(
    r"\b(?:relatives?|family|spouse|partner|friends?|some(?:one|body)|any(?:one|body)|people|referr\w*|related\s+to)\b",
    re.IGNORECASE,
)
_ASKS_DETAILS = re.compile(r"\b(?:when|dates?|which\s+(?:role|team|office)|explain|describe|details?|why)\b", re.I)
# where the company name ends
_TAIL = re.compile(
    r"\s*(?:\(\s*as\b.*|,?\s+as\s+an?\b.*|,?\s+in\s+any\s+(?:capacity|role|form).*|,?\s+(?:before|previously|"
    r"in\s+the\s+past|at\s+any\s+(?:point|time)|ever)\b.*|,?\s+in\s+any\s+of\s+its\b.*|,?\s+including\b.*|[.;:]\s*.*)$",
    re.IGNORECASE,
)
_SPLIT = re.compile(r"\s*(?:\bor\b|\band\b|/|,|\(|\)|\bparent\s+company\b|\bany\s+of\s+its\b[^,)]*)\s*", re.IGNORECASE)
_SELF = re.compile(r"^(?:us|our\s+(?:company|organi[sz]ation|firm)|this\s+(?:company|organi[sz]ation|firm))$", re.I)
_VAGUE = re.compile(
    r"^(?:any|a|an|another|one|other|the\s+following|our|its|their)\b|\b(?:clients?|customers?|competitors?|"
    r"partners?|subsidiar(?:y|ies)|affiliates?|vendors?|agency|agencies|government)\b",
    re.IGNORECASE,
)
_SUFFIX = re.compile(
    r"\b(?:inc|incorporated|ltd|limited|llc|llp|corp|corporation|co|company|plc|gmbh|ag|sa|srl|bv|pty)\b", re.I
)


def _name(raw: str) -> str:
    """Comparable company name: lower case, no punctuation, no legal suffix, no leading 'the'."""
    n = norm_text(raw.replace("&", " and ").replace("'", "").replace("’", ""))
    n = _SUFFIX.sub(" ", n)
    n = re.sub(r"^the\s+", "", re.sub(r"\s+", " ", n).strip())
    return n


def asked_companies(question: str, job_company: str | None) -> list[str] | None:
    """The companies a "have you worked for ...?" question names, or None if it isn't one this rule can answer."""
    q = (question or "").strip()
    if not q or _NOT_ABOUT_YOU.search(q) or _ASKS_DETAILS.search(q):
        return None
    m = _ASK.search(q) or _EMPLOYEE_OF.search(q)
    if not m:
        return None
    raw = _TAIL.sub("", m.group("co")).strip(" .?!")
    if not raw:
        return None
    if _SELF.match(raw):
        return [job_company] if job_company and _name(job_company) else None
    parts = [p.strip(" .'\"") for p in _SPLIT.split(raw)]
    names = [p for p in parts if p and len(_name(p)) >= 2]
    # a company is named with a capital ("worked at scale" is not one)
    if not names or any(_VAGUE.search(p) or not re.search(r"[A-Z0-9]", p) for p in names):
        return None
    return names


def _no_option(fld: FormField) -> str | None:
    """The field's 'No' choice: plain No, or the one option that starts with No/Never ("No, never employed by X")."""
    if not fld.has_options:
        return map_to_field("No", fld)
    if plain := map_to_field("No", fld):
        return plain
    nos = [o for o in fld.options if re.match(r"^\s*(?:no|never|not)\b", o, re.IGNORECASE)]
    return nos[0] if len(nos) == 1 else None


@dataclass
class EmployerAnswer:
    value: str  # "Yes" or "No", fitted to the field
    evidence: list[str]
    reason: str


def answer_from_history(
    fld: FormField, profile: dict[str, Any] | None, job_company: str | None
) -> EmployerAnswer | None:
    """Yes or No from your work history, or None when this rule shouldn't decide (ask the usual way)."""
    if fld.field_type in ("number", "textarea"):
        return None
    if fld.has_options and _no_option(fld) is None:
        return None  # no single clear "No" choice
    names = asked_companies(fld.question, job_company)
    if not names or not profile:
        return None
    jobs = [(i, _name(str(e.get("company") or ""))) for i, e in enumerate(profile.get("experience") or [])]
    jobs = [(i, n) for i, n in jobs if n]
    if not jobs:
        return None
    for asked in names:
        want = _name(asked)
        for i, have in jobs:
            if want == have:
                value = map_to_field("Yes", fld)
                if value is None:
                    return None  # e.g. "Former employee / Former intern / ...": you pick which
                company = profile["experience"][i].get("company")
                return EmployerAnswer(value, [f"profile:experience[{i}].company"], f"You worked at {company}.")
            if f" {want} " in f" {have} " or f" {have} " in f" {want} ":
                return None  # "Match" vs "Match Group": too close to call, ask you
    value = _no_option(fld)
    if value is None:
        return None
    asked_txt = " or ".join(names)
    return EmployerAnswer(
        value,
        ["profile:experience"],
        f"{asked_txt} isn't among the {len(jobs)} employers in your work history.",
    )
