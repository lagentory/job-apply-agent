"""Settings changed on the web UI's Settings page (docs/workflow/15-settings-and-linkedin.md).

Two files in the user's folder, written only by the Settings page and read on top of everything else:

- `settings.toml`: app settings (limits, the daily run, pacing...), merged over data/config/settings.toml;
- `settings.env`: model choices and API keys; these win over .env and the environment.

The hand-edited settings.toml and .env are never rewritten. Removing a value on the page falls back to them.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from jobagent.config import (
    SETTINGS_TEMPLATE,
    AppSettings,
    _deep_merge,
    load_app_settings,
    settings_page_env,
    settings_page_toml,
)
from jobagent.core.clock import time_zone_source, valid_time_zone
from jobagent.core.user_context import UserContext, load_user_context

# ------------------------------------------------------------------ the catalog shown on the page

Field = dict[str, Any]

SECTIONS: list[dict[str, Any]] = [
    {
        "id": "limits",
        "title": "Applications and limits",
        "about": "How much the agent may do in a day, and how sure it must be.",
        "fields": [
            {
                "key": "run.mode",
                "label": "Mode",
                "kind": "select",
                "options": [
                    ["dry_run", "Dry run: fill forms, send nothing, keep nothing"],
                    ["prepare", "Prepare: fill forms and put them in Review"],
                    ["review", "Review: you approve, then it sends (recommended)"],
                    ["auto", "Auto: send without asking when every answer is safe"],
                ],
                "help": "What Apply and the daily run do with a filled form.",
            },
            {
                "key": "run.daily_application_cap",
                "label": "Applications sent per day",
                "kind": "int",
                "min": 0,
                "max": 200,
                "help": "Hard limit on submits per day; Review is kept topped up to what is still allowed today.",
            },
            {
                "key": "daily.max_cost_usd",
                "label": "Model spend per day",
                "kind": "float",
                "min": 0,
                "step": 0.25,
                "unit": "USD",
                "help": "Once today's model calls cost this much, further steps stop until tomorrow.",
            },
            {
                "key": "daily.review_target",
                "label": "Most jobs kept in Review",
                "kind": "int",
                "min": 0,
                "help": "0 = what can still be sent today (the daily limit minus today's submits).",
            },
            {
                "key": "daily.review_floor_min",
                "label": "Lowest score prepared for Review",
                "kind": "float",
                "min": 0,
                "max": 100,
                "help": "The score floor follows your decisions but never goes below this.",
            },
            {
                "key": "matching.apply_threshold",
                "label": "Score the Matcher needs for “apply”",
                "kind": "int",
                "min": 0,
                "max": 100,
            },
            {
                "key": "apply.approval_expiry_days",
                "label": "An approval is used within",
                "kind": "float",
                "min": 0.5,
                "unit": "days",
                "help": "After this, an approved application goes back to Review.",
            },
            {
                "key": "apply.auto_approve_above",
                "label": "Approve without me when the score is above",
                "kind": "int",
                "min": 0,
                "max": 100,
                "help": "Prepared applications scoring above this go straight to “approved, waiting to send”, unless "
                "something on them is flagged for you to check. 0 = every application waits for you in Review.",
            },
            {
                "key": "apply.allow_generated_text_auto",
                "label": "Auto mode may send model-written text answers",
                "kind": "bool",
            },
        ],
    },
    {
        "id": "agent",
        "title": "Agent",
        "about": "The agent works all day towards sending the daily limit under the daily budget, and stops only "
        "when it needs you.",
        "fields": [
            {
                "key": "agent.enabled",
                "label": "Work all day",
                "kind": "bool",
                "help": "Off: only the daily run and the Review refill, as before.",
            },
            {"key": "agent.hours", "label": "Working hours", "kind": "hours", "help": "Local time, e.g. 09:00-21:00."},
            {
                "key": "agent.search_cooldown_minutes",
                "label": "Search each job target at most every",
                "kind": "int",
                "min": 30,
                "unit": "minutes",
                "help": "The 09:00 daily search counts.",
            },
            {
                "key": "agent.max_searches_per_day",
                "label": "Extra searches per day",
                "kind": "int",
                "min": 0,
                "help": "All job targets together, on top of the 09:00 search. More searches find more jobs but mean "
                "more LinkedIn activity.",
            },
            {
                "key": "agent.max_search_pages",
                "label": "Deepest search",
                "kind": "int",
                "min": 1,
                "max": 10,
                "unit": "pages",
                "help": "When a search finds nothing new, the next one goes a page deeper, up to this.",
            },
            {
                "key": "agent.budget_reserve_usd",
                "label": "Budget kept for sending",
                "kind": "float",
                "min": 0,
                "unit": "USD",
                "help": "Never spent on matching, preparing or learning, so approved applications can always be sent.",
            },
            {
                "key": "agent.retry_failed",
                "label": "Retry failed applications once",
                "kind": "bool",
                "help": "Form problems only; not closed jobs, CAPTCHAs or jobs without Easy Apply.",
            },
            {
                "key": "agent.backlog_target",
                "label": "Good jobs to keep in stock",
                "kind": "int",
                "min": 0,
                "help": "Keep finding and matching jobs (not preparing them) until this many good ones wait for "
                "later days, also after today's goal is met. Uses the daily searches and budget. 0 = off.",
            },
            {
                "key": "agent.backlog_max_age_days",
                "label": "Leave out jobs posted more than",
                "kind": "int",
                "min": 1,
                "unit": "days ago",
                "help": "Older postings have mostly closed; they aren't prepared or counted in stock.",
            },
            {
                "key": "agent.wide_search_days",
                "label": "Wider search looks back",
                "kind": "int",
                "min": 1,
                "max": 30,
                "unit": "days",
                "help": "Searches look at the past 24 hours; when most results are jobs already found, the next "
                "search of that target looks back this far instead.",
            },
        ],
    },
    {
        "id": "daily",
        "title": "Daily run",
        "about": "The run the worker starts every day: search, match, prepare, send what you approved.",
        "fields": [
            {
                "key": "daily.time_zone",
                "label": "Time zone",
                "kind": "text",
                "placeholder": "America/Vancouver",
                "help": "Your time zone: 'today', the start time and working hours follow it. Empty: your "
                "browser's zone is filled in the first time you open the app.",
            },
            {"key": "daily.at", "label": "Daily run starts at", "kind": "time", "help": "In your time zone."},
            {"key": "daily.weekdays_only", "label": "Weekdays only", "kind": "bool"},
            {
                "key": "daily.jitter_minutes",
                "label": "Random delay up to",
                "kind": "int",
                "min": 0,
                "max": 120,
                "unit": "minutes",
            },
            {
                "key": "daily.discover_limit",
                "label": "New jobs saved per run",
                "kind": "int",
                "min": 0,
                "help": "0 = skip searching.",
            },
            {"key": "daily.discover_max_pages", "label": "Result pages per daily search", "kind": "int", "min": 1},
            {"key": "daily.prepare_limit", "label": "Applications prepared per run", "kind": "int", "min": 0},
            {
                "key": "daily.auto_prepare_minutes",
                "label": "Refill Review every",
                "kind": "int",
                "min": 0,
                "unit": "minutes",
                "help": "0 = only the daily run prepares.",
            },
            {
                "key": "daily.auto_prepare_hours",
                "label": "Refill Review between",
                "kind": "hours",
                "help": "Local time, e.g. 08:00-21:00.",
            },
            {
                "key": "daily.learn_after_labels",
                "label": "Re-learn the Matcher after",
                "kind": "int",
                "min": 0,
                "unit": "decisions",
                "help": "0 = never by itself.",
            },
            {
                "key": "daily.tailor_limit",
                "label": "Tailored resumes per run",
                "kind": "int",
                "min": 0,
                "help": "0 = off.",
            },
            {
                "key": "daily.chrome_wait_minutes",
                "label": "Wait for Job Agent Chrome up to",
                "kind": "int",
                "min": 0,
                "unit": "minutes",
            },
            {
                "key": "daily.bench_weekday",
                "label": "Weekly eval bench on",
                "kind": "select",
                "options": [
                    ["", "Never"],
                    ["mon", "Monday"],
                    ["tue", "Tuesday"],
                    ["wed", "Wednesday"],
                    ["thu", "Thursday"],
                    ["fri", "Friday"],
                    ["sat", "Saturday"],
                    ["sun", "Sunday"],
                ],
            },
            {
                "key": "daily.bench_max_cost_usd",
                "label": "Weekly bench budget",
                "kind": "float",
                "min": 0,
                "step": 0.1,
                "unit": "USD",
            },
        ],
    },
    {
        "id": "answers",
        "title": "Answers and tailoring",
        "about": "When the agent answers a question itself, and how it tailors your resume.",
        "fields": [
            {
                "key": "qa.auto_confidence",
                "label": "Answer by itself when at least this sure",
                "kind": "float",
                "min": 0,
                "max": 1,
                "step": 0.05,
                "help": "Below this, the question comes to you.",
            },
            {
                "key": "qa.memory_similarity",
                "label": "Show a past answer when this similar",
                "kind": "float",
                "min": 0,
                "max": 1,
                "step": 0.05,
            },
            {"key": "tailoring.enabled", "label": "Use a tailored resume when one exists", "kind": "bool"},
            {
                "key": "tailoring.max_bullets_per_role",
                "label": "Bullets per role in a tailored resume",
                "kind": "int",
                "min": 1,
            },
            {
                "key": "tailoring.cover_letter",
                "label": "Cover letter",
                "kind": "select",
                "options": [["when_asked", "When the form asks for one"], ["never", "Never"]],
            },
            {
                "key": "tailoring.file_suffix",
                "label": "Tailored file name",
                "kind": "select",
                "options": [["company", "Name-Resume-Company.pdf"], ["none", "Name-Resume.pdf"]],
            },
        ],
    },
    {
        "id": "browser",
        "title": "Browser and pacing",
        "about": "How fast the agent moves in Job Agent Chrome. Slower looks more like a person.",
        "fields": [
            {
                "key": "run.min_action_delay_s",
                "label": "Shortest pause between actions",
                "kind": "float",
                "min": 0,
                "step": 0.5,
                "unit": "s",
            },
            {
                "key": "run.max_action_delay_s",
                "label": "Longest pause between actions",
                "kind": "float",
                "min": 0,
                "step": 0.5,
                "unit": "s",
            },
            {
                "key": "browser.navigation_timeout_s",
                "label": "Page load timeout",
                "kind": "float",
                "min": 5,
                "unit": "s",
            },
        ],
    },
    {
        "id": "resume",
        "title": "Rendered resume",
        "about": "The look of the resume rendered from your profile.",
        "fields": [
            {"key": "resume.font", "label": "Font", "kind": "text"},
            {
                "key": "resume.font_size",
                "label": "Font size",
                "kind": "float",
                "min": 8,
                "max": 14,
                "step": 0.5,
                "unit": "pt",
            },
            {
                "key": "resume.margin_in",
                "label": "Margins",
                "kind": "float",
                "min": 0.3,
                "max": 1.5,
                "step": 0.1,
                "unit": "in",
            },
        ],
    },
    {
        "id": "notify",
        "title": "Notifications",
        "about": "When a daily run ends or LinkedIn needs you.",
        "fields": [
            {
                "key": "notify.channels",
                "label": "Channels",
                "kind": "multi",
                "options": [
                    ["auto", "Automatic (every channel set up below)"],
                    ["ntfy", "ntfy"],
                    ["telegram", "Telegram"],
                    ["toast", "Windows toast (not in Docker)"],
                ],
                "help": "None ticked = off.",
            },
            {
                "key": "notify.when",
                "label": "Notify",
                "kind": "select",
                "options": [["always", "After every run"], ["needs_you", "Only when something needs you"]],
            },
        ],
    },
]

# How the Settings page is laid out (docs/workflow/20-profile-settings-redesign.md §3): five pages, each a list of
# options. The first four hold what most people change; every fine-tuning option is on Advanced, under a small
# heading. Appearance, models and keys, and Job Agent Chrome are drawn by the page itself. resume.* lives on
# Profile > Resume.
PAGES: list[dict[str, Any]] = [
    {
        "id": "general",
        "label": "General",
        "about": "How the app looks, when the agent works, and when it tells you.",
        "sections": [
            {
                "title": "Schedule",
                "fields": [
                    "daily.time_zone",
                    "agent.hours",
                    "agent.enabled",
                    "daily.at",
                    "daily.weekdays_only",
                    "daily.jitter_minutes",
                ],
            },
            {"title": "Notifications", "fields": ["notify.channels", "notify.when"]},
        ],
    },
    {
        "id": "ai",
        "label": "AI models",
        "about": "The models the agent uses, the accounts that pay for them, and what it may spend.",
        "sections": [
            {
                "title": "Spending",
                "fields": ["daily.max_cost_usd", "agent.budget_reserve_usd", "daily.bench_max_cost_usd"],
            }
        ],
    },
    {
        "id": "agent",
        "label": "Agent",
        "about": "How many applications go out, which need you, how it searches, and what is made for each job.",
        "sections": [
            {
                "title": "Applying",
                "fields": [
                    "run.mode",
                    "run.daily_application_cap",
                    "apply.auto_approve_above",
                    "apply.approval_expiry_days",
                    "agent.retry_failed",
                ],
            },
            {"title": "Review", "fields": ["daily.review_target", "matching.apply_threshold"]},
            {
                "title": "Answers",
                "fields": ["qa.auto_confidence", "qa.memory_similarity", "apply.allow_generated_text_auto"],
            },
            {
                "title": "Searching",
                "fields": [
                    "agent.search_cooldown_minutes",
                    "agent.max_searches_per_day",
                    "agent.max_search_pages",
                    "daily.discover_max_pages",
                    "daily.discover_limit",
                ],
            },
            {
                "title": "Tailoring",
                "fields": [
                    "tailoring.enabled",
                    "tailoring.cover_letter",
                    "tailoring.max_bullets_per_role",
                    "tailoring.file_suffix",
                    "daily.tailor_limit",
                ],
            },
        ],
    },
    {
        "id": "browser",
        "label": "Browser",
        "about": "The Chrome window the agent works in, and how fast it moves there.",
        "sections": [
            {
                "title": "Pacing",
                "fields": [
                    "run.min_action_delay_s",
                    "run.max_action_delay_s",
                    "browser.navigation_timeout_s",
                    "daily.chrome_wait_minutes",
                ],
            },
        ],
    },
    {
        "id": "advanced",
        "label": "Advanced",
        "about": "Fine-tuning. The defaults work for most people; Reset puts any option back.",
        "sections": [
            {
                "title": "Keeping a backlog",
                "fields": [
                    "daily.review_floor_min",
                    "agent.backlog_target",
                    "agent.backlog_max_age_days",
                    "agent.wide_search_days",
                ],
            },
            {
                "title": "Daily run",
                "fields": [
                    "daily.prepare_limit",
                    "daily.auto_prepare_minutes",
                    "daily.auto_prepare_hours",
                    "daily.learn_after_labels",
                    "daily.bench_weekday",
                ],
            },
        ],
    },
]


MODEL_FIELDS: list[Field] = [
    {"key": "JOBAGENT_LLM_JUDGE", "label": "Main model", "help": "Matching, answers, tailoring. provider/model"},
    {"key": "JOBAGENT_LLM_FAST", "label": "Fast model", "help": "Classifying questions. provider/model"},
    {"key": "JOBAGENT_LLM_TEACHER", "label": "Teacher model", "help": "Optimizers; empty = the main model"},
    {"key": "JOBAGENT_OPTIMIZER_MAX_BUDGET_USD", "label": "Optimizer budget (USD per run)", "help": ""},
]
SECRET_FIELDS: list[Field] = [
    {"key": "ANTHROPIC_API_KEY", "label": "Anthropic API key", "provider": "anthropic", "secret": True},
    {"key": "OPENAI_API_KEY", "label": "OpenAI API key", "provider": "openai", "secret": True},
    {"key": "GEMINI_API_KEY", "label": "Google Gemini API key", "provider": "gemini", "secret": True},
    {"key": "DEEPSEEK_API_KEY", "label": "DeepSeek API key", "provider": "deepseek", "secret": True},
    {"key": "OPENROUTER_API_KEY", "label": "OpenRouter API key", "provider": "openrouter", "secret": True},
    {"key": "GROQ_API_KEY", "label": "Groq API key", "provider": "groq", "secret": True},
    {"key": "XAI_API_KEY", "label": "xAI API key", "provider": "xai", "secret": True},
    {"key": "NOTIFY_URL", "label": "ntfy topic URL", "secret": False},
    {"key": "TELEGRAM_BOT_TOKEN", "label": "Telegram bot token", "secret": True},
    {"key": "TELEGRAM_CHAT_ID", "label": "Telegram chat id", "secret": False},
]
ENV_KEYS = {f["key"] for f in MODEL_FIELDS + SECRET_FIELDS}
READ_ONLY_ENV = [  # set where the container starts (.env / docker-compose.yml); shown, not changed here
    ("JOBAGENT_CDP_URL", "Job Agent Chrome address"),
    ("JOBAGENT_EMBEDDINGS", "Embedding model"),
]
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


class SettingsError(ValueError):
    pass


# ------------------------------------------------------------------ reading


def _get(data: dict[str, Any], key: str) -> Any:
    cur: Any = data
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set(data: dict[str, Any], key: str, value: Any) -> None:
    parts = key.split(".")
    cur = data
    for part in parts[:-1]:
        cur = cur.setdefault(part, {})
    cur[parts[-1]] = value


def _unset(data: dict[str, Any], key: str) -> None:
    parts = key.split(".")
    cur = data
    for part in parts[:-1]:
        if part not in cur:
            return
        cur = cur[part]
    cur.pop(parts[-1], None)
    if not cur and len(parts) > 1:
        _unset(data, ".".join(parts[:-1]))


def read_overrides(ctx: UserContext) -> dict[str, Any]:
    path = settings_page_toml(ctx.data_dir, ctx.user_id)
    return tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def read_page_env(ctx: UserContext) -> dict[str, str]:
    from dotenv import dotenv_values

    path = settings_page_env(ctx.data_dir, ctx.user_id)
    return {k: v for k, v in dotenv_values(path).items() if v} if path.is_file() else {}


def mask(value: str) -> str:
    return "set" if len(value) < 10 else f"set, ends in …{value[-4:]}"


def default_settings(ctx: UserContext) -> AppSettings:
    """What the agent runs with when nothing is changed on the Settings page: data/config/settings.toml, else
    the shipped template, then the code's defaults. Reset on the page returns an option to this."""
    for candidate in (ctx.data_dir / "config" / "settings.toml", SETTINGS_TEMPLATE):
        if candidate.is_file():
            data = tomllib.loads(candidate.read_text(encoding="utf-8"))
            break
    else:
        data = {}
    if os.environ.get("JOBAGENT_CDP_URL"):
        data = _deep_merge(data, {"browser": {"cdp_url": os.environ["JOBAGENT_CDP_URL"]}})
    return AppSettings.model_validate(data)


def view(ctx: UserContext) -> dict[str, Any]:
    """Everything the Settings page shows. Secrets only as 'set, ends in …abcd'."""
    effective = ctx.app.model_dump(mode="json")
    defaults = default_settings(ctx).model_dump(mode="json")
    overrides = read_overrides(ctx)
    sections = []
    for section in SECTIONS:
        fields = []
        for f in section["fields"]:
            value = _get(effective, f["key"])
            default = _get(defaults, f["key"])
            item = {
                **f,
                "value": "" if value is None else value,
                "default": "" if default is None else default,
                "changed": _get(overrides, f["key"]) is not None,
            }
            if f["key"] == "daily.time_zone" and not value:
                zone, where = time_zone_source("")
                item["help"] = (
                    f"Empty: TZ in .env is used ({zone})."
                    if where == "env"
                    else "Empty: your browser's zone is filled in the next time you open the app (UTC until then)."
                )
            fields.append(item)
        sections.append({**section, "fields": fields})
    page_env = read_page_env(ctx)
    secrets = ctx.secrets
    source = getattr(secrets, "source", lambda _n: None)
    models = [
        {
            **f,
            "value": page_env.get(f["key"], ""),
            "effective": _llm_value(ctx, f["key"]),
            "changed": f["key"] in page_env,
        }
        for f in MODEL_FIELDS
    ]
    keys = []
    for f in SECRET_FIELDS:
        value = secrets.get(f["key"]) or ""
        shown = (mask(value) if f["secret"] else value) if value else ""
        keys.append({**f, "status": shown, "source": source(f["key"]), "changed": f["key"] in page_env})
    read_only = [{"key": k, "label": label, "value": os.environ.get(k, "")} for k, label in READ_ONLY_ENV]
    return {
        "pages": PAGES,
        "sections": sections,
        "models": models,
        "keys": keys,
        "read_only": read_only,
        "known_models": sorted(ctx.app.pricing),
    }


def _llm_value(ctx: UserContext, key: str) -> str:
    name = key.lower().removeprefix("jobagent_")
    value = getattr(ctx.llm, name, None)
    return "" if value is None else str(value)


# ------------------------------------------------------------------ writing


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    if isinstance(value, list | tuple):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def dump_toml(data: dict[str, Any]) -> str:
    """A small TOML writer for nested tables of plain values (all the Settings page writes)."""
    lines = ["# Written by the web UI's Settings page. Values here win over settings.toml.", ""]

    def table(prefix: str, body: dict[str, Any]) -> None:
        plain = {k: v for k, v in body.items() if not isinstance(v, dict)}
        if plain:
            if prefix:
                lines.append(f"[{prefix}]")
            lines.extend(f"{k} = {_toml_value(v)}" for k, v in plain.items())
            lines.append("")
        for k, v in body.items():
            if isinstance(v, dict):
                table(f"{prefix}.{k}" if prefix else k, v)

    table("", data)
    return "\n".join(lines).rstrip() + "\n"


def _backup(path: Path) -> None:
    if path.is_file():
        shutil.copyfile(path, path.with_name(f"{path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}"))


def _coerce(field: Field, raw: Any) -> Any:
    kind = field["kind"]
    if kind == "bool":
        return bool(raw)
    if kind == "multi":
        allowed = {o[0] for o in field["options"]}
        values = [str(v) for v in (raw or [])]
        if bad := [v for v in values if v not in allowed]:
            raise SettingsError(f"{field['label']}: unknown choice {bad[0]!r}")
        return values
    text = str(raw).strip()
    if kind == "int":
        try:
            return int(text)
        except ValueError:
            raise SettingsError(f"{field['label']}: {text!r} is not a whole number") from None
    if kind == "float":
        try:
            return float(text)
        except ValueError:
            raise SettingsError(f"{field['label']}: {text!r} is not a number") from None
    if kind == "select":
        allowed = {o[0] for o in field["options"]}
        if text not in allowed:
            raise SettingsError(f"{field['label']}: unknown choice {text!r}")
        return text or None
    if field["key"] == "daily.time_zone" and text and not valid_time_zone(text):
        raise SettingsError(f"{field['label']}: {text!r} is not a time zone name like America/Vancouver")
    return text


def _fields() -> dict[str, Field]:
    return {f["key"]: f for s in SECTIONS for f in s["fields"]}


def save_settings(ctx: UserContext, root: Path, changes: dict[str, Any], reset: list[str] | None = None) -> list[str]:
    """Apply changed values (key -> raw value from the page) and resets; validates everything before writing.
    Returns the keys whose value changed."""
    catalog = _fields()
    overrides = read_overrides(ctx)
    base = load_app_settings(root).model_dump(mode="json")  # what settings.toml alone gives
    for key in reset or []:
        if key not in catalog:
            raise SettingsError(f"unknown setting {key!r}")
        _unset(overrides, key)
    for key, raw in changes.items():
        field = catalog.get(key)
        if field is None:
            raise SettingsError(f"unknown setting {key!r}")
        value = _coerce(field, raw)
        if value is None or value == _get(base, key):
            _unset(overrides, key)  # same as settings.toml: no override needed
        else:
            _set(overrides, key, value)
    merged = _deep_merge(load_app_settings(root).model_dump(mode="json"), overrides)
    try:
        app = AppSettings.model_validate(merged)
    except ValidationError as exc:
        err = exc.errors()[0]
        where = ".".join(str(p) for p in err["loc"])
        label = catalog.get(where, {}).get("label", where)
        raise SettingsError(f"{label}: {err['msg']}") from None
    if app.run.min_action_delay_s > app.run.max_action_delay_s:
        raise SettingsError("The shortest pause between actions is longer than the longest pause.")
    before = ctx.app.model_dump(mode="json")
    path = settings_page_toml(ctx.data_dir, ctx.user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    _backup(path)
    if overrides:
        path.write_text(dump_toml(overrides), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)
    after = app.model_dump(mode="json")
    return [k for k in catalog if _get(before, k) != _get(after, k)]


def set_env(ctx: UserContext, values: dict[str, str | None]) -> list[str]:
    """Set (or with None/'' remove) Settings-page env values. Returns the names changed."""
    for name in values:
        if name not in ENV_KEYS or not _ENV_NAME.match(name):
            raise SettingsError(f"{name!r} can't be set here")
    for name, value in values.items():
        if value and ("\n" in value or "\r" in value):
            raise SettingsError(f"{name}: one line only")
        if name.startswith("JOBAGENT_LLM_") and value and "/" not in value:
            raise SettingsError(f"{name}: write it as provider/model, e.g. anthropic/claude-opus-5-5")
        if name == "JOBAGENT_OPTIMIZER_MAX_BUDGET_USD" and value:
            try:
                float(value)
            except ValueError:
                raise SettingsError(f"{name}: {value!r} is not a number") from None
    path = settings_page_env(ctx.data_dir, ctx.user_id)
    current = read_page_env(ctx)
    changed = []
    for name, value in values.items():
        value = (value or "").strip()
        if value:
            if current.get(name) != value:
                current[name] = value
                changed.append(name)
        elif name in current:
            del current[name]
            changed.append(name)
    if not changed:
        return []
    path.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f"{k}={_env_quote(v)}\n" for k, v in sorted(current.items()))
    header = "# Written by the web UI's Settings page; these win over .env and the environment. Keep private.\n"
    if body:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(header + body, encoding="utf-8")
        _restrict(tmp)
        tmp.replace(path)
    else:
        path.unlink(missing_ok=True)
    return changed


def _env_quote(value: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_./:@+\-=,]*", value):
        return value
    return "'" + value.replace("'", "") + "'"


def _restrict(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.chmod(0o600)


# ------------------------------------------------------------------ a context that follows the page


class LiveContext:
    """A UserContext that can be reloaded in place, so a long-running process (the web UI and its refill loop)
    picks up what the Settings page saved without a restart."""

    def __init__(self, user_id: str, root: Path):
        self._user_id, self._root = user_id, root
        self._ctx = load_user_context(user_id, root)

    def reload(self) -> None:
        self._ctx = load_user_context(self._user_id, self._root)

    @property
    def current(self) -> UserContext:
        return self._ctx

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ctx, name)


# ------------------------------------------------------------------ testing a model and its key

_KEYISH = re.compile(r"\b(?:sk|rk|pk|xai|gsk|AIza)[-_A-Za-z0-9*.]{4,}|[A-Za-z0-9_\-]{3,}\*{3,}[A-Za-z0-9_\-]*")


def hide_keys(text: str, key: str | None = None) -> str:
    """Remove a key, and anything that looks like one (providers echo parts of it), from an error message."""
    if key:
        text = text.replace(key, "\u2026")
        if len(key) >= 8:
            text = text.replace(key[:8], "\u2026").replace(key[-4:], "\u2026")
    return re.sub("\u2026?\\*{3,}\u2026?", "\u2026", _KEYISH.sub("\u2026", text))


def test_model(ctx: UserContext, *, role: str | None = None, model: str | None = None, key: str | None = None) -> dict:
    """One tiny call ("reply OK") to check a model and its key. A key typed on the page is tested before it is
    saved. The key never appears in the answer."""
    import time

    from jobagent.config import ROLES
    from jobagent.llm.roles import KEYLESS_PROVIDERS, PROVIDER_KEY_VARS, api_key_for, call_log_for, provider_of
    from jobagent.llm.usage import MeteredLM

    if not model:
        if role not in ROLES:
            return {"ok": False, "message": "Pick a model or a role to test."}
        if ctx.llm.missing():
            return {"ok": False, "message": "Set the model first, then test it."}
        model = ctx.llm.model_for(role)  # type: ignore[arg-type]
    model = model.strip()
    if "/" not in model:
        return {"ok": False, "model": model, "message": "Write the model as provider/model, e.g. openai/gpt-5.5."}
    provider = provider_of(model)
    key = (key or "").strip() or api_key_for(ctx, model)
    if provider in PROVIDER_KEY_VARS and not key:
        names = " or ".join(PROVIDER_KEY_VARS[provider])
        return {"ok": False, "model": model, "message": f"No key for {provider}: set {names}."}
    kwargs: dict[str, Any] = {"cache": False}
    if key and provider not in KEYLESS_PROVIDERS:
        kwargs["api_key"] = key
    started = time.monotonic()
    try:
        lm = MeteredLM(
            model, pricing=ctx.app.pricing, budget_usd=0.05, call_log=call_log_for(ctx), role="settings-test", **kwargs
        )
        import dspy

        with dspy.context(lm=lm):
            out = dspy.Predict("instruction -> reply")(instruction="Reply with the single word OK.")
    except Exception as exc:  # any provider or setup error: show it, without the key
        text = hide_keys(str(exc), key)
        return {"ok": False, "model": model, "message": f"{model} failed: {text[:300]}"}
    seconds = round(time.monotonic() - started, 1)
    reply = str(getattr(out, "reply", "") or "")
    cost = lm.usage.cost_usd
    return {
        "ok": True,
        "model": model,
        "seconds": seconds,
        "reply": reply.strip()[:40],
        "cost_usd": cost,
        "message": f"{model} works: answered {reply.strip()[:20]!r} in {seconds}s (cost ${cost:.4f}).",
    }
