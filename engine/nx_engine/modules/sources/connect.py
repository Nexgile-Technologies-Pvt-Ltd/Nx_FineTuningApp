"""The kinds of source, what each needs to know, and how to open it."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import SourcesError
from nx_engine.modules.sources.connectors.base import Connector
from nx_engine.modules.sources.connectors.local import LocalFolderConnector

UPLOADS = "uploads"


class SettingsError(SourcesError):
    code = "sources.settings_not_valid"
    status = 422


class Settings(BaseModel):
    """What a source needs to know. Passwords and tokens are never in here."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class LocalFolderSettings(Settings):
    folder: str = Field(min_length=1, max_length=32_000)
    download_online_files: bool = False
    """The user said yes to downloading files that are only in OneDrive or iCloud."""


class UploadsSettings(Settings):
    pass


@dataclass(frozen=True)
class SourceKind:
    label: str
    settings: type[Settings]
    secrets: tuple[str, ...]
    """Names of the values that go to ``security.secrets``."""
    open: Callable[[str, Any, Security], Connector] | None
    """Gets the source ID, the checked settings and the security module."""
    is_local: bool = True
    """Works without a connection to another computer, as far as the app can know."""


def _open_local(source_id: str, settings: LocalFolderSettings, security: Security) -> Connector:
    return LocalFolderConnector(
        settings.folder, download_online_files=settings.download_online_files
    )


KINDS: Mapping[str, SourceKind] = {
    UPLOADS: SourceKind("Uploads", UploadsSettings, (), None),
    LocalFolderConnector.kind: SourceKind(
        "Folder on this computer", LocalFolderSettings, (), _open_local
    ),
}


def find_kind(kind: str) -> SourceKind:
    found = KINDS.get(kind)
    if found is None:
        raise SettingsError(
            f"The app does not know the kind of source “{kind}”.",
            f"Choose one of these: {', '.join(sorted(KINDS))}.",
        )
    return found


def check_settings(kind: str, values: Mapping[str, Any]) -> Settings:
    try:
        return find_kind(kind).settings.model_validate(dict(values))
    except ValidationError as error:
        # The text of the error holds the values, which can be a secret in the wrong field.
        fields = sorted({".".join(str(part) for part in e["loc"]) for e in error.errors()})
        raise SettingsError(
            f"These settings are missing or not valid: {', '.join(fields)}.",
            "Correct them and save again.",
        ) from None


def open_connector(
    source_id: str, kind: str, settings: Mapping[str, Any], security: Security
) -> Connector:
    found = find_kind(kind)
    if found.open is None:
        raise SettingsError("Uploads have no connection to open.", "Add files instead.")
    return found.open(source_id, check_settings(kind, settings), security)


def secret_name(source_id: str, field: str) -> str:
    return f"sources/{source_id}/{field}"
