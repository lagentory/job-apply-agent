"""Job search data (tech-design 11 §2)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Workplace = Literal["remote", "hybrid", "onsite"]


class JobCard(BaseModel):
    """One result from the search list."""

    job_id: str
    url: str
    title: str
    company: str
    location: str | None = None  # without the "(Remote)" suffix
    workplace_type: Workplace | None = None
    posted: str | None = None  # as shown, e.g. "Posted 3 days ago"
    salary_text: str | None = None
    easy_apply: bool = False
    already_applied: bool = False
    badges: list[str] = Field(default_factory=list)  # other lines: "Actively reviewing applicants", "Viewed", ...


class JobPosting(JobCard):
    """A card plus what the job's own page adds."""

    description: str | None = None
    employment_type: str | None = None  # "Full-time", "Contract", ...
    applicants: str | None = None  # as shown, e.g. "Over 100 applicants"
    seniority: str | None = None
