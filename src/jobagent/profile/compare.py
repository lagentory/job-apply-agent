"""Your resume profile next to your LinkedIn profile, item by item (docs/workflow/15-settings-and-linkedin.md).

Nothing here changes anything by itself. You decide per item:

- **Copy to resume profile**: the LinkedIn item is added to profile_extras.yaml (so it survives every resume
  re-import) and profile.json is rebuilt;
- **Update on LinkedIn**: `jobagent profile fill-linkedin ITEM` opens LinkedIn's edit form in Job Agent Chrome and
  fills it in; you check it and click Save there yourself;
- **Keep different**: the item is hidden from the list (differences can be on purpose).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime
from typing import Any

import yaml

from jobagent.core.user_context import UserContext
from jobagent.profile.extras import extras_path
from jobagent.profile.linkedin import load_linkedin
from jobagent.profile.schema import ParsedResume, Profile
from jobagent.profile.store import load_profile, rebuild_profile, save_profile

KINDS = ("headline", "summary", "experience", "education", "skills", "certifications", "languages")
KIND_LABELS = {
    "headline": "Headline",
    "summary": "About / summary",
    "experience": "Experience",
    "education": "Education",
    "skills": "Skills",
    "certifications": "Licenses & certifications",
    "languages": "Languages",
}


def _norm(text: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _id(kind: str, key: str) -> str:
    return hashlib.sha1(f"{kind}|{key}".encode()).hexdigest()[:12]


def ignored_path(ctx: UserContext):
    return ctx.paths.profile_sources / "linkedin-keep-different.json"


def _ignored(ctx: UserContext) -> set[str]:
    path = ignored_path(ctx)
    return set(json.loads(path.read_text(encoding="utf-8"))) if path.is_file() else set()


def _item(kind: str, key: str, status: str, label: str, resume: Any, linkedin: Any) -> dict[str, Any]:
    return {
        "id": _id(kind, key),
        "kind": kind,
        "section": KIND_LABELS[kind],
        "status": status,  # only_linkedin | only_resume | differs
        "label": label,
        "resume": resume,
        "linkedin": linkedin,
        "can_copy": linkedin is not None,
        "can_update_linkedin": resume is not None,
    }


def _exp(e: Any) -> dict[str, Any]:
    return {
        "company": e.company,
        "title": e.title,
        "location": e.location,
        "start": e.start,
        "end": e.end,
        "current": e.current,
        "summary": e.summary,
        "bullets": list(e.bullets),
        "skills": list(e.skills),
    }


def _edu(e: Any) -> dict[str, Any]:
    return {"school": e.school, "degree": e.degree, "start": e.start, "end": e.end}


def differences(profile: Profile, linkedin: ParsedResume) -> list[dict[str, Any]]:
    """Every difference between the resume profile and LinkedIn, in section order."""
    items: list[dict[str, Any]] = []
    if _norm(profile.headline) != _norm(linkedin.headline) and (profile.headline or linkedin.headline):
        items.append(_item("headline", "headline", "differs", "Headline", profile.headline, linkedin.headline))
    mine, theirs = "\n\n".join(profile.summary), "\n\n".join(linkedin.summary)
    if _norm(mine) != _norm(theirs) and (mine or theirs):
        items.append(_item("summary", "summary", "differs", "About / summary", mine or None, theirs or None))

    def exp_key(e: Any) -> str:
        return f"{_norm(e.company)}|{_norm(e.title)}"

    res_exp = {exp_key(e): e for e in profile.experience}
    li_exp = {exp_key(e): e for e in linkedin.experience}
    for key, e in li_exp.items():
        label = f"{e.title} at {e.company}"
        if key not in res_exp:
            items.append(_item("experience", key, "only_linkedin", label, None, _exp(e)))
        else:
            r = res_exp[key]
            if (_norm(r.start), _norm(r.end), _norm(r.location)) != (_norm(e.start), _norm(e.end), _norm(e.location)):
                items.append(_item("experience", key, "differs", label, _exp(r), _exp(e)))
    for key, r in res_exp.items():
        if key not in li_exp:
            items.append(_item("experience", key, "only_resume", f"{r.title} at {r.company}", _exp(r), None))

    res_edu = {_norm(e.school): e for e in profile.education}
    li_edu = {_norm(e.school): e for e in linkedin.education}
    for key, e in li_edu.items():
        if key not in res_edu:
            items.append(_item("education", key, "only_linkedin", e.school, None, _edu(e)))
        elif (_norm(res_edu[key].degree), _norm(res_edu[key].end)) != (_norm(e.degree), _norm(e.end)):
            items.append(_item("education", key, "differs", e.school, _edu(res_edu[key]), _edu(e)))
    for key, r in res_edu.items():
        if key not in li_edu:
            items.append(_item("education", key, "only_resume", r.school, _edu(r), None))

    for kind in ("skills", "certifications", "languages"):
        res_list = {_norm(x): x for x in getattr(profile, kind)}
        li_list = {_norm(x): x for x in getattr(linkedin, kind)}
        for key, x in li_list.items():
            if key and key not in res_list:
                items.append(_item(kind, key, "only_linkedin", x, None, x))
        for key, x in res_list.items():
            if key and key not in li_list:
                items.append(_item(kind, key, "only_resume", x, x, None))
    return items


def compare(ctx: UserContext) -> dict[str, Any]:
    """What the Resume page shows: when LinkedIn was last read, and the open differences."""
    synced = load_linkedin(ctx)
    profile = load_profile(ctx)
    if synced is None or profile is None:
        return {
            "synced_at": None,
            "profile_url": None,
            "items": [],
            "kept": 0,
            "ready": False,
            "missing": "LinkedIn" if synced is None else "profile",
        }
    info, linkedin = synced
    hidden = _ignored(ctx)
    items = differences(profile, linkedin)
    open_items = [i for i in items if i["id"] not in hidden]
    return {
        "synced_at": info.imported_at,
        "profile_url": info.file,
        "items": open_items,
        "kept": len(items) - len(open_items),
        "ready": True,
        "missing": None,
    }


def find(ctx: UserContext, item_id: str) -> dict[str, Any]:
    synced, profile = load_linkedin(ctx), load_profile(ctx)
    if synced is None or profile is None:
        raise ValueError("Read your LinkedIn profile and import your resume first.")
    for item in differences(profile, synced[1]):
        if item["id"] == item_id:
            return item
    raise ValueError("That difference is gone (the profile or LinkedIn changed). Refresh the list.")


def keep_different(ctx: UserContext, item_id: str, keep: bool = True) -> None:
    hidden = _ignored(ctx)
    hidden = hidden | {item_id} if keep else hidden - {item_id}
    path = ignored_path(ctx)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(hidden), indent=2), encoding="utf-8")


def reset_kept(ctx: UserContext) -> None:
    ignored_path(ctx).unlink(missing_ok=True)


# ------------------------------------------------------------------ copy into the resume profile


def _extras_doc(ctx: UserContext) -> dict[str, Any]:
    path = extras_path(ctx)
    if not path.is_file():
        return {}
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(doc, dict):
        raise ValueError("profile_extras.yaml isn't a mapping; fix it on the Resume page first.")
    return doc


def _clean(entry: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in entry.items() if v not in (None, [], "", False) or k == "current" and v}


def copy_to_profile(ctx: UserContext, item_id: str) -> str:
    """Add the LinkedIn side of one difference to profile_extras.yaml and rebuild profile.json.
    Returns what was done, for the page."""
    item = find(ctx, item_id)
    if item["linkedin"] is None:
        raise ValueError("Only on your resume: there's nothing on LinkedIn to copy.")
    doc = _extras_doc(ctx)
    kind, li = item["kind"], item["linkedin"]
    if kind == "headline":
        doc.setdefault("set", {})["headline"] = li
    elif kind == "summary":
        doc.setdefault("set", {})["summary"] = [p.strip() for p in str(li).split("\n\n") if p.strip()]
    elif kind in ("skills", "certifications", "languages"):
        doc.setdefault("add", {}).setdefault(kind, []).append(li)
    elif item["status"] == "only_linkedin":  # experience / education entry
        doc.setdefault("add", {}).setdefault(kind, []).append(_clean(li))
    else:  # differs: take LinkedIn's dates and location (experience) or degree and dates (education)
        r = item["resume"]
        if kind == "experience":
            match = {"company": r["company"], "title": r["title"]}
            new = {k: li[k] for k in ("start", "end", "location", "current") if li.get(k) != r.get(k)}
        else:
            match = {"school": r["school"]}
            new = {k: li[k] for k in ("degree", "start", "end") if li.get(k) != r.get(k)}
        doc.setdefault("update", []).append({"section": kind, "match": match, "set": new})
    path = extras_path(ctx)
    if path.is_file():
        shutil.copyfile(path, path.with_name(f"{path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}"))
    header = "# Your corrections and additions to the resume profile (also written by the Resume page).\n"
    path.write_text(header + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), encoding="utf-8")
    try:
        new_profile, current = rebuild_profile(ctx)
    except ValueError:
        raise
    if ctx.paths.profile.is_file():
        shutil.copyfile(
            ctx.paths.profile, ctx.paths.profile.with_name(f"profile.json.bak-{datetime.now():%Y%m%d-%H%M%S}")
        )
    save_profile(ctx, new_profile)
    return f"Copied to your resume profile: {item['label']}."


# ------------------------------------------------------------------ LinkedIn edit forms


def edit_form(item: dict[str, Any], profile_url: str) -> dict[str, Any]:
    """Which LinkedIn page edits this item, and the values to put there (in LinkedIn's field labels)."""
    base = profile_url.rstrip("/") + "/"
    r = item["resume"]
    kind = item["kind"]
    if kind == "headline":
        return {"url": base + "edit/intro/", "fields": [["Headline", r]], "save_note": "Click Save in the dialog."}
    if kind == "summary":
        return {"url": base + "edit/forms/summary/new/", "fields": [["About", r]]}
    if kind == "skills":
        return {"url": base + "edit/forms/skills/new/", "fields": [["Skill", r]]}
    if kind == "certifications":
        return {"url": base + "edit/forms/certification/new/", "fields": [["Name", r]]}
    if kind == "languages":
        return {"url": base + "edit/forms/language/new/", "fields": [["Language", r]]}
    if kind == "education":
        fields = [["School", r["school"]], ["Degree", r.get("degree")]]
        dates = " to ".join(x for x in (r.get("start"), r.get("end")) if x)
        if item["status"] == "differs":
            return {
                "url": base + "details/education/",
                "fields": fields,
                "dates": dates,
                "note": "Click the pencil next to this school, then change the fields below.",
            }
        return {"url": base + "edit/forms/education/new/", "fields": fields, "dates": dates}
    # experience
    description = "\n".join([*([r["summary"]] if r.get("summary") else []), *(f"• {b}" for b in r["bullets"])])
    fields = [
        ["Title", r["title"]],
        ["Company or organization", r["company"]],
        ["Location", r.get("location")],
        ["Description", description or None],
    ]
    dates = " to ".join(x for x in (r.get("start"), r.get("end") or ("Present" if r.get("current") else None)) if x)
    if item["status"] == "differs":
        return {
            "url": base + "details/experience/",
            "fields": fields,
            "dates": dates,
            "note": "Click the pencil next to this role, then change the dates and location.",
        }
    return {"url": base + "edit/forms/position/new/", "fields": fields, "dates": dates}
