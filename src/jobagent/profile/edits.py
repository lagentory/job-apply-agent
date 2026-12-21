"""Edits made on Profile > Resume, saved as corrections (profile_extras.yaml) so they survive a re-import.

Each edit is turned into the smallest correction: a whole-field `set` for name, headline, contact and the list
sections; for an entry, an `update` of the resume's entry (or a change to the entry you added yourself), a new
`add`, or a `remove`. The profile is then rebuilt from the resume plus every correction, with backups of both files.
"""

from __future__ import annotations

import shutil
from datetime import datetime
from typing import Any

import yaml

from jobagent.core.user_context import UserContext
from jobagent.profile.extras import ENTRY_SECTIONS, LIST_SECTIONS, Extras, extras_path
from jobagent.profile.schema import Contact, ProfileActivity, ProfileEducation, ProfileExperience
from jobagent.profile.store import load_profile, rebuild_profile, save_profile

ENTRY_MODELS = {"experience": ProfileExperience, "education": ProfileEducation, "activities": ProfileActivity}
KEY_FIELDS = {
    "experience": ("company", "title", "start"),
    "education": ("school", "degree"),
    "activities": ("organization", "role"),
}
HEADER = "# Your corrections and additions to the resume profile (also written by the Resume page).\n"


class EditError(ValueError):
    pass


def _doc(ctx: UserContext) -> dict[str, Any]:
    path = extras_path(ctx)
    if not path.is_file():
        return {}
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(doc, dict):
        raise EditError("profile_extras.yaml isn't a mapping; fix it under More > Edit corrections file first.")
    return doc


def _text(v: Any) -> str | None:
    v = str(v or "").strip()
    return v or None


def _strings(v: Any) -> list[str]:
    items = v if isinstance(v, list) else str(v or "").splitlines()
    return [s for s in (str(x).strip() for x in items) if s]


def _entry(section: str, raw: dict[str, Any]) -> dict[str, Any]:
    """The entry's fields as the page sent them, cleaned; required fields checked."""
    model = ENTRY_MODELS[section]
    out: dict[str, Any] = {}
    for name in model.model_fields:
        if name == "sources" or name not in raw:
            continue
        if name in ("bullets", "skills"):
            out[name] = _strings(raw[name])
        elif name == "current":
            out[name] = bool(raw[name])
        else:
            out[name] = _text(raw[name])
    for need in [n for n, f in model.model_fields.items() if f.is_required()]:
        if not out.get(need):
            raise EditError(f"{need.replace('_', ' ').capitalize()} can't be empty.")
    return out


def _match(section: str, entry: dict[str, Any]) -> dict[str, Any]:
    return {k: entry[k] for k in KEY_FIELDS[section] if entry.get(k)}


def _added_index(section: str, entry: dict[str, Any]) -> int | None:
    """Index in add.<section> when this entry was added as a correction (not from the resume)."""
    for src in entry.get("sources") or []:
        prefix = f"extras:add.{section}["
        if src.startswith(prefix):
            return int(src[len(prefix) : -1])
    return None


def edit(ctx: UserContext, section: str, value: Any, index: int | None = None, *, remove: bool = False) -> str:
    """Apply one edit from the page. Returns a sentence for the page."""
    profile = load_profile(ctx)
    if profile is None:
        raise EditError("No profile yet: import your resume first.")
    doc = _doc(ctx)
    if section in ("name", "headline"):
        if section == "name" and not _text(value):
            raise EditError("Name can't be empty.")
        doc.setdefault("set", {})[section] = _text(value)
        said = f"{section.capitalize()} saved."
    elif section == "contact":
        raw = dict(value or {})
        contact = Contact(
            **{k: _text(raw.get(k)) for k in ("email", "phone", "location", "linkedin_url", "work_status")},
            other_urls=_strings(raw.get("other_urls")),
        )
        doc.setdefault("set", {})["contact"] = contact.model_dump(exclude_defaults=True)
        said = "Contact details saved."
    elif section in LIST_SECTIONS:
        doc.setdefault("set", {})[section] = _strings(value)
        if section in (doc.get("add") or {}):
            del doc["add"][section]  # the full list now lives in set
        said = f"{section.capitalize()} saved."
    elif section in ENTRY_SECTIONS:
        entries = [e.model_dump() for e in getattr(profile, section)]
        if index is not None and not 0 <= index < len(entries):
            raise EditError("That entry no longer exists; reload the page.")
        current = entries[index] if index is not None else None
        added = _added_index(section, current) if current else None
        adds = doc.setdefault("add", {}).setdefault(section, [])
        if remove:
            if current is None:
                raise EditError("Pick an entry to remove.")
            if added is not None:
                adds[added] = None  # keep later indexes stable; dropped below
            else:
                doc.setdefault("remove", []).append({"section": section, "match": _match(section, current)})
            said = "Removed from your resume profile."
        else:
            new = _entry(section, dict(value or {}))
            if current is None:
                adds.append({k: v for k, v in new.items() if v not in (None, [], False)})
                said = "Added to your resume profile."
            elif added is not None:
                adds[added] = {k: v for k, v in {**adds[added], **new}.items() if v not in (None, [], False)}
                said = "Saved."
            else:
                changed = {k: v for k, v in new.items() if v != current.get(k)}
                if not changed:
                    return "Nothing changed."
                doc.setdefault("update", []).append(
                    {"section": section, "match": _match(section, current), "set": changed}
                )
                said = "Saved."
        doc["add"][section] = [a for a in adds if a is not None]
        if not doc["add"][section]:
            del doc["add"][section]
        if not doc["add"]:
            del doc["add"]
    else:
        raise EditError(f"Can't edit {section!r} here.")
    _write(ctx, doc)
    return said


def _write(ctx: UserContext, doc: dict[str, Any]) -> None:
    """Check the corrections make a valid profile, then save both files (with backups)."""
    current = load_profile(ctx)
    if current is None:
        raise EditError("No profile yet: import your resume first.")
    path = extras_path(ctx)
    text = HEADER + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
    Extras.model_validate(yaml.safe_load(text) or {})  # shape check before touching anything
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    old = path.read_text(encoding="utf-8") if path.is_file() else None
    if old is not None:
        shutil.copyfile(path, path.with_name(f"{path.name}.bak-{stamp}"))
    path.write_text(text, encoding="utf-8")
    try:
        new_profile, _ = rebuild_profile(ctx)
    except ValueError as exc:  # put the old corrections back: the profile never ends up half-edited
        if old is None:
            path.unlink()
        else:
            path.write_text(old, encoding="utf-8")
        raise EditError(str(exc)) from exc
    if ctx.paths.profile.is_file():
        shutil.copyfile(ctx.paths.profile, ctx.paths.profile.with_name(f"profile.json.bak-{stamp}"))
    save_profile(ctx, new_profile)
