"""Your corrections and additions to the resume-based profile: data/users/<id>/profile_extras.yaml (tech-design 07 §8).

The file survives every `profile import-resume`: the profile is always resume first, then these extras, so an edit
you make here is never lost to a re-import. Entries changed or added here carry `extras:` source pointers and are
treated as facts you vouch for.

    set:                # replace a top-level field
      languages: [Chinese, English]
    update:             # change fields of exactly one entry, found by field values (case-insensitive)
      - section: activities
        match: {organization: City Chess Club}
        set: {end: August 2015}
    add:                # append list items or entries
      certifications: [AWS Certified Solutions Architect]
    remove:             # drop one entry from the resume
      - section: activities
        match: {organization: City Chess Club}
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, ValidationError

from jobagent.core.user_context import UserContext
from jobagent.profile.schema import Profile, SourceInfo

ENTRY_SECTIONS = ("experience", "education", "activities")
LIST_SECTIONS = ("summary", "skills", "certifications", "languages")
SETTABLE = ("name", "headline", "contact", *LIST_SECTIONS, "other_sections")

TEMPLATE = """\
# Your corrections and additions to the profile built from your resume.
# Applied after every `jobagent profile import-resume`; after editing run `jobagent profile apply-extras`.
#
# set:                # replace a top-level field (name, headline, contact, summary, skills, certifications,
#                     # languages, other_sections)
#   languages: [English, French]
# update:             # change fields of exactly one experience / education / activities entry
#   - section: experience
#     match: {company: Acme Corp, title: Data Engineer}
#     set: {end: March 2024}
# add:                # append items (skills, certifications, languages, summary) or entries
#   certifications: [AWS Certified Solutions Architect]
#   experience:
#     - {company: Globex, title: Consultant, start: "2012", end: "2013", bullets: [Did X.]}
"""


class ExtrasError(ValueError):
    pass


class Update(BaseModel):
    section: str
    match: dict[str, Any]
    set: dict[str, Any]


class Remove(BaseModel):
    section: str
    match: dict[str, Any]


class Extras(BaseModel):
    set: dict[str, Any] = Field(default_factory=dict)
    update: list[Update] = Field(default_factory=list)
    add: dict[str, list[Any]] = Field(default_factory=dict)
    remove: list[Remove] = Field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.set or self.update or self.add or self.remove)


def extras_path(ctx: UserContext) -> Path:
    return ctx.paths.root / "profile_extras.yaml"


def load_extras(ctx: UserContext) -> tuple[Extras, str | None]:
    """(extras, sha256 of the file) — empty extras when the file is missing or only comments."""
    path = extras_path(ctx)
    if not path.is_file():
        return Extras(), None
    raw = path.read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(raw) or {}
        extras = Extras.model_validate(data)
    except (yaml.YAMLError, ValidationError) as exc:
        raise ExtrasError(f"{path.name} is not valid: {exc}") from exc
    return extras, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _same(a: Any, b: Any) -> bool:
    return str(a).strip().casefold() == str(b).strip().casefold()


def apply_extras(profile: Profile, extras: Extras, *, sha256: str | None = None) -> Profile:
    """Return a new profile: resume facts, then your extras. Raises ExtrasError with every problem found."""
    if extras.empty:
        return profile
    data = profile.model_dump()
    problems: list[str] = []

    for key, value in extras.set.items():
        if key not in SETTABLE:
            problems.append(f"set.{key}: not a field you can set ({', '.join(SETTABLE)})")
            continue
        data[key] = value

    for i, up in enumerate(extras.update):
        where = f"update[{i}]"
        if up.section not in ENTRY_SECTIONS:
            problems.append(f"{where}: section must be one of {', '.join(ENTRY_SECTIONS)}")
            continue
        hits = [e for e in data[up.section] if all(_same(e.get(k), v) for k, v in up.match.items())]
        if len(hits) != 1:
            problems.append(f"{where}: {up.match} matches {len(hits)} {up.section} entries (need exactly 1)")
            continue
        unknown = [k for k in up.set if k not in hits[0] or k == "sources"]
        if unknown:
            problems.append(f"{where}: unknown field(s) {unknown}")
            continue
        hits[0].update(up.set)
        hits[0]["sources"].append(f"extras:{where}")

    for i, rm in enumerate(extras.remove):
        where = f"remove[{i}]"
        if rm.section not in ENTRY_SECTIONS:
            problems.append(f"{where}: section must be one of {', '.join(ENTRY_SECTIONS)}")
            continue
        keep = [e for e in data[rm.section] if not all(_same(e.get(k), v) for k, v in rm.match.items())]
        if len(data[rm.section]) - len(keep) != 1:
            problems.append(f"{where}: {rm.match} matches {len(data[rm.section]) - len(keep)} {rm.section} entries")
            continue
        data[rm.section] = keep

    for section, items in extras.add.items():
        if section in LIST_SECTIONS:
            data[section] = [*data[section], *items]
        elif section in ENTRY_SECTIONS:
            for j, item in enumerate(items):
                if not isinstance(item, dict):
                    problems.append(f"add.{section}[{j}]: must be a mapping of fields")
                    continue
                data[section].append({**item, "sources": [f"extras:add.{section}[{j}]"]})
        else:
            problems.append(f"add.{section}: cannot add to this section")

    if problems:
        raise ExtrasError("profile_extras.yaml: " + "; ".join(problems))
    try:
        out = Profile.model_validate(data)
    except ValidationError as exc:
        raise ExtrasError(f"profile_extras.yaml makes an invalid profile: {exc}") from exc
    out.source_info["extras"] = SourceInfo(
        kind="extras",
        file="profile_extras.yaml",
        sha256=sha256,
        imported_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    return out
