"""How the engine was started. Read once at start, never changed while running."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field, replace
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
class DatabaseServer:
    """The PostgreSQL database of a team server."""

    host: str
    name: str
    user: str
    password: str = field(repr=False)
    port: int = 5432
    encrypted: bool = True
    """Off only when something else protects the connection, such as a service mesh."""


@dataclass(frozen=True)
class Bucket:
    """The storage of a team server. Without keys, the pod has its own right to use it."""

    name: str
    kind: Literal["s3", "azure"] = "s3"
    prefix: str = "nx"
    region: str = "us-east-1"
    endpoint: str | None = None
    """Empty for Amazon S3."""
    access_key: str | None = field(default=None, repr=False)
    """In Azure, this is the name of the storage account."""
    secret_key: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class BackupSettings:
    """Where the backups of a team server go, and how long they stay (E02.3)."""

    bucket: Bucket
    keys: tuple[str, ...] = field(repr=False)
    """What seals them. The first one is for new backups, the others are older ones."""
    every_minutes: int = 30
    """The newest data that can get lost is that of this time and of one backup run, so this is half of the
    target of NFR-9 (proposed)."""
    keep_hours: int = 48
    """For every backup (proposed)."""
    keep_days: int = 35
    """For the first one of each day (proposed)."""


@dataclass(frozen=True)
class GatewaySettings:
    """The gateway of a team server, in pods of its own. See `core/gateways.py`."""

    host: str
    """The name that leads to all of them."""
    key: str = field(repr=False)
    """The engine and the gateways know each other by it."""
    port: int = 17860
    """Where the gateways take the requests of agents."""
    address: str = ""
    """What an agent calls, such as `https://agents.example.com`."""


@dataclass(frozen=True)
class TelemetrySettings:
    """Where a team server tells about its own work (`core/telemetry.py`). Empty: nowhere."""

    traces_to: str = ""
    """The address of an OpenTelemetry collector, such as `http://collector:4318`."""
    headers: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    """What the collector wants to see, such as a key."""
    metrics_port: int = 0
    """Where Prometheus reads the metrics. 0: nowhere."""


@dataclass(frozen=True)
class ServerSettings:
    """What the admin of a team server decides. See `core/server_settings.py`."""

    installation: str
    """Which installation this is, such as `team-ai/nx`. A database belongs to one of them."""
    database: DatabaseServer
    bucket: Bucket
    name: str = ""
    """What the people call it, such as `Claims team`. The app proposes this name when somebody connects."""
    port: int = 8000
    sign_in: bool = False
    """People sign in through the login service of their company (#190). Otherwise there is one token for all."""
    secrets: tuple[str, ...] = ()
    """The names of all secrets that the installation has. A backup lists them, without their values."""
    backup: BackupSettings | None = None
    """Empty when the admin has not set up backups."""
    licence: str | None = field(default=None, repr=False)
    """The text of the licence file, see `core/licence.py`."""
    has_bundle: bool = False
    """The pod has brought base models and packs from a bundle (`core/bundle_files.py`)."""
    gateways: GatewaySettings | None = None
    """None: the engine runs a gateway itself, as in the desktop app."""
    telemetry: TelemetrySettings = field(default_factory=TelemetrySettings)
    ca_file: Path | None = None
    """More certificates to trust, for a database or a storage with a certificate of the company."""
    tls_dir: Path | None = None
    """The certificate of the server itself. None: something in front of it ends the encryption."""


@dataclass(frozen=True)
class Settings:
    """Settings of one engine process."""

    data_dir: Path = field(default_factory=default_data_dir)
    token: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    server: ServerSettings | None = None
    """Set for the team server (R2), and empty in the desktop app."""
    allow_fakes: bool = False
    """Let a stand-in answer for a module that is not enabled. Only for development and tests."""
    database_url: str | None = field(default=None, repr=False)
    """A PostgreSQL database instead of the SQLite file, for tests of the modules."""
    enable_modules: frozenset[str] = frozenset()
    disable_modules: frozenset[str] = frozenset()
    first_workspace: Literal["make", "ask"] = "make"
    """What to do when there is no workspace yet: make one, or let the app ask the user for its name and folder."""
    interrupted_jobs: Literal["go_on", "ask"] = "go_on"
    """What to do with jobs that a crash or a power cut stopped: go on, or pause them so that the app can ask."""

    def for_jobs(self) -> Settings:
        """Return what the process of a job may know: nothing that opens the engine or its database."""
        server = self.server
        if server:
            server = replace(
                server,
                database=replace(server.database, password=""),
                backup=None,
                gateways=None,
                telemetry=TelemetrySettings(),
            )
        return replace(self, token="", database_url=None, server=server)

    @classmethod
    def from_env(
        cls,
        *,
        data_dir: Path | None = None,
        token: str | None = None,
        first_workspace: Literal["make", "ask"] = "make",
        interrupted_jobs: Literal["go_on", "ask"] = "go_on",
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
            interrupted_jobs=interrupted_jobs,
        )
