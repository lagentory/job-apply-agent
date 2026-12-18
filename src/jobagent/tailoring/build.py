"""Tailor a resume (and optionally a cover letter) for one job (tech-design 12 §2).

1 select   tailor_select -> ids; unknown ids dropped, every role kept, at most max_bullets_per_role
2 rewrite  tailor_rewrite -> texts citing ids
3 check    code fact check (numbers, names, length, sources of one role), then claim_checker -> kept / reverted
4 profile  a copy of profile.json with the chosen bullets in order (rewritten where kept), skills reordered,
           summary rewritten or the chosen paragraphs; titles, employers, dates, education copied unchanged
5 render   the ATS template (doc 12 §6.1) + read-back check -> tailored/<job_id>/
6 log      change_log.json: every item with source text, rewrite, status and reason; the job's gaps

Any failure -> TailorError; apply then uses the base resume.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import dspy

from jobagent.config import ResumeSettings, TailoringSettings
from jobagent.core.user_context import UserContext
from jobagent.profile.schema import Profile
from jobagent.programs.base import NeedsReviewError, run_module
from jobagent.programs.tailor import Rewrite, Selection
from jobagent.resume.render import RenderResult, file_stem, render_resume
from jobagent.tailoring.factcheck import check_rewrite, profile_vocabulary
from jobagent.tailoring.ids import item_texts, profile_with_ids, role_of


class TailorError(RuntimeError):
    pass


@dataclass
class Change:
    kind: str  # bullet | summary
    role: str | None
    source_ids: list[str]
    source_text: str
    rewritten: str | None
    final: str
    status: str  # kept | reverted | original | dropped
    reason: str = ""


@dataclass
class TailorResult:
    job_id: str
    out_dir: Path
    resume_pdf: Path | None
    resume_docx: Path
    changes: list[Change]
    gaps: list[str]
    cover_letter: Path | None = None
    invented: int = 0  # rewrites that failed a check before being reverted (the metric's hard gate)
    cost_usd: float = 0.0
    render_ok: bool = True
    notes: list[str] = field(default_factory=list)
    rewrite_inputs: dict[str, Any] = field(default_factory=dict)  # kept so a good result can become an example

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for c in self.changes:
            out[c.status] = out.get(c.status, 0) + 1
        return out


def tailored_dir(ctx: UserContext, job_id: str) -> Path:
    return ctx.data_dir / "users" / ctx.user_id / "tailored" / re.sub(r"[^\w.-]", "_", job_id)


def job_text(job: dict[str, Any]) -> str:
    return f"Title: {job.get('title')}\nCompany: {job.get('company')}\n\n{job.get('description') or ''}"


def match_text(job: dict[str, Any]) -> str:
    m = json.loads(job["match_json"]) if job.get("match_json") else {}
    r = m.get("result") or {}
    if not r:
        return "(no match result)"
    lines = [f"Decision {r.get('decision')} ({r.get('score')}): {r.get('summary', '')}"]
    lines += [f"+ {s['point']}" for s in r.get("strengths", [])]
    lines += [f"- gap{' (must)' if g.get('must_have') else ''}: {g['requirement']}" for g in r.get("gaps", [])]
    return "\n".join(lines)


def job_gaps(job: dict[str, Any]) -> list[str]:
    m = json.loads(job["match_json"]) if job.get("match_json") else {}
    return [g["requirement"] for g in (m.get("result") or {}).get("gaps", [])]


# ------------------------------------------------------------------ steps 1-3


def clean_selection(sel: Selection, profile: Profile, max_bullets: int) -> Selection:
    """Keep only real ids; every role with bullets keeps at least its first one; cap bullets per role."""
    texts = item_texts(profile)
    bullets: dict[str, list[str]] = {}
    for i, e in enumerate(profile.experience):
        rid = f"exp{i}"
        chosen = [b for b in sel.bullets.get(rid, []) if b in texts and role_of(b) == rid]
        chosen = list(dict.fromkeys(chosen))[:max_bullets]
        if not chosen and e.bullets:
            chosen = [f"{rid}.b{j}" for j in range(min(len(e.bullets), max(1, max_bullets // 2)))]
        bullets[rid] = chosen
    summary = [s for s in dict.fromkeys(sel.summary) if s in texts and s.startswith("s")] or [
        f"s{i}" for i in range(len(profile.summary))
    ]
    skills = [s for s in dict.fromkeys(sel.skills) if s in texts and s.startswith("skill")]
    return Selection(summary=summary, bullets=bullets, skills=skills)


def _items_for_rewrite(sel: Selection, texts: dict[str, str]) -> list[dict[str, str]]:
    out = [{"id": s, "role": "summary", "text": texts[s]} for s in sel.summary]
    for rid, ids in sel.bullets.items():
        out += [{"id": b, "role": rid, "text": texts[b]} for b in ids]
    return out


def check_change(
    r: Rewrite,
    kind: str,
    texts: dict[str, str],
    allowed: set[str],
    vocab: str,
    settings: TailoringSettings,
    claim_check,
) -> tuple[Change, bool]:
    """-> (change, invented): invented = it failed a check (so it was reverted or dropped)."""
    ids = [i for i in r.source_ids if i in allowed]
    roles = {role_of(i) for i in ids}
    if (
        not ids
        or (kind == "bullet" and (len(roles) != 1 or None in roles))
        or (kind == "summary" and not all(i.startswith("s") for i in ids))
    ):
        return Change(
            kind,
            None,
            list(r.source_ids),
            "",
            r.text,
            "",
            "dropped",
            "sources missing, not selected, or from more than one role",
        ), True
    sources = [texts[i] for i in ids]
    src = " ".join(sources)
    role = roles.pop() if kind == "bullet" else None
    res = check_rewrite(r.text, sources, vocab, length_factor=settings.length_factor)
    if not res.ok:
        return Change(kind, role, ids, src, r.text, src, "reverted", "; ".join(res.problems)), True
    verdict = claim_check(src, r.text)
    if verdict is not None and not verdict.supported:
        why = "; ".join(verdict.unsupported_claims) or "claim checker: not supported"
        return Change(kind, role, ids, src, r.text, src, "reverted", f"unsupported: {why}"), True
    reason = "" if verdict is not None else "claim check unavailable; code checks passed"
    return Change(kind, role, ids, src, r.text, r.text.strip(), "kept", reason), False


# ------------------------------------------------------------------ step 4


def tailored_profile(profile: Profile, sel: Selection, changes: list[Change]) -> Profile:
    texts = item_texts(profile)
    p = profile.model_copy(deep=True)
    by_role: dict[str, list[Change]] = {}
    for c in changes:
        if c.kind == "bullet" and c.status != "dropped" and c.role:
            by_role.setdefault(c.role, []).append(c)
    for i, e in enumerate(p.experience):
        rid = f"exp{i}"
        out: list[str] = []
        used: set[str] = set()
        for c in by_role.get(rid, []):
            if not set(c.source_ids) & used:
                out.append(c.final)
                used |= set(c.source_ids)
        for b in sel.bullets.get(rid, []):  # selected but not rewritten: the original text
            if b not in used:
                out.append(texts[b])
                used.add(b)
        if out or not e.bullets:
            e.bullets = out
    summary = [c.final for c in changes if c.kind == "summary" and c.status != "dropped"]
    if summary:
        p.summary = summary
    elif sel.summary:
        p.summary = [texts[s] for s in sel.summary]
    if sel.skills:
        first = [texts[s] for s in sel.skills]
        p.skills = first + [s for s in p.skills if s not in first]  # nothing removed: ATS keywords stay
    return p


# ------------------------------------------------------------------ run


def tailor_resume(
    ctx: UserContext,
    conn: sqlite3.Connection,
    *,
    lm: dspy.LM,
    profile: Profile,
    job: dict[str, Any],
    settings: TailoringSettings,
    resume_settings: ResumeSettings,
    cover_letter: bool = False,
    pdf: bool = True,
) -> TailorResult:
    texts = item_texts(profile)
    vocab = profile_vocabulary(profile)
    jt = job_text(job)
    try:
        raw = run_module(
            ctx,
            conn,
            "tailor_select",
            lm=lm,
            profile=profile_with_ids(profile),
            job=jt,
            match=match_text(job),
            max_bullets_per_role=settings.max_bullets_per_role,
        ).value
        sel = clean_selection(raw, profile, settings.max_bullets_per_role)
        items = _items_for_rewrite(sel, texts)
        rewrites = run_module(
            ctx, conn, "tailor_rewrite", lm=lm, items=json.dumps(items, ensure_ascii=False), job=jt
        ).value
    except NeedsReviewError as exc:
        raise TailorError(str(exc)) from exc

    def claim_check(sources: str, rewritten: str):
        if re.sub(r"\W", "", sources.lower()) == re.sub(r"\W", "", rewritten.lower()):
            return None  # unchanged wording: nothing to check
        try:
            return run_module(ctx, conn, "claim_checker", lm=lm, sources=sources, rewritten=rewritten).value
        except NeedsReviewError:
            from jobagent.programs.tailor import ClaimCheck

            return ClaimCheck(supported=False, unsupported_claims=["claim checker gave no valid answer"])

    allowed = set(sel.summary) | {b for ids in sel.bullets.values() for b in ids}
    changes: list[Change] = []
    invented = 0
    for kind, group in (("summary", rewrites.summary), ("bullet", rewrites.items)):
        for r in group:
            change, bad = check_change(r, kind, texts, allowed, vocab, settings, claim_check)
            changes.append(change)
            invented += bad
    rewritten_ids = {i for c in changes if c.status != "dropped" for i in c.source_ids}
    for rid, ids in sel.bullets.items():
        for b in ids:
            if b not in rewritten_ids:
                changes.append(Change("bullet", rid, [b], texts[b], None, texts[b], "original", "not rewritten"))

    tp = tailored_profile(profile, sel, changes)
    out_dir = tailored_dir(ctx, job["job_id"])
    out_dir.mkdir(parents=True, exist_ok=True)
    rs = resume_settings.model_copy()
    if settings.file_suffix == "company" and job.get("company"):
        rs.file_stem = (
            f"{file_stem(profile, resume_settings)}-{re.sub(r'[^A-Za-z0-9]+', '-', job['company']).strip('-')}"
        )
    rendered: RenderResult = render_resume(tp, out_dir, rs, pdf=pdf)
    result = TailorResult(
        job["job_id"],
        out_dir,
        rendered.pdf,
        rendered.docx,
        changes,
        job_gaps(job),
        invented=invented,
        render_ok=rendered.ok,
    )
    if cover_letter and settings.cover_letter != "never":
        from jobagent.tailoring.cover import write_cover_letter

        result.cover_letter = write_cover_letter(
            ctx,
            conn,
            lm=lm,
            profile=profile,
            job=job,
            out_dir=out_dir,
            vocab=vocab,
            settings=settings,
            resume_settings=rs,
            notes=result.notes,
        )
    result.cost_usd = getattr(getattr(lm, "usage", None), "cost_usd", 0.0) or 0.0
    result.rewrite_inputs = {"items": json.dumps(items, ensure_ascii=False), "job": jt}
    (out_dir / "tailored_profile.json").write_text(tp.model_dump_json(indent=2), encoding="utf-8")
    save_change_log(result)
    return result


def save_change_log(result: TailorResult, extra: dict[str, Any] | None = None) -> Path:
    path = result.out_dir / "change_log.json"
    old = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data = {
        "job_id": result.job_id,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "resume_pdf": str(result.resume_pdf) if result.resume_pdf else None,
        "resume_docx": str(result.resume_docx),
        "cover_letter": str(result.cover_letter) if result.cover_letter else None,
        "render_ok": result.render_ok,
        "invented_before_revert": result.invented,
        "counts": result.counts(),
        "gaps": result.gaps,
        "notes": result.notes,
        "cost_usd": round(result.cost_usd, 4),
        "changes": [asdict(c) for c in result.changes],
        "rating": old.get("rating"),
        "rewrite_inputs": result.rewrite_inputs,
    }
    data.update(extra or {})
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def load_change_log(ctx: UserContext, job_id: str) -> dict[str, Any] | None:
    path = tailored_dir(ctx, job_id) / "change_log.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def tailored_resume_for(ctx: UserContext, job_id: str) -> Path | None:
    """The tailored PDF apply should upload, if one exists, rendered cleanly, and you didn't reject it."""
    log = load_change_log(ctx, job_id)
    if not log or not log.get("render_ok") or (log.get("rating") or {}).get("value") == "worse":
        return None
    pdf = log.get("resume_pdf")
    return Path(pdf) if pdf and Path(pdf).is_file() else None


def tailored_cover_letter_for(ctx: UserContext, job_id: str) -> Path | None:
    log = load_change_log(ctx, job_id)
    cl = (log or {}).get("cover_letter")
    return Path(cl) if cl and Path(cl).is_file() else None


# ------------------------------------------------------------------ review


def text_diff(base: Profile, tailored: Profile, settings: ResumeSettings) -> list[str]:
    """Unified diff of the two resumes' text, block by block (what an ATS would read)."""
    import difflib

    from jobagent.resume.render import layout

    def lines(p: Profile) -> list[str]:
        return [f"{'- ' if b.kind == 'bullet' else ''}{b.label}{b.text}" for b in layout(p, settings)]

    return list(difflib.unified_diff(lines(base), lines(tailored), "base resume", "tailored resume", lineterm="", n=1))


def rate(ctx: UserContext, conn: sqlite3.Connection, job_id: str, rating: str, note: str = "") -> str | None:
    """Record your rating; 'better' turns the kept rewrites into a tailor_rewrite example. Returns its id."""
    from jobagent.memory.repos import ExamplesRepo

    if rating not in ("better", "same", "worse"):
        raise ValueError("rating must be better, same or worse")
    log = load_change_log(ctx, job_id)
    if log is None:
        raise ValueError(f"No tailored resume for job {job_id}. Run `jobagent tailor {job_id}` first.")
    log["rating"] = {"value": rating, "note": note, "at": datetime.now(UTC).isoformat(timespec="seconds")}
    ex_id = None
    inputs = log.get("rewrite_inputs") or {}
    if rating == "better" and inputs.get("items"):
        kept = [c for c in log["changes"] if c["status"] == "kept"]
        gold = {
            "items": [{"source_ids": c["source_ids"], "text": c["final"]} for c in kept if c["kind"] == "bullet"],
            "summary": [{"source_ids": c["source_ids"], "text": c["final"]} for c in kept if c["kind"] == "summary"],
        }
        if gold["items"] or gold["summary"]:
            ex_id = ExamplesRepo(ctx, conn).add("tailor_rewrite", inputs, gold, "user_label")
            log["rating"]["example_id"] = ex_id
    path = tailored_dir(ctx, job_id) / "change_log.json"
    path.write_text(json.dumps(log, indent=2, ensure_ascii=False), encoding="utf-8")
    return ex_id
