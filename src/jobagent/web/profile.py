"""The Profile tab: your profile, resume files and job targets (docs/workflow/13-profile-and-targets.md).

Job targets live in preferences.yaml under `targets:`, each complete on its own for one job site; companies to
never apply to are one shared list (docs/workflow/20-profile-settings-redesign.md). Every save validates the whole
file first and keeps a dated backup of the old one."""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from jobagent.config import EXPERIENCE_LEVELS, Preferences, _migrate_preferences
from jobagent.core.user_context import UserContext

RESUME_TYPES = (".pdf", ".docx", ".txt")
MAX_UPLOAD = 10 * 1024 * 1024
WORKPLACES = ("remote", "hybrid", "onsite")


class ProfileFormError(ValueError):
    pass


# ------------------------------------------------------------------ preferences.yaml


def read_raw(ctx: UserContext) -> dict[str, Any]:
    path = ctx.paths.preferences
    if not path.is_file():
        raise ProfileFormError("No preferences file yet: run `jobagent init` first.")
    return _migrate_preferences(yaml.safe_load(path.read_text(encoding="utf-8")) or {})


def migrate_file(ctx: UserContext) -> bool:
    """Rewrite an old-format preferences.yaml (shared `search`/`rules` blocks) in the per-target format, keeping a
    backup. True if it was rewritten."""
    path = ctx.paths.preferences
    if not path.is_file():
        return False
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if "search" not in raw and "rules" not in raw:
        return False
    write_raw(ctx, _migrate_preferences(raw))
    return True


def write_raw(ctx: UserContext, data: dict[str, Any]) -> Preferences:
    """Validate, back up the old file, write. Returns the validated preferences."""
    from pydantic import ValidationError

    try:
        prefs = Preferences.model_validate(data)
    except ValidationError as exc:
        raise ProfileFormError("; ".join(_short(e) for e in exc.errors())) from None
    path = ctx.paths.preferences
    if path.is_file():
        shutil.copy2(path, path.with_name(f"{path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}"))
    header = "# Job criteria and fixed answers for one user. Edited from the web UI's Profile tab (backups: *.bak-*).\n"
    path.write_text(header + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")
    return prefs


def _short(err: dict) -> str:
    where = ".".join(str(x) for x in err.get("loc", ()) if x != "__root__")
    msg = str(err.get("msg", "")).removeprefix("Value error, ")
    return f"{where}: {msg}" if where else msg


def _days(value: Any) -> int | None:
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    if not text.isdigit() or not 1 <= int(text) <= 90:
        raise ProfileFormError("Posted within must be a number of days from 1 to 90, or empty.")
    return int(text)


def _strings(value: Any) -> list[str]:
    items = value.splitlines() if isinstance(value, str) else list(value or [])
    return list(dict.fromkeys(str(x).strip() for x in items if str(x).strip()))


def _place(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        raw = {"name": raw}
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ProfileFormError("Every place needs a name.")
    out: dict[str, Any] = {"name": name}
    if str(raw.get("geo_id") or "").strip():
        out["geo_id"] = str(raw["geo_id"]).strip()
    kinds = raw.get("workplace_types")
    if kinds:
        bad = [k for k in kinds if k not in WORKPLACES]
        if bad:
            raise ProfileFormError(f"{name}: {', '.join(bad)} isn't remote, hybrid or onsite.")
        out["workplace_types"] = [w for w in WORKPLACES if w in kinds]
    return out


def clean_target(ctx: UserContext, raw: dict[str, Any]) -> dict[str, Any]:
    """A target from the page, checked and in the file's shape."""
    name = str(raw.get("name") or "").strip()
    if not name:
        raise ProfileFormError("Give the target a name.")
    titles = _strings(raw.get("titles"))
    if not titles:
        raise ProfileFormError("Add at least one job title.")
    places = [_place(x) for x in raw.get("locations") or []]
    if not places:
        raise ProfileFormError("Add at least one place to search.")
    resume = str(raw.get("resume") or "").strip() or None
    if resume and resume not in resume_names(ctx):
        raise ProfileFormError(f"No resume file {resume!r} in your resumes folder.")
    li = raw.get("linkedin") or {}
    experience = [x for x in _strings(li.get("experience")) if x in EXPERIENCE_LEVELS]
    skip = raw.get("skip") or {}
    salary = str(skip.get("min_salary") or "").strip().replace(",", "")
    if salary and not salary.isdigit():
        raise ProfileFormError("Minimum salary must be a whole number, or empty.")
    return {
        "name": name,
        "enabled": bool(raw.get("enabled", True)),
        "site": str(raw.get("site") or "linkedin"),
        "titles": titles,
        "locations": places,
        "posted_within_days": _days(raw.get("posted_within_days")),
        "linkedin": {"easy_apply_only": bool(li.get("easy_apply_only", True)), "experience": experience},
        "skip": {"words": _strings(skip.get("words")), "min_salary": int(salary) if salary else None},
        "resume": resume,
    }


def save_target(ctx: UserContext, original: str, raw: dict[str, Any]) -> str:
    """Add (original empty) or change a job target. Returns its name."""
    data = read_raw(ctx)
    targets = data.setdefault("targets", [])
    t = clean_target(ctx, raw)
    others = [x for x in targets if x.get("name") != original]
    if any(str(x.get("name", "")).lower() == t["name"].lower() for x in others):
        raise ProfileFormError(f"There's already a target named {t['name']!r}.")
    if original:
        at = next((i for i, x in enumerate(targets) if x.get("name") == original), None)
        if at is None:
            raise ProfileFormError(f"No target named {original!r}: reload the page.")
        targets[at] = t
    else:
        targets.append(t)
    write_raw(ctx, data)
    return t["name"]


def set_enabled(ctx: UserContext, name: str, enabled: bool) -> None:
    data = read_raw(ctx)
    t = next((x for x in data.get("targets") or [] if x.get("name") == name), None)
    if t is None:
        raise ProfileFormError(f"No target named {name!r}.")
    t["enabled"] = bool(enabled)
    write_raw(ctx, data)


def delete_target(ctx: UserContext, name: str) -> None:
    data = read_raw(ctx)
    targets = data.get("targets") or []
    if not any(x.get("name") == name for x in targets):
        raise ProfileFormError(f"No target named {name!r}.")
    if len(targets) == 1:
        raise ProfileFormError("Keep at least one target: turn it off instead.")
    data["targets"] = [x for x in targets if x.get("name") != name]
    write_raw(ctx, data)


def save_never_apply(ctx: UserContext, companies: Any) -> None:
    """Companies to never apply to, on any site, for every target."""
    data = read_raw(ctx)
    data["never_apply_to"] = _strings(companies)
    write_raw(ctx, data)


SITES = (
    {"id": "linkedin", "label": "LinkedIn", "ready": True},
    {
        "id": "indeed",
        "label": "Indeed",
        "ready": False,
        "note": "coming later: its own places, dates and apply options",
    },
)


def view(ctx: UserContext) -> dict[str, Any]:
    """What the Job targets page shows: every target in full, the shared company list and the job sites."""
    prefs = Preferences.model_validate(read_raw(ctx))
    return {
        "targets": [t.model_dump() for t in prefs.targets],
        "never_apply_to": list(prefs.never_apply_to),
        "sites": [dict(s) for s in SITES],
        "experience_levels": list(EXPERIENCE_LEVELS),
    }


# ------------------------------------------------------------------ resume files


def _is_resume(p: Path) -> bool:
    """A resume file; not the text copy an import leaves next to it (cv.docx.txt)."""
    name = p.name.lower()
    return p.is_file() and p.suffix.lower() in RESUME_TYPES and not name.endswith((".pdf.txt", ".docx.txt"))


def resume_names(ctx: UserContext) -> list[str]:
    folder = ctx.paths.resumes
    if not folder.is_dir():
        return []
    return sorted(p.name for p in folder.iterdir() if _is_resume(p))


def resume_files(ctx: UserContext) -> list[dict[str, Any]]:
    """Your uploaded resumes and the ones rendered from your profile, newest first."""
    out = []
    for sub, kind in ((ctx.paths.resumes, "uploaded"), (ctx.paths.resumes / "rendered", "rendered")):
        if not sub.is_dir():
            continue
        for p in sub.iterdir():
            if _is_resume(p):
                st = p.stat()
                out.append(
                    {
                        "name": p.name,
                        "path": str(p),
                        "kind": kind,
                        "size_kb": max(1, st.st_size // 1024),
                        "modified": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
                    }
                )
    return sorted(out, key=lambda f: f["modified"], reverse=True)


def render_status(ctx: UserContext) -> dict[str, Any]:
    """The newest resume rendered from your profile, and whether the profile or its layout changed since."""
    rendered = ctx.paths.resumes / "rendered"
    files = sorted(
        (p for p in rendered.glob("*") if p.suffix.lower() in (".pdf", ".docx")), key=lambda p: p.stat().st_mtime
    )
    pdf = next((p for p in reversed(files) if p.suffix.lower() == ".pdf"), None)
    docx = next((p for p in reversed(files) if p.suffix.lower() == ".docx"), None)
    newest = max((p.stat().st_mtime for p in (pdf, docx) if p is not None), default=None)
    inputs = [ctx.paths.profile, ctx.paths.root / "settings.toml"]
    changed = max((f.stat().st_mtime for f in inputs if f.is_file()), default=0.0)
    layout = ctx.app.resume
    return {
        "pdf": str(pdf) if pdf else None,
        "docx": str(docx) if docx else None,
        "rendered_at": datetime.fromtimestamp(newest).strftime("%Y-%m-%d %H:%M") if newest else None,
        "stale": newest is None or changed > newest,
        "layout": {"font": layout.font, "font_size": layout.font_size, "margin_in": layout.margin_in},
    }


_SAFE = re.compile(r"[^A-Za-z0-9._ -]+")


def save_upload(ctx: UserContext, filename: str, content: bytes) -> Path:
    name = _SAFE.sub("_", Path(filename or "").name).strip(" .")
    suffix = Path(name).suffix.lower()
    if suffix not in RESUME_TYPES:
        raise ProfileFormError("Upload a .pdf, .docx or .txt file.")
    if not content:
        raise ProfileFormError("The file is empty.")
    if len(content) > MAX_UPLOAD:
        raise ProfileFormError("The file is over 10 MB.")
    folder = ctx.paths.resumes
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    if path.exists():
        path = folder / f"{path.stem}-{datetime.now():%Y%m%d-%H%M%S}{suffix}"
    path.write_bytes(content)
    return path


def resume_path(ctx: UserContext, name: str) -> Path:
    """An uploaded resume by name (no paths, no other folders)."""
    if name not in resume_names(ctx):
        raise ProfileFormError(f"No resume file {name!r}.")
    return ctx.paths.resumes / name


# ------------------------------------------------------------------ profile corrections


def read_extras(ctx: UserContext) -> str:
    from jobagent.profile.extras import extras_path

    p = extras_path(ctx)
    return p.read_text(encoding="utf-8") if p.is_file() else ""


def save_extras(ctx: UserContext, text: str) -> None:
    """Check the corrections file parses and matches its schema, then save it (backup kept)."""
    from pydantic import ValidationError

    from jobagent.profile.extras import Extras, extras_path

    try:
        Extras.model_validate(yaml.safe_load(text or "") or {})
    except yaml.YAMLError as exc:
        raise ProfileFormError(f"Not valid YAML: {str(exc).splitlines()[0]}") from None
    except ValidationError as exc:
        raise ProfileFormError("; ".join(_short(e) for e in exc.errors())) from None
    p = extras_path(ctx)
    if p.is_file():
        shutil.copy2(p, p.with_name(f"{p.name}.bak-{datetime.now():%Y%m%d-%H%M%S}"))
    p.write_text(text.replace("\r\n", "\n"), encoding="utf-8")
