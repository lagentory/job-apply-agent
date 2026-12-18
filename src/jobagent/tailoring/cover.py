"""Cover letter (tech-design 12 §7): model body citing profile ids, the same code fact check per paragraph,
fixed greeting / closing / contact block, rendered with the resume renderer's blocks (DOCX + PDF)."""

from __future__ import annotations

import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

import dspy

from jobagent.config import ResumeSettings, TailoringSettings
from jobagent.core.user_context import UserContext
from jobagent.profile.schema import Profile
from jobagent.programs.base import NeedsReviewError, run_module
from jobagent.resume.render import Block, _join, to_docx, to_pdf
from jobagent.tailoring.factcheck import check_rewrite
from jobagent.tailoring.ids import item_texts, profile_with_ids

MIN_PARAGRAPHS = 2


def letter_blocks(
    profile: Profile, company: str | None, paragraphs: list[str], today: date | None = None
) -> list[Block]:
    c = profile.contact
    blocks = [Block("name", profile.name)]
    contact = _join(c.location, c.phone, c.email, c.linkedin_url)
    if contact:
        blocks.append(Block("contact", contact))
    blocks.append(Block("para", (today or date.today()).strftime("%B %d, %Y").replace(" 0", " ")))
    blocks.append(Block("para", f"Dear Hiring Team{f' at {company}' if company else ''},"))
    blocks += [Block("para", p) for p in paragraphs]
    blocks += [Block("para", "Sincerely,"), Block("para", profile.name)]
    return blocks


def write_cover_letter(
    ctx: UserContext,
    conn: sqlite3.Connection,
    *,
    lm: dspy.LM,
    profile: Profile,
    job: dict[str, Any],
    out_dir: Path,
    vocab: str,
    settings: TailoringSettings,
    resume_settings: ResumeSettings,
    notes: list[str],
    pdf: bool = True,
) -> Path | None:
    """The cover letter's path (PDF, else DOCX), or None (with a note) when too little survived the fact check."""
    texts = item_texts(profile)
    job_txt = f"Title: {job.get('title')}\nCompany: {job.get('company')}\n\n{job.get('description') or ''}"
    try:
        letter = run_module(ctx, conn, "cover_letter", lm=lm, profile=profile_with_ids(profile), job=job_txt).value
    except NeedsReviewError as exc:
        notes.append(f"cover letter: no valid answer ({exc})")
        return None
    kept: list[str] = []
    company_words = f" {(job.get('company') or '').lower()} {(job.get('title') or '').lower()} "
    for i, para in enumerate(letter.paragraphs):
        sources = [texts[s] for s in para.source_ids if s in texts]
        if not sources:
            notes.append(f"cover letter paragraph {i + 1} dropped: cites no profile item")
            continue
        # A letter may name the company and the job title; everything else must come from the profile.
        res = check_rewrite(para.text, sources, vocab + company_words, length_factor=50)
        if not res.ok:
            notes.append(f"cover letter paragraph {i + 1} dropped: {'; '.join(res.problems)}")
            continue
        kept.append(para.text.strip())
    if len(kept) < MIN_PARAGRAPHS:
        notes.append("cover letter not made: too few paragraphs passed the fact check")
        return None
    blocks = letter_blocks(profile, job.get("company"), kept)
    stem = f"{resume_settings.file_stem or profile.name.replace(' ', '-')}-Cover-Letter".replace("-Resume-", "-")
    docx = to_docx(blocks, out_dir / f"{stem}.docx", resume_settings)
    return to_pdf(blocks, out_dir / f"{stem}.pdf", resume_settings) if pdf else docx
