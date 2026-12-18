"""Resume import: extract -> ResumeParser -> verify -> profile.json (design §4.2).

`parse_resume` has no side effects, so the CLI can show the checks and the diff and
ask before `save_import` writes anything.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import dspy

from jobagent.core.user_context import UserContext
from jobagent.profile.extract import extract_text
from jobagent.profile.extras import apply_extras, load_extras
from jobagent.profile.schema import ParsedResume, Profile, SourceInfo, from_resume
from jobagent.profile.verify import VerifyReport, verify_resume
from jobagent.programs.base import run_module


@dataclass
class ResumeImport:
    file: Path
    text: str
    sha256: str
    parsed: ParsedResume
    profile: Profile
    report: VerifyReport
    previous: Profile | None
    usage: dict

    @property
    def changed(self) -> bool:
        return self.previous is None or self.previous.content() != self.profile.content()

    def diff(self) -> list[str]:
        if self.previous is None:
            return []
        old = json.dumps(self.previous.content(), indent=2, ensure_ascii=False).splitlines()
        new = json.dumps(self.profile.content(), indent=2, ensure_ascii=False).splitlines()
        return list(difflib.unified_diff(old, new, "profile.json (current)", "profile.json (new)", lineterm="", n=1))


def load_profile(ctx: UserContext) -> Profile | None:
    if not ctx.paths.profile.is_file():
        return None
    return Profile.model_validate_json(ctx.paths.profile.read_text(encoding="utf-8"))


def parse_resume(ctx: UserContext, conn: sqlite3.Connection, file: Path, *, lm: dspy.LM) -> ResumeImport:
    text = extract_text(file)
    sha = hashlib.sha256(file.read_bytes()).hexdigest()
    result = run_module(ctx, conn, "resume_parser", lm=lm, resume_text=text)
    parsed: ParsedResume = result.value
    info = SourceInfo(
        kind="resume",
        file=file.name,
        sha256=sha,
        imported_at=datetime.now(UTC).isoformat(timespec="seconds"),
        model=result.model,
        program_version=result.program_version,
    )
    return ResumeImport(
        file=file,
        text=text,
        sha256=sha,
        parsed=parsed,
        profile=with_extras(ctx, from_resume(parsed, info)),
        report=verify_resume(parsed, text),
        previous=load_profile(ctx),
        usage=result.usage,
    )


def save_import(ctx: UserContext, imp: ResumeImport) -> Path:
    """Keep a copy of the file and its text, the parsed source, and the (unreviewed) profile."""
    ctx.paths.resumes.mkdir(parents=True, exist_ok=True)
    ctx.paths.profile_sources.mkdir(parents=True, exist_ok=True)
    stored = ctx.paths.resumes / imp.file.name
    if imp.file.resolve() != stored.resolve():
        shutil.copy2(imp.file, stored)
    stored.with_suffix(stored.suffix + ".txt").write_text(imp.text, encoding="utf-8")
    source_doc = {"info": imp.profile.source_info["resume"].model_dump(), "resume": imp.parsed.model_dump()}
    (ctx.paths.profile_sources / "resume.json").write_text(
        json.dumps(source_doc, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    ctx.paths.profile.write_text(imp.profile.model_dump_json(indent=2), encoding="utf-8")
    return ctx.paths.profile


def with_extras(ctx: UserContext, profile: Profile) -> Profile:
    """Resume facts first, then the user's profile_extras.yaml (corrections survive every re-import)."""
    extras, sha = load_extras(ctx)
    return apply_extras(profile, extras, sha256=sha)


def rebuild_profile(ctx: UserContext) -> tuple[Profile, Profile | None]:
    """(profile rebuilt from the saved resume source + current extras, current profile.json). No side effects."""
    src = ctx.paths.profile_sources / "resume.json"
    if not src.is_file():
        raise ValueError("No imported resume yet. Run `jobagent profile import-resume <file>` first.")
    doc = json.loads(src.read_text(encoding="utf-8"))
    base = from_resume(ParsedResume.model_validate(doc["resume"]), SourceInfo.model_validate(doc["info"]))
    current = load_profile(ctx)
    new = with_extras(ctx, base)
    if current is not None:
        new.reviewed_at = current.reviewed_at  # extras are facts you wrote yourself
    return new, current


def save_profile(ctx: UserContext, profile: Profile) -> Path:
    ctx.paths.profile.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
    return ctx.paths.profile


def approve_profile(ctx: UserContext) -> Profile:
    profile = load_profile(ctx)
    if profile is None:
        raise ValueError("No profile yet. Run `jobagent profile import-resume <file>` first.")
    profile.reviewed_at = datetime.now(UTC).isoformat(timespec="seconds")
    ctx.paths.profile.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
    return profile
