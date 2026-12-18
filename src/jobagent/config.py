"""Configuration loading.

Three sources, each with one job (design §6.2, §8):
- `.env`  -> LLM provider/model per role, API keys, budgets (LLMSettings + EnvSecretStore)
- `data/config/settings.toml` -> app settings: mode, limits, optimizer, prices (AppSettings); without it, the
  template `jobagent/defaults/settings.example.toml` shipped with the code
- `data/users/<id>/preferences.yaml` -> one user's job criteria and fixed answers (Preferences)

`.env` precedence: real environment variables > data/users/<id>/.env > project .env > defaults.
"""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_USER = "default"
_USER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class ConfigError(ValueError):
    """Configuration is missing or invalid. The message says how to fix it."""


def validate_user_id(user_id: str) -> str:
    if not _USER_ID_RE.match(user_id):
        raise ConfigError(
            f"Invalid user id {user_id!r}: use 1-64 lowercase letters, digits, '-' or '_', "
            "starting with a letter or digit."
        )
    return user_id


def project_env_file(root: Path = PROJECT_ROOT) -> Path:
    return root / ".env"


# --------------------------------------------------------------------------- .env


NO_MODELS = "No models set yet: choose the main and fast models and add an API key on Settings → Models and keys."


class LLMSettings(BaseSettings):
    """Provider-neutral LLM configuration. Model strings are "provider/model"."""

    model_config = SettingsConfigDict(env_prefix="JOBAGENT_", extra="ignore", env_file_encoding="utf-8")

    # Empty until you set them (Settings page, or .env): the app starts without them, and model steps wait.
    llm_judge: str = Field(default="", description="Model for matching, answer writing, tailoring")
    llm_fast: str = Field(default="", description="Model for classification and triage")
    llm_teacher: str | None = Field(default=None, description="Model used by optimizers; defaults to judge")
    optimizer_max_budget_usd: float = Field(default=5.0, ge=0)
    embeddings: str = "local/BAAI/bge-small-en-v1.5"
    data_dir: Path = Path("data")

    @field_validator("llm_judge", "llm_fast", "llm_teacher")
    @classmethod
    def _provider_model(cls, v: str | None) -> str | None:
        if v and "/" not in v:
            raise ValueError(f"{v!r} must look like 'provider/model', e.g. 'anthropic/claude-opus-5-5'")
        return v

    def missing(self) -> list[str]:
        """Model settings still to set, as the Settings page names them. Empty = ready."""
        return [label for value, label in ((self.llm_judge, "Main model"), (self.llm_fast, "Fast model")) if not value]

    def model_for(self, role: Role) -> str:
        if role == "teacher":
            model = self.llm_teacher or self.llm_judge
        else:
            model = {"judge": self.llm_judge, "fast": self.llm_fast}[role]
        if not model:
            raise ConfigError(NO_MODELS)
        return model


Role = Literal["judge", "fast", "teacher"]
ROLES: tuple[Role, ...] = ("judge", "fast", "teacher")


def env_files_for(user_id: str, root: Path = PROJECT_ROOT, data_dir: Path | None = None) -> list[Path]:
    """Dotenv files in increasing precedence (later files win)."""
    files = [project_env_file(root)]
    if data_dir is not None:
        files.append(data_dir / "users" / user_id / ".env")
    return [f for f in files if f.is_file()]


DEFAULTS = Path(__file__).parent / "defaults"  # templates shipped with the code
SETTINGS_TEMPLATE = DEFAULTS / "settings.example.toml"  # copy to data/config/settings.toml to change values
PREFERENCES_TEMPLATE = DEFAULTS / "preferences.example.yaml"  # each new user's preferences.yaml starts from it


def resolve_data_dir(root: Path = PROJECT_ROOT) -> Path:
    """Data dir comes from env vars or the project .env only (it locates per-user files)."""
    raw = os.environ.get("JOBAGENT_DATA_DIR")
    if raw is None and project_env_file(root).is_file():
        from dotenv import dotenv_values

        raw = dotenv_values(project_env_file(root)).get("JOBAGENT_DATA_DIR")
    path = Path(raw) if raw else Path("data")
    return path if path.is_absolute() else (root / path).resolve()


def settings_page_env(data_dir: Path, user_id: str) -> Path:
    """Model choices and keys saved on the web UI's Settings page; they win over .env and the environment."""
    return data_dir / "users" / user_id / "settings.env"


def settings_page_toml(data_dir: Path, user_id: str) -> Path:
    """App settings changed on the web UI's Settings page, merged over settings.toml."""
    return data_dir / "users" / user_id / "settings.toml"


def _settings_page_llm(data_dir: Path, user_id: str) -> dict[str, str]:
    path = settings_page_env(data_dir, user_id)
    if not path.is_file():
        return {}
    from dotenv import dotenv_values

    fields = set(LLMSettings.model_fields) - {"data_dir"}
    out: dict[str, str] = {}
    for key, value in dotenv_values(path).items():
        name = key.lower().removeprefix("jobagent_")
        if key.upper().startswith("JOBAGENT_") and name in fields and value:
            out[name] = value
    return out


def load_llm_settings(user_id: str, root: Path = PROJECT_ROOT) -> LLMSettings:
    data_dir = resolve_data_dir(root)
    files = env_files_for(user_id, root, data_dir)
    try:
        settings = LLMSettings(_env_file=tuple(files) or None, **_settings_page_llm(data_dir, user_id))  # type: ignore[call-arg]
    except Exception as exc:  # pydantic ValidationError -> friendly message
        raise ConfigError(
            "Model settings are invalid. Fix them on Settings → Models and keys (or JOBAGENT_LLM_JUDGE and "
            f"JOBAGENT_LLM_FAST in .env).\nDetails: {exc}"
        ) from exc
    settings.data_dir = data_dir
    return settings


# ------------------------------------------------------------------ settings.toml


class RunSettings(BaseModel):
    mode: Literal["dry_run", "prepare", "review", "auto"] = "dry_run"
    daily_application_cap: int = Field(default=15, ge=0)
    min_action_delay_s: float = 2.0
    max_action_delay_s: float = 6.0


class OptimizerSettings(BaseModel):
    reoptimize_every: int = Field(default=25, ge=1)
    dev_fraction: float = Field(default=0.3, gt=0, lt=1)


class QASettings(BaseModel):
    """Screening-question answering thresholds (design §4.4)."""

    auto_confidence: float = Field(default=0.8, ge=0, le=1)  # below this, ask the user
    memory_similarity: float = Field(default=0.75, ge=0, le=1)  # min cosine for a past answer to be shown
    memory_top_k: int = Field(default=5, ge=1)


class MatchingSettings(BaseModel):
    """Matcher thresholds (tech-design 11 §5, §7)."""

    apply_threshold: int = Field(default=70, ge=0, le=100)  # minimum score for an "apply" decision
    review_band: tuple[int, int] = (50, 69)  # a "skip" scored inside this band goes to review instead


class TailoringSettings(BaseModel):
    """Resume / cover-letter tailoring (tech-design 12 §10)."""

    enabled: bool = True  # apply uses a tailored resume when one exists for the job
    max_bullets_per_role: int = Field(default=5, ge=1)
    length_factor: float = Field(default=1.3, ge=1.0)  # a rewrite may be at most this much longer than its sources
    cover_letter: Literal["when_asked", "never"] = "when_asked"
    file_suffix: Literal["company", "none"] = "company"  # <Name>-Resume-<Company>.pdf, so LinkedIn shows a new file


class ApplySettings(BaseModel):
    """Easy Apply driver (tech-design 13 §6)."""

    max_error_rounds: int = Field(default=2, ge=0)  # re-answer fields LinkedIn rejects at most this often
    allow_generated_text_auto: bool = False  # Phase 6: auto mode may submit model-written text answers
    confirmation_timeout_s: float = 20.0  # Phase 6
    approval_expiry_days: float = Field(default=3, gt=0)  # Phase 7a: an approved review packet is used within this
    # A prepared application whose job scored above this is approved without you, unless the code flagged something
    # on it for you to check (model-written text, low-confidence answers). 0 = always wait for you.
    auto_approve_above: int = Field(default=70, ge=0, le=100)
    step_log_days: int = Field(default=180, ge=0)  # keep the per-step application log this long (0 = forever)


class BrowserSettings(BaseModel):
    """How the agent reaches the user's logged-in LinkedIn session (tech-design 09)."""

    cdp_url: str | None = None  # attach to a running Chrome (--remote-debugging-port); else a dedicated profile
    channel: str | None = "chrome"  # installed browser to launch: chrome | msedge | None (Playwright's Chromium)
    headless: bool = False  # headed by default so you can watch and take over
    navigation_timeout_s: float = Field(default=30.0, gt=0)
    login_timeout_s: float = Field(default=300.0, gt=0)  # how long `browser login` waits for you to sign in


class ResumeSettings(BaseModel):
    """The ATS-friendly resume rendered from profile.json (tech-design 12 §6)."""

    font: str = "Calibri"  # DOCX font name; the PDF embeds the matching TTF (falls back to Arial)
    font_size: float = Field(default=10.5, ge=8, le=14)
    margin_in: float = Field(default=0.7, ge=0.3, le=1.5)
    certifications_heading: str = "Certifications & Courses"
    file_stem: str | None = None  # default "<Name>-Resume"


class Price(BaseModel):
    """USD per 1M tokens."""

    input: float
    output: float
    cache_read: float | None = None


class DailySettings(BaseModel):
    """The daily run (tech-design 17 §5): `jobagent daily`, scheduled by `jobagent worker`."""

    at: str = Field(default="09:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")  # local time (time_zone)
    # your time zone, e.g. America/Vancouver; "" = TZ in .env, else the one your browser reports (core/clock.py)
    time_zone: str = Field(default="", pattern=r"^$|^[A-Za-z_]+(?:/[A-Za-z0-9_+\-]+)*$")
    weekdays_only: bool = True
    jitter_minutes: int = Field(default=20, ge=0, le=120)  # random delay after `at`
    discover_limit: int = Field(default=50, ge=0)  # new jobs saved per run (0 = skip discovery)
    discover_max_pages: int = Field(default=2, ge=1)
    tailor_limit: int = Field(default=0, ge=0)  # tailor this many top matches (0 = off; needs tailoring.enabled)
    prepare_limit: int = Field(default=10, ge=0)  # review packets per run, at most (see review_target)
    # "Needs your call" jobs scoring at least this are prepared too, so Review is your one decision (0 = off)
    prepare_review_min_score: float = Field(default=60, ge=0, le=100)
    # most jobs kept in Review; 0 = what can still be sent today (cap - today's submits);
    # docs/workflow/12-review-queue.md
    review_target: int = Field(default=0, ge=0)
    # the floor above follows your decisions and may go down to this when you haven't turned such jobs down
    review_floor_min: float = Field(default=50, ge=0, le=100)
    # refill Review by itself this often (web UI service; 0 = only the daily run), within these local hours
    auto_prepare_minutes: int = Field(default=30, ge=0)
    auto_prepare_hours: str = Field(default="08:00-21:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$")
    # re-learn the Matcher from your Apply/Skip and approve/decline once this many new labels exist (0 = off)
    learn_after_labels: int = Field(default=10, ge=0)
    # run the eval bench (docs/workflow/08-eval-bench.md) at the end of the daily run on this day; None = never
    bench_weekday: Literal["mon", "tue", "wed", "thu", "fri", "sat", "sun"] | None = None
    bench_max_cost_usd: float = Field(default=0.5, ge=0)  # the weekly bench's own model budget
    max_cost_usd: float = Field(default=1.0, ge=0)  # model spend per day (all commands); stops further steps
    chrome_wait_minutes: int = Field(default=30, ge=0)  # Chrome not reachable: retry this long, then skip browser steps


class AgentSettings(BaseModel):
    """The goal-driven agent loop (docs/workflow/16-agent-loop.md): work towards run.daily_application_cap sent
    today under daily.max_cost_usd, all day, until it needs you. Runs in the web UI service."""

    enabled: bool = True  # off: only the daily run and the Review refill (daily.auto_prepare_*), as before
    hours: str = Field(default="09:00-21:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$")
    search_cooldown_minutes: int = Field(default=180, ge=30)  # per job target; the 09:00 daily search counts
    max_searches_per_day: int = Field(default=5, ge=0)  # the loop's own searches, all targets together
    max_search_pages: int = Field(default=4, ge=1, le=10)  # deepest a search goes when results are thin
    budget_reserve_usd: float = Field(default=0.20, ge=0)  # kept for sending approved applications
    retry_failed: bool = True  # prepare a failed job once more (form problems, not closed jobs or CAPTCHAs)
    # Backlog: keep finding and matching (not preparing) until this many good jobs wait for later days, also after
    # today's goal is met. 0 = search only when Review needs more.
    backlog_target: int = Field(default=60, ge=0)
    backlog_max_age_days: int = Field(default=21, ge=1)  # older postings are left out (most have closed by then)
    wide_search_days: int = Field(default=7, ge=1, le=30)  # a target's results mostly known: look back this far


class NotifySettings(BaseModel):
    """Notifications (tech-design 17 §4.3): when a daily run ends, LinkedIn needs you, or a UI-started send ends."""

    # "auto" = a Windows toast when running on Windows (not in Docker) + every push channel set up in .env
    # (NOTIFY_URL for ntfy; TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID).
    # Or list them: ["toast", "ntfy", "telegram"]; [] = off
    channels: list[Literal["auto", "toast", "ntfy", "telegram"]] = ["auto"]
    when: Literal["always", "needs_you"] = "always"  # needs_you: only when something waits for you or went wrong
    ui_url: str = "http://localhost:8765"  # the web UI, linked from notifications (stays on your machine)


class MlflowSettings(BaseModel):
    """MLflow experiment tracking (docs/workflow/18-mlflow-plan.md): optimizer and bench runs, viewed locally."""

    enabled: bool = False  # needs the `mlflow` extra; off = nothing is logged
    tracking_uri: str = ""  # empty = the local store in data/mlflow/ (SQLite + artifacts)
    ui_port: int = Field(default=5000, ge=1, le=65535)  # jobagent mlflow ui; Docker maps 127.0.0.1:5000


class AppSettings(BaseModel):
    run: RunSettings = RunSettings()
    optimizer: OptimizerSettings = OptimizerSettings()
    qa: QASettings = QASettings()
    matching: MatchingSettings = MatchingSettings()
    apply: ApplySettings = ApplySettings()
    tailoring: TailoringSettings = TailoringSettings()
    browser: BrowserSettings = BrowserSettings()
    resume: ResumeSettings = ResumeSettings()
    daily: DailySettings = DailySettings()
    agent: AgentSettings = AgentSettings()
    notify: NotifySettings = NotifySettings()
    mlflow: MlflowSettings = MlflowSettings()
    pricing: dict[str, Price] = {}


def load_app_settings(root: Path = PROJECT_ROOT, user_overrides: dict[str, Any] | None = None) -> AppSettings:
    """Your data/config/settings.toml, else the template shipped with the code; then per-user overrides
    (global -> user). Everything you keep is in the data folder (the only one mounted in Docker)."""
    for candidate in (resolve_data_dir(root) / "config" / "settings.toml", SETTINGS_TEMPLATE):
        if candidate.is_file():
            data = tomllib.loads(candidate.read_text(encoding="utf-8"))
            break
    else:
        data = {}
    if user_overrides:
        data = _deep_merge(data, user_overrides)
    if os.environ.get("JOBAGENT_CDP_URL"):  # Docker: Chrome on the host (tech-design 18)
        data = _deep_merge(data, {"browser": {"cdp_url": os.environ["JOBAGENT_CDP_URL"]}})
    return AppSettings.model_validate(data)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


# --------------------------------------------------------------- preferences.yaml


# LinkedIn geoIds (checked 2026-12-07). Add others as {name: ..., geo_id: ...} in preferences.yaml.
KNOWN_GEO_IDS: dict[str, str] = {
    "canada": "101174742",
    "vancouver, bc": "103366113",
    "vancouver, british columbia, canada": "103366113",
    "united states": "103644278",
}


class SearchLocation(BaseModel):
    name: str
    geo_id: str
    # Only these workplace types here, e.g. {name: Canada, workplace_types: [remote]}; None = search.workplace_types
    workplace_types: list[Literal["remote", "hybrid", "onsite"]] | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_name(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = {"name": value}
        if isinstance(value, dict) and not value.get("geo_id"):
            name = str(value.get("name") or "")
            geo = KNOWN_GEO_IDS.get(name.strip().lower())
            if geo is None:
                raise ValueError(
                    f"No LinkedIn geoId known for {name!r}. Write it as {{name: {name!r}, geo_id: '<id>'}} "
                    f"(the geoId is in the URL after you pick the location in LinkedIn's job search)."
                )
            return {**value, "geo_id": geo}
        return value

    def label(self) -> str:
        return self.name + (f" ({', '.join(self.workplace_types)} only)" if self.workplace_types else "")


class SearchCriteria(BaseModel):
    titles: list[str] = []
    locations: list[SearchLocation] = []
    workplace_types: list[Literal["remote", "hybrid", "onsite"]] = []
    easy_apply_only: bool = True
    posted_within_days: int | None = 7

    def for_location(self, loc: SearchLocation) -> SearchCriteria:
        """These criteria with the location's own workplace types, if it has any."""
        if loc.workplace_types is None:
            return self
        return self.model_copy(update={"workplace_types": loc.workplace_types})


class Rules(BaseModel):
    exclude_companies: list[str] = []
    exclude_keywords: list[str] = []
    min_salary: int | None = None
    seniority: list[str] = []


WorkplaceType = Literal["remote", "hybrid", "onsite"]


class SearchTarget(BaseModel):
    """One kind of job you're after, e.g. "AI engineer" or "Data architect". Fields left empty use the shared
    `search` settings. Every target's jobs go to the same Matches and Review."""

    name: str = Field(min_length=1, max_length=60)
    enabled: bool = True
    titles: list[str] = Field(min_length=1)
    locations: list[SearchLocation] = []  # empty: search.locations
    workplace_types: list[WorkplaceType] = []  # empty: search.workplace_types
    posted_within_days: int | None = None  # None: search.posted_within_days
    resume: str | None = None  # a file in your resumes folder, sent with this target's applications

    def criteria(self, shared: SearchCriteria) -> SearchCriteria:
        """This target's search: its own fields, the shared ones where it has none."""
        return shared.model_copy(
            update={
                "titles": list(self.titles),
                "locations": list(self.locations or shared.locations),
                "workplace_types": list(self.workplace_types or shared.workplace_types),
                "posted_within_days": self.posted_within_days or shared.posted_within_days,
            }
        )


DEFAULT_TARGET = "Main"  # the name used for `search` when no targets are set


class Preferences(BaseModel):
    search: SearchCriteria = SearchCriteria()
    targets: list[SearchTarget] = []  # several job targets; none: `search` is the only one
    rules: Rules = Rules()
    # Sensitive answers: never generated by a model (design §4.4 step 2).
    fixed_answers: dict[str, Any] = {}

    @model_validator(mode="after")
    def _unique_targets(self) -> Preferences:
        names = [t.name.strip().lower() for t in self.targets]
        if len(names) != len(set(names)):
            raise ValueError("Two job targets have the same name.")
        return self

    def search_targets(self) -> list[tuple[str, SearchCriteria]]:
        """(name, criteria) for every enabled target; with no targets, `search` itself as "Main"."""
        if not self.targets:
            return [(DEFAULT_TARGET, self.search)]
        return [(t.name, t.criteria(self.search)) for t in self.targets if t.enabled]

    def target(self, name: str | None) -> SearchTarget | None:
        return next((t for t in self.targets if name and t.name == name), None)

    def titles_for(self, target: str | None) -> list[str]:
        """The titles the Matcher is told you want: the job's own target's, else every target's."""
        t = self.target(target)
        if t:
            return list(t.titles)
        if not self.targets:
            return list(self.search.titles)
        return list(dict.fromkeys(x for t in self.targets for x in t.titles))


def load_preferences(path: Path) -> Preferences:
    if not path.is_file():
        raise ConfigError(f"No preferences file at {path}. Run `jobagent init` first.")
    return Preferences.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
