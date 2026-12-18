"""The Profile tab: your profile, resume files and job targets (docs/workflow/13-profile-and-targets.md).

Job targets live in preferences.yaml under `targets:`; the shared `search` block holds the defaults a target
leaves empty. Every save validates the whole file first and keeps a dated backup of the old one."""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from jobagent.config import DEFAULT_TARGET, Preferences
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
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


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


def lines(text: str) -> list[str]:
    """One item per line (commas inside a line are kept: 'Vancouver, BC')."""
    return [x.strip() for x in (text or "").splitlines() if x.strip()]


def parse_location(line: str) -> str | dict[str, Any]:
    """'Canada' | 'Canada | remote' | 'Toronto, ON | geo=100025096 | remote, hybrid'."""
    parts = [p.strip() for p in line.split("|")]
    out: dict[str, Any] = {"name": parts[0]}
    for p in parts[1:]:
        if p.lower().startswith("geo="):
            out["geo_id"] = p[4:].strip()
        elif p:
            kinds = [k.strip().lower() for k in p.split(",") if k.strip()]
            bad = [k for k in kinds if k not in WORKPLACES]
            if bad:
                raise ProfileFormError(f"{line!r}: {', '.join(bad)} isn't remote, hybrid or onsite.")
            out["workplace_types"] = kinds
    return out["name"] if len(out) == 1 else out


def location_line(loc: Any) -> str:
    if isinstance(loc, str):
        return loc
    parts = [str(loc.get("name", ""))]
    if loc.get("geo_id"):
        parts.append(f"geo={loc['geo_id']}")
    if loc.get("workplace_types"):
        parts.append(", ".join(loc["workplace_types"]))
    return " | ".join(parts)


def _days(text: str) -> int | None:
    text = (text or "").strip()
    if not text:
        return None
    if not text.isdigit() or not 1 <= int(text) <= 90:
        raise ProfileFormError("Posted within must be a number of days from 1 to 90, or empty.")
    return int(text)


def _ensure_targets(data: dict[str, Any]) -> list[dict[str, Any]]:
    """First edit of a file with no targets: today's search titles become the target "Main"."""
    targets = data.setdefault("targets", [])
    if not targets and (data.get("search") or {}).get("titles"):
        targets.append({"name": DEFAULT_TARGET, "enabled": True, "titles": list(data["search"]["titles"])})
    return targets


def save_target(ctx: UserContext, original: str, form: dict[str, Any]) -> str:
    """Add (original empty) or change a job target. Returns its name."""
    data = read_raw(ctx)
    targets = _ensure_targets(data)
    name = (form.get("name") or "").strip()
    if not name:
        raise ProfileFormError("Give the target a name.")
    titles = lines(form.get("titles", ""))
    if not titles:
        raise ProfileFormError("Add at least one job title.")
    resume = (form.get("resume") or "").strip() or None
    if resume and resume not in resume_names(ctx):
        raise ProfileFormError(f"No resume file {resume!r} in your resumes folder.")
    t: dict[str, Any] = {
        "name": name,
        "enabled": bool(form.get("enabled")),
        "titles": titles,
        "locations": [parse_location(x) for x in lines(form.get("locations", ""))],
        "workplace_types": [w for w in WORKPLACES if w in (form.get("workplace_types") or [])],
        "posted_within_days": _days(form.get("posted_within_days", "")),
        "resume": resume,
    }
    t = {k: v for k, v in t.items() if v not in ([], None) or k in ("name", "titles")}
    others = [x for x in targets if x.get("name") != original]
    if any(str(x.get("name", "")).lower() == name.lower() for x in others):
        raise ProfileFormError(f"There's already a target named {name!r}.")
    if original:
        at = next((i for i, x in enumerate(targets) if x.get("name") == original), None)
        if at is None:
            raise ProfileFormError(f"No target named {original!r}: reload the page.")
        targets[at] = t
    else:
        targets.append(t)
    write_raw(ctx, data)
    return name


def delete_target(ctx: UserContext, name: str) -> None:
    data = read_raw(ctx)
    targets = _ensure_targets(data)
    if not any(x.get("name") == name for x in targets):
        raise ProfileFormError(f"No target named {name!r}.")
    if len(targets) == 1:
        raise ProfileFormError("Keep at least one target: turn it off instead.")
    data["targets"] = [x for x in targets if x.get("name") != name]
    write_raw(ctx, data)


def save_shared(ctx: UserContext, form: dict[str, Any]) -> None:
    """The defaults every target uses where it has none, and the rules every job is checked against."""
    data = read_raw(ctx)
    _ensure_targets(data)
    search = data.setdefault("search", {})
    search["locations"] = [parse_location(x) for x in lines(form.get("locations", ""))]
    if not search["locations"]:
        raise ProfileFormError("Add at least one default location.")
    search["workplace_types"] = [w for w in WORKPLACES if w in (form.get("workplace_types") or [])]
    search["posted_within_days"] = _days(form.get("posted_within_days", ""))
    search["easy_apply_only"] = True  # the agent applies through Easy Apply only
    rules = data.setdefault("rules", {})
    rules["exclude_companies"] = lines(form.get("exclude_companies", ""))
    rules["exclude_keywords"] = lines(form.get("exclude_keywords", ""))
    rules["seniority"] = lines(form.get("seniority", ""))
    salary = (form.get("min_salary") or "").strip().replace(",", "")
    if salary and not salary.isdigit():
        raise ProfileFormError("Minimum salary must be a whole number, or empty.")
    rules["min_salary"] = int(salary) if salary else None
    write_raw(ctx, data)


def view(ctx: UserContext) -> dict[str, Any]:
    """What the Profile tab shows about search: targets (as form lines) and the shared settings."""
    data = read_raw(ctx)
    prefs = Preferences.model_validate(data)
    raw_targets = list(data.get("targets") or [])
    if not raw_targets:
        raw_targets = [{"name": DEFAULT_TARGET, "enabled": True, "titles": list(prefs.search.titles), "implicit": True}]
    targets = [
        {
            "name": t.get("name"),
            "enabled": t.get("enabled", True),
            "titles": "\n".join(t.get("titles") or []),
            "locations": "\n".join(location_line(x) for x in t.get("locations") or []),
            "workplace_types": list(t.get("workplace_types") or []),
            "posted_within_days": t.get("posted_within_days") or "",
            "resume": t.get("resume") or "",
            "implicit": t.get("implicit", False),
        }
        for t in raw_targets
    ]
    search, rules = data.get("search") or {}, data.get("rules") or {}
    shared = {
        "locations": "\n".join(location_line(x) for x in search.get("locations") or []),
        "workplace_types": list(search.get("workplace_types") or []),
        "posted_within_days": search.get("posted_within_days") or "",
        "exclude_companies": "\n".join(rules.get("exclude_companies") or []),
        "exclude_keywords": "\n".join(rules.get("exclude_keywords") or []),
        "seniority": "\n".join(rules.get("seniority") or []),
        "min_salary": rules.get("min_salary") or "",
    }
    return {"targets": targets, "shared": shared}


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
