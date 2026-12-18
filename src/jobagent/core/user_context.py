"""UserContext: the one object every component receives (design §9.1).

Nothing reads config, secrets or paths globally; it all hangs off the user's context.
"""

from __future__ import annotations

import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path

from jobagent.config import (
    PREFERENCES_TEMPLATE,
    PROJECT_ROOT,
    AppSettings,
    LLMSettings,
    env_files_for,
    load_app_settings,
    load_llm_settings,
    settings_page_env,
    settings_page_toml,
    validate_user_id,
)
from jobagent.core.clock import apply_time_zone
from jobagent.core.interfaces import SecretStore
from jobagent.core.pilot import EnvSecretStore


@dataclass(frozen=True)
class UserPaths:
    root: Path

    @property
    def env_file(self) -> Path:
        return self.root / ".env"

    @property
    def preferences(self) -> Path:
        return self.root / "preferences.yaml"

    @property
    def profile(self) -> Path:
        return self.root / "profile.json"

    @property
    def resumes(self) -> Path:
        """Copies of imported resume files plus their extracted text."""
        return self.root / "resumes"

    @property
    def profile_sources(self) -> Path:
        """One parsed document per source (resume.json, later linkedin.json), before merging."""
        return self.root / "profile_sources"

    @property
    def tailored(self) -> Path:
        return self.root / "tailored"

    @property
    def screenshots(self) -> Path:
        return self.root / "screenshots"

    @property
    def stop_file(self) -> Path:
        """Create this file to stop a running browser session before its next action."""
        return self.root / "STOP"

    @property
    def compiled(self) -> Path:
        return self.root / "compiled"

    def ensure(self) -> None:
        for d in (self.root, self.tailored, self.screenshots, self.compiled):
            d.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class UserContext:
    user_id: str
    data_dir: Path
    llm: LLMSettings
    app: AppSettings
    secrets: SecretStore

    @property
    def paths(self) -> UserPaths:
        return UserPaths(self.data_dir / "users" / self.user_id)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def shared_compiled(self) -> Path:
        return self.data_dir / "shared" / "compiled"


def load_user_context(user_id: str, root: Path = PROJECT_ROOT) -> UserContext:
    validate_user_id(user_id)
    llm = load_llm_settings(user_id, root)
    files = env_files_for(user_id, root, llm.data_dir)
    overrides = settings_page_toml(llm.data_dir, user_id)
    app = load_app_settings(root, tomllib.loads(overrides.read_text(encoding="utf-8")) if overrides.is_file() else None)
    apply_time_zone(app.daily.time_zone)  # "today", the daily run and working hours follow your zone
    return UserContext(
        user_id=user_id,
        data_dir=llm.data_dir,
        llm=llm,
        app=app,
        secrets=EnvSecretStore(files, top=settings_page_env(llm.data_dir, user_id)),
    )


def create_user_files(ctx: UserContext, root: Path = PROJECT_ROOT) -> list[Path]:
    """Create the user's folder and a preferences.yaml from the example. Returns files created."""
    ctx.paths.ensure()
    created: list[Path] = []
    if not ctx.paths.preferences.exists():
        shutil.copyfile(PREFERENCES_TEMPLATE, ctx.paths.preferences)
        created.append(ctx.paths.preferences)
    return created
