"""How the engine was started. Read once at start, never changed while running."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from platformdirs import user_data_path

APP_FOLDER = "Nx FineTuningApp"


def default_data_dir() -> Path:
    """Return the operating system's normal place for this app's data."""
    return user_data_path(APP_FOLDER, appauthor=False, roaming=False)


def _names(value: str | None) -> frozenset[str]:
    return frozenset(part.strip() for part in (value or "").split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    """Settings of one engine process."""

    data_dir: Path = field(default_factory=default_data_dir)
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    mode: Literal["desktop"] = "desktop"
    allow_fakes: bool = False
    """Let a stand-in answer for a module that is not enabled. Only for development and tests."""
    database_url: str | None = field(default=None, repr=False)
    """A PostgreSQL database instead of the SQLite file, for the team server (R2) and for tests."""
    enable_modules: frozenset[str] = frozenset()
    disable_modules: frozenset[str] = frozenset()
    first_workspace: Literal["make", "ask"] = "make"
    """What to do when there is no workspace yet: make one, or let the app ask the user for its name and folder."""

    @classmethod
    def from_env(
        cls,
        *,
        data_dir: Path | None = None,
        token: str | None = None,
        first_workspace: Literal["make", "ask"] = "make",
    ) -> Settings:
        """Read the development settings from the environment."""
        env_dir = os.environ.get("NX_DATA_DIR")
        return cls(
            data_dir=data_dir or (Path(env_dir) if env_dir else default_data_dir()),
            token=token or secrets.token_urlsafe(32),
            allow_fakes=os.environ.get("NX_ALLOW_FAKES") == "1",
            enable_modules=_names(os.environ.get("NX_ENABLE_MODULES")),
            disable_modules=_names(os.environ.get("NX_DISABLE_MODULES")),
            first_workspace=first_workspace,
        )
