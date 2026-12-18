"""LinkedIn profile sync: snapshot -> ProfileNormalizer -> verify -> profile_sources/linkedin.json (tech-design 07 §7).

Like the resume import, `normalize_snapshot` has no side effects, so the CLI can show checks and the diff before
`save_sync` writes anything. profile.json is never touched here: by the user's choice the resume-based profile.json and
the LinkedIn profile are kept separate (no merge).
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field

import dspy

from jobagent.browser.pages.own_profile import LinkedInSnapshot
from jobagent.core.user_context import UserContext
from jobagent.profile.schema import ParsedResume, SourceInfo
from jobagent.profile.verify import VerifyReport, verify_resume
from jobagent.programs.base import run_module

_EMPLOYMENT = (
    r"(full-time|part-time|contract full-time|contract part-time|contract|permanent full-time|"
    r"permanent part-time|self-employed|freelance|internship|apprenticeship|seasonal|co-op|on-call)"
)
_WORKPLACE = r"(on-site|remote|hybrid)"
_LABEL = re.compile(r"^(Associated with .+|External)$")  # course labels, not facts
_SUFFIX = re.compile(rf"\s*·\s*({_EMPLOYMENT}|{_WORKPLACE})\s*$", re.I)


def coverage_text(snapshot: LinkedInSnapshot) -> str:
    """Text whose lines must all be captured: every section except skills (whose association lines like
    'Senior DevOps Developer at Fortinet' are not facts), with employment/workplace-type suffixes removed."""
    sections = {k: v for k, v in snapshot.sections.items() if k != "skills"}
    lines = LinkedInSnapshot(snapshot.profile_url, sections).text().splitlines()
    return "\n".join(_SUFFIX.sub("", ln) for ln in lines if not ln.startswith("## ") and not _LABEL.match(ln))


@dataclass
class LinkedInSync:
    snapshot: LinkedInSnapshot
    parsed: ParsedResume
    info: SourceInfo
    report: VerifyReport
    previous: ParsedResume | None
    usage: dict = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return self.previous is None or self.previous.model_dump() != self.parsed.model_dump()

    def diff(self) -> list[str]:
        if self.previous is None:
            return []
        old = json.dumps(self.previous.model_dump(), indent=2, ensure_ascii=False).splitlines()
        new = json.dumps(self.parsed.model_dump(), indent=2, ensure_ascii=False).splitlines()
        return list(difflib.unified_diff(old, new, "linkedin (last sync)", "linkedin (now)", lineterm="", n=1))


def source_path(ctx: UserContext):
    return ctx.paths.profile_sources / "linkedin.json"


def load_linkedin(ctx: UserContext) -> tuple[SourceInfo, ParsedResume] | None:
    path = source_path(ctx)
    if not path.is_file():
        return None
    doc = json.loads(path.read_text(encoding="utf-8"))
    return SourceInfo.model_validate(doc["info"]), ParsedResume.model_validate(doc["linkedin"])


def unchanged_since_last_sync(ctx: UserContext, snapshot: LinkedInSnapshot) -> bool:
    """Same scraped text as the saved sync: no need to pay for normalizing it again."""
    prev = load_linkedin(ctx)
    return prev is not None and prev[0].sha256 == hashlib.sha256(snapshot.text().encode("utf-8")).hexdigest()


def normalize_snapshot(
    ctx: UserContext, conn: sqlite3.Connection, snapshot: LinkedInSnapshot, *, lm: dspy.LM
) -> LinkedInSync:
    text = snapshot.text()
    result = run_module(ctx, conn, "profile_normalizer", lm=lm, profile_text=text)
    parsed: ParsedResume = result.value
    report = verify_resume(parsed, text)
    report.missed_lines = verify_resume(parsed, coverage_text(snapshot)).missed_lines
    info = SourceInfo(
        kind="linkedin",
        file=snapshot.profile_url,
        sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        imported_at=snapshot.captured_at,
        model=result.model,
        program_version=result.program_version,
    )
    prev = load_linkedin(ctx)
    return LinkedInSync(snapshot, parsed, info, report, prev[1] if prev else None, result.usage)


def save_sync(ctx: UserContext, sync: LinkedInSync) -> list:
    """Write the normalized source and the scraped text (kept for later fact checks)."""
    ctx.paths.profile_sources.mkdir(parents=True, exist_ok=True)
    doc = {"info": sync.info.model_dump(), "linkedin": sync.parsed.model_dump()}
    out = source_path(ctx)
    out.write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    raw = ctx.paths.profile_sources / "linkedin.txt"
    raw.write_text(sync.snapshot.text(), encoding="utf-8")
    return [out, raw]
