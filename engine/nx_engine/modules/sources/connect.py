"""The kinds of source, what each needs to know, and how to open it."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.contracts.sources import SourcesError
from nx_engine.modules.sources.connectors.base import Access, Connector
from nx_engine.modules.sources.connectors.local import LocalFolderConnector
from nx_engine.modules.sources.connectors.microsoft import GRAPH_HOST, LOGIN_HOST, Tokens
from nx_engine.modules.sources.connectors.sharepoint import SharePointConnector

UPLOADS = "uploads"
CLIENT_SECRET = "client_secret"
SIGN_IN = "sign_in"
"""What Microsoft gives after a user signed in. The user never types it."""
_HTTPS = 443


class SettingsError(SourcesError):
    code = "sources.settings_not_valid"
    status = 422


class InvalidInputError(SourcesError):
    code = "sources.input_not_valid"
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


class SignInWith(StrEnum):
    APP = "app"
    """The app registration signs in by itself, with a client secret."""
    USER = "user"
    """A person signs in, and the app sees what that person may see."""


class SharePointSettings(Settings):
    site: str = Field(max_length=2000)
    """The address of the site, for example https://contoso.sharepoint.com/sites/Claims."""
    tenant: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9.-]{1,252}$")
    """The tenant ID, or a domain of the company."""
    client_id: str = Field(
        pattern=r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$",
    )
    sign_in: SignInWith = SignInWith.APP
    library: str | None = Field(default=None, max_length=500)
    folder: str | None = Field(default=None, max_length=500)
    place: str = Field(default="", max_length=2000)
    """The names of the library and the folder, for people to read."""

    @field_validator("tenant", "client_id", "site", mode="before")
    @classmethod
    def _without_spaces(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value

    @field_validator("site")
    @classmethod
    def _is_sharepoint(cls, value: str) -> str:
        address = value if "://" in value else f"https://{value}"
        parts = urlsplit(address)
        host = parts.hostname or ""
        if parts.scheme != "https" or not host.endswith(".sharepoint.com") or parts.username:
            raise ValueError("not a site of SharePoint Online")
        return address

    @property
    def host(self) -> str:
        return urlsplit(self.site).hostname or ""


@dataclass(frozen=True, slots=True)
class Address:
    """A computer that the app has to reach for a source."""

    host: str
    port: int
    internal: bool = False
    """It is in the network of the company, and not on the internet."""


@dataclass(frozen=True)
class SourceKind:
    label: str
    settings: type[Settings]
    secrets: tuple[str, ...]
    """Names of the values that go to ``security.secrets``."""
    open: Callable[[Any, Access], Connector] | None
    """Gets the checked settings."""
    addresses: Callable[[Any], tuple[Address, ...]] = lambda _: ()
    """What it connects to. The user has to allow each of them."""
    hidden_secrets: tuple[str, ...] = ()
    """Secrets that the app gets by itself, so nobody enters them."""
    is_local: bool = True
    """Works without a connection to another computer, as far as the app can know."""


def _open_local(settings: LocalFolderSettings, _: Access) -> Connector:
    return LocalFolderConnector(
        settings.folder, download_online_files=settings.download_online_files
    )


def _open_sharepoint(settings: SharePointSettings, access: Access) -> Connector:
    by_user = settings.sign_in is SignInWith.USER
    tokens = Tokens(
        access.security,
        tenant=settings.tenant,
        client_id=settings.client_id,
        secret_name=None if by_user else secret_name(access.source_id, CLIENT_SECRET),
        cache_name=secret_name(access.source_id, SIGN_IN) if by_user else None,
    )
    return SharePointConnector(
        access,
        tokens,
        client_id=settings.client_id,
        site=settings.site,
        library=settings.library,
        folder=settings.folder,
    )


def _sharepoint_addresses(settings: SharePointSettings) -> tuple[Address, ...]:
    hosts = (settings.host, GRAPH_HOST, LOGIN_HOST)
    return tuple(Address(host, _HTTPS) for host in hosts)


KINDS: Mapping[str, SourceKind] = {
    UPLOADS: SourceKind("Uploads", UploadsSettings, (), None),
    LocalFolderConnector.kind: SourceKind(
        "Folder on this computer", LocalFolderSettings, (), _open_local
    ),
    SharePointConnector.kind: SourceKind(
        "SharePoint",
        SharePointSettings,
        (CLIENT_SECRET,),
        _open_sharepoint,
        _sharepoint_addresses,
        hidden_secrets=(SIGN_IN,),
        is_local=False,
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


def open_connector(kind: str, settings: Mapping[str, Any], access: Access) -> Connector:
    found = find_kind(kind)
    if found.open is None:
        raise SettingsError("Uploads have no connection to open.", "Add files instead.")
    return found.open(check_settings(kind, settings), access)


def addresses(kind: str, settings: Mapping[str, Any]) -> tuple[Address, ...]:
    return find_kind(kind).addresses(check_settings(kind, settings))


def is_allowed(address: Address, security: Security) -> bool:
    """Whether the user, or the company, already said yes to this address."""
    return any(
        rule.purpose is EgressPurpose.SOURCE_SYNC
        and rule.port == address.port
        and (rule.internal or not address.internal)
        and _covers(rule.host, address.host)
        for rule in security.egress.rules()
    )


def _covers(allowed: str, host: str) -> bool:
    if allowed.startswith("*."):
        return host.lower().endswith(allowed[1:].lower())
    return allowed.lower() == host.lower()


def secret_name(source_id: str, field: str) -> str:
    return f"sources/{source_id}/{field}"
