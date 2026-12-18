"""Form fields, answers and the code rules around them (design §4.4)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

FieldType = Literal["text", "textarea", "number", "select", "radio", "checkbox"]
Category = Literal["sensitive", "factual_profile", "preference", "open_ended"]
AnswerSource = Literal["fixed", "history", "profile", "computed", "llm_inferred", "user"]

KEY_RE = re.compile(r"^[a-z][a-z0-9_]*(:[a-z0-9_]+)?$")

# Families answered only from preferences.yaml fixed_answers or your own approved answers. Never by a model.
SENSITIVE_ROOTS = frozenset(
    {
        "work_authorization",
        "requires_sponsorship",
        "willing_to_relocate",
        "notice_period",
        "salary_expectation",
        "current_salary",
        "gender",
        "race_ethnicity",
        "veteran_status",
        "disability_status",
        "pronouns",
        "sexual_orientation",
        "age_18_or_older",
        "criminal_record",
        "security_clearance",
    }
)
# For these, a country-qualified key (work_authorization:us) never falls back to the generic fixed answer.
COUNTRY_SPECIFIC_ROOTS = frozenset({"work_authorization", "requires_sponsorship"})
# Questions about one employer or one posting ("worked here before?", "referred by an employee?", "does this
# role's range suit you?"): an answer is reused only for the same company, never across employers.
_COMPANY_SPECIFIC_PARTS = (
    "previously",
    "referr",
    "relative",
    "family",
    "_here",
    "this_role",
    "this_job",
    "salary_range",
    "pay_range",
)


def company_specific(key: str | None) -> bool:
    return bool(key) and any(part in key for part in _COMPANY_SPECIFIC_PARTS)


_JOB_SPECIFIC_TEXT = re.compile(
    r"\b(?:worked|been employed|employed|interned)\s+(?:for|at|by|with)\s+(?:us|our\b|this company)"
    r"|\bpreviously\s+(?:applied|worked|employed|interviewed)"
    r"|\bapplied\s+(?:to|for|with)\s+(?:us|this company|our)"
    r"|\breferr(?:ed|al)\b"
    r"|\b(?:relatives?|family members?)\b.{0,80}\b(?:employ|work)"
    r"|\b(?:salary|pay|compensation)\s+range\b",
    re.IGNORECASE,
)


def job_specific(question: str, company: str | None = None, key: str | None = None) -> bool:
    """A question about one company or one posting: its answer belongs to that job only."""
    if company_specific(key) or _JOB_SPECIFIC_TEXT.search(question or ""):
        return True
    name = norm_text(company or "")
    return len(name) >= 3 and f" {name} " in f" {norm_text(question or '')} "


@dataclass(frozen=True)
class FormField:
    question: str
    field_type: FieldType = "text"
    options: tuple[str, ...] = ()
    required: bool = False

    @property
    def has_options(self) -> bool:
        return self.field_type in ("select", "radio", "checkbox") and bool(self.options)


@dataclass(frozen=True)
class JobContext:
    company: str | None = None
    title: str | None = None
    description: str | None = None
    job_id: str | None = None

    def as_text(self) -> str:
        if not (self.company or self.title or self.description):
            return "(no job context)"
        desc = (self.description or "")[:4000]
        return f"Company: {self.company or '?'}\nTitle: {self.title or '?'}\nDescription:\n{desc}"


@dataclass
class AnswerResult:
    question: str
    canonical_key: str | None
    category: Category | None
    value: str | None
    source: AnswerSource | None
    evidence: list[str] = field(default_factory=list)
    confidence: float = 0.0
    needs_user: bool = False
    auto_ok: bool = False  # may be filled without asking you
    reason: str = ""
    best_guess: str | None = None  # shown to you when needs_user
    trace: dict[str, Any] = field(default_factory=dict)  # which steps ran, model inputs for examples


def root_of(key: str) -> str:
    return key.split(":", 1)[0]


def normalize_key(raw: str) -> str:
    """Coerce a model-proposed key into `root[:qualifier]` form."""
    raw = raw.strip().lower()
    root, _, qual = raw.partition(":")
    root = re.sub(r"[^a-z0-9]+", "_", root).strip("_") or "unknown"
    if not root[0].isalpha():
        root = "q_" + root
    qual = slug(qual) if qual else ""
    return f"{root}:{qual}" if qual else root


def slug(text: str) -> str:
    t = text.lower().strip()
    t = t.replace("c#", "csharp").replace("c++", "cpp").replace(".net", "dotnet").replace("f#", "fsharp")
    t = t.replace(".", "")
    return re.sub(r"[^a-z0-9]+", "_", t).strip("_")


def norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text.lower())).strip()


_YES = {"yes", "y", "true", "1"}
_NO = {"no", "n", "false", "0"}


def map_to_field(value: Any, fld: FormField) -> str | None:
    """Fit a stored or generated value to this field. None if it can't be done safely."""
    if value is None:
        return None
    if isinstance(value, bool):
        value = "Yes" if value else "No"
    text = str(value).strip()
    if not text:
        return None
    if fld.field_type == "number":
        m = re.fullmatch(r"-?\d+(\.\d+)?", text.replace(",", ""))
        return m.group(0) if m else None
    if not fld.has_options:
        return text
    want = norm_text(text)
    for opt in fld.options:
        if norm_text(opt) == want:
            return opt
    first = want.split(" ", 1)[0] if want else ""
    if want not in _YES | _NO and first in ("yes", "no") and re.match(r"^\s*(yes|no)\b\s*[,.;:-]", text, re.I):
        want = first  # "No, I do not have a disability" -> "No"
    if want in _YES | _NO:  # "Yes" vs "Y", "true" ...
        target = _YES if want in _YES else _NO
        for opt in fld.options:
            if norm_text(opt) in target:
                return opt
    return None
