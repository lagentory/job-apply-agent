"""Profile schema (design §4.2).

Two layers:
- `Parsed*` models: what an LLM extracts from one source (resume now, LinkedIn later).
  The model never fills provenance.
- `Profile*` models: the merged profile in `profile.json`. Each entry adds `sources`,
  pointers set by code such as `resume:experience[1]`, so tailoring and the fact check
  can trace every fact back to where it came from.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

# ------------------------------------------------------------ parsed (one source)


class Contact(BaseModel):
    email: str | None = None
    phone: str | None = None
    location: str | None = Field(None, description="City/region/country as written")
    linkedin_url: str | None = None
    other_urls: list[str] = Field(default_factory=list)
    work_status: str | None = Field(
        None, description="Citizenship / work-authorization line exactly as written, if the resume states one"
    )


class ParsedExperience(BaseModel):
    company: str
    title: str
    location: str | None = None
    start: str | None = Field(None, description="Start date exactly as written, e.g. 'November 2025'")
    end: str | None = Field(None, description="End date exactly as written, e.g. 'Present' or 'March 2024'")
    current: bool = Field(False, description="True if the end date is 'Present' or similar")
    summary: str | None = Field(None, description="Intro sentence(s) under the role that are not bullets")
    bullets: list[str] = Field(default_factory=list, description="Each bullet copied verbatim, without the marker")
    skills: list[str] = Field(default_factory=list, description="Per-role skills/technologies line, split into items")


class ParsedEducation(BaseModel):
    school: str
    degree: str | None = Field(None, description='Degree as written, e.g. "Master\'s Degree in Computer Science"')
    start: str | None = None
    end: str | None = None


class ParsedActivity(BaseModel):
    """Organizations, volunteering, projects and other non-employment entries."""

    organization: str
    role: str | None = None
    start: str | None = None
    end: str | None = None
    description: str | None = None


class ParsedResume(BaseModel):
    name: str
    headline: str | None = Field(None, description="Title line under the name")
    contact: Contact = Field(default_factory=Contact)
    summary: list[str] = Field(default_factory=list, description="Summary/profile section, one item per paragraph")
    skills: list[str] = Field(default_factory=list, description="General skills list, split into items")
    experience: list[ParsedExperience] = Field(default_factory=list, description="Newest first, as in the resume")
    education: list[ParsedEducation] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list, description="Certifications, licenses, courses")
    languages: list[str] = Field(default_factory=list)
    activities: list[ParsedActivity] = Field(default_factory=list, description="Organizations, volunteering, projects")
    other_sections: dict[str, list[str]] = Field(
        default_factory=dict, description="Any section that fits nowhere above: heading -> lines"
    )


# ------------------------------------------------------------ merged profile


class Sourced(BaseModel):
    sources: list[str] = Field(default_factory=list)


class ProfileExperience(ParsedExperience, Sourced):
    pass


class ProfileEducation(ParsedEducation, Sourced):
    pass


class ProfileActivity(ParsedActivity, Sourced):
    pass


class SourceInfo(BaseModel):
    kind: str  # "resume" | "linkedin"
    file: str | None = None
    sha256: str | None = None
    imported_at: str
    model: str | None = None
    program_version: int | None = None


class Profile(BaseModel):
    schema_version: int = 1
    name: str
    headline: str | None = None
    contact: Contact = Field(default_factory=Contact)
    summary: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    experience: list[ProfileExperience] = Field(default_factory=list)
    education: list[ProfileEducation] = Field(default_factory=list)
    certifications: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    activities: list[ProfileActivity] = Field(default_factory=list)
    other_sections: dict[str, list[str]] = Field(default_factory=dict)
    source_info: dict[str, SourceInfo] = Field(default_factory=dict)
    reviewed_at: str | None = None  # set by `jobagent profile approve`

    def content(self) -> dict[str, Any]:
        """The facts only, for diffs: no review stamp or import metadata."""
        return self.model_dump(exclude={"source_info", "reviewed_at"})


def from_resume(parsed: ParsedResume, info: SourceInfo) -> Profile:
    """Single-source profile with `resume:` pointers. ProfileMerger (LinkedIn + resume) builds on this."""
    return Profile(
        name=parsed.name,
        headline=parsed.headline,
        contact=parsed.contact,
        summary=parsed.summary,
        skills=parsed.skills,
        experience=[
            ProfileExperience(**e.model_dump(), sources=[f"resume:experience[{i}]"])
            for i, e in enumerate(parsed.experience)
        ],
        education=[
            ProfileEducation(**e.model_dump(), sources=[f"resume:education[{i}]"])
            for i, e in enumerate(parsed.education)
        ],
        certifications=parsed.certifications,
        languages=parsed.languages,
        activities=[
            ProfileActivity(**a.model_dump(), sources=[f"resume:activities[{i}]"])
            for i, a in enumerate(parsed.activities)
        ],
        other_sections=parsed.other_sections,
        source_info={"resume": info},
    )
