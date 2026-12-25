"""What each kind of source needs to know. Passwords and tokens are never in here."""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Self
from urllib.parse import quote, unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_COMPANY = r"^[A-Za-z0-9][A-Za-z0-9.-]{1,252}$"
"""The tenant ID, or a domain of the company."""
_CLIENT_ID = r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$"
_GOOGLE_CLIENT = r"^[\w-]+\.apps\.googleusercontent\.com$"
_GOOGLE_ID = r"^[\w-]{0,200}$"
_AZURE_ACCOUNT = re.compile(r"[a-z0-9]{3,24}")
_SHARE_HOST = re.compile(r"([A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(:[0-9]{1,5})?")
_SHARE_NAME = re.compile(r"""[^\x00-\x1f\\/:*?"<>|]{1,80}""")
_SMB_PORT = 445
_AZURE_BLOB = ".blob.core.windows.net"


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _without_spaces(cls, values: Any) -> Any:
        if not isinstance(values, Mapping):
            return values
        return {
            name: value.strip() if isinstance(value, str) and name not in _AS_TYPED else value
            for name, value in values.items()
        }

    def missing(self) -> tuple[str, ...]:
        """The fields that are only needed because of the value of another one."""
        return ()


_AS_TYPED = frozenset({"folder", "prefix", "place"})
"""A folder, or the start of a name, can begin or end with a space."""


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
    tenant: str = Field(pattern=_COMPANY)
    client_id: str = Field(pattern=_CLIENT_ID)
    sign_in: SignInWith = SignInWith.APP
    library: str | None = Field(default=None, max_length=500)
    folder: str | None = Field(default=None, max_length=500)
    place: str = Field(default="", max_length=2000)
    """The names of the library and the folder, for people to read."""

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


class StoreAt(StrEnum):
    AMAZON = "amazon"
    INTERNET = "internet"
    """Another company runs it, and it speaks the language of S3."""
    INSIDE = "inside"
    """It is in the network of the company, or on this computer."""


class S3SignIn(StrEnum):
    KEYS = "keys"
    PROFILE = "profile"
    """A profile of the AWS command line on this computer."""


class S3Settings(Settings):
    store: StoreAt = StoreAt.AMAZON
    address: str | None = Field(default=None, max_length=500)
    """Of another store than the one of Amazon, for example https://minio.example:9000."""
    region: str = Field(default="us-east-1", pattern=r"^[a-z0-9-]{2,40}$")
    sign_in: S3SignIn = S3SignIn.KEYS
    key_id: str | None = Field(default=None, pattern=r"^\S{3,128}$")
    profile: str | None = Field(default=None, max_length=200)
    role: str | None = Field(default=None, pattern=r"^arn:[\w-]+:iam::\d{12}:role/\S{1,600}$")
    """Taken on top of the keys or the profile."""
    external_id: str | None = Field(default=None, max_length=1224)
    bucket: str = Field(default="", pattern=r"^[A-Za-z0-9._-]{0,255}$")
    prefix: str = Field(default="", max_length=1024)
    """Only names that start with this."""
    place: str = Field(default="", max_length=2000)

    @field_validator("address", "key_id", "profile", "role", "external_id", mode="before")
    @classmethod
    def _nothing_is_none(cls, value: Any) -> Any:
        return None if value == "" else value

    @field_validator("region", mode="before")
    @classmethod
    def _usual_region(cls, value: Any) -> Any:
        """Other stores mostly have no regions, and all accept this one."""
        return "us-east-1" if value == "" else value

    @field_validator("address")
    @classmethod
    def _is_one_computer(cls, value: str | None) -> str | None:
        return None if value is None else _only_a_computer(value)

    def missing(self) -> tuple[str, ...]:
        needed = {
            "address": self.store is not StoreAt.AMAZON and not self.address,
            "key_id": self.sign_in is S3SignIn.KEYS and not self.key_id,
            "profile": self.sign_in is S3SignIn.PROFILE and not self.profile,
        }
        return tuple(name for name, is_missing in needed.items() if is_missing)

    # A value stays in the settings when the user changes the store, and does not count then.

    @property
    def other_address(self) -> str | None:
        return None if self.store is StoreAt.AMAZON else self.address

    @property
    def role_to_take(self) -> str | None:
        return self.role if self.store is StoreAt.AMAZON else None


class AzureSignIn(StrEnum):
    KEY = "key"
    SIGNATURE = "signature"
    """A shared access signature. Microsoft also calls it SAS token."""
    APP = "app"
    USER = "user"


class AzureBlobSettings(Settings):
    account: str = Field(max_length=500)
    """The address of the storage account. The user can also enter only its name."""
    sign_in: AzureSignIn = AzureSignIn.KEY
    tenant: str | None = Field(default=None, pattern=_COMPANY)
    client_id: str | None = Field(default=None, pattern=_CLIENT_ID)
    container: str = Field(default="", pattern=r"^[a-z0-9$-]{0,63}$")
    prefix: str = Field(default="", max_length=1024)
    place: str = Field(default="", max_length=2000)

    @field_validator("tenant", "client_id", mode="before")
    @classmethod
    def _nothing_is_none(cls, value: Any) -> Any:
        return None if value == "" else value

    @field_validator("account")
    @classmethod
    def _is_a_storage_account(cls, value: str) -> str:
        if _AZURE_ACCOUNT.fullmatch(value):
            return f"https://{value}{_AZURE_BLOB}"
        address = _only_a_computer(value if "://" in value else f"https://{value}")
        name, _, rest = (urlsplit(address).hostname or "").partition(".")
        # Also “z01.blob.storage.azure.net”, and the clouds of single countries.
        is_blob = f".{rest}".find(".blob.") >= 0
        if not address.startswith("https://") or not _AZURE_ACCOUNT.fullmatch(name) or not is_blob:
            raise ValueError("not a storage account")
        return address

    def missing(self) -> tuple[str, ...]:
        if self.sign_in not in {AzureSignIn.APP, AzureSignIn.USER}:
            return ()
        return tuple(name for name in ("tenant", "client_id") if not getattr(self, name))

    @property
    def host(self) -> str:
        return urlsplit(self.account).hostname or ""

    @property
    def account_name(self) -> str:
        return self.host.partition(".")[0]


class GoogleSignInWith(StrEnum):
    KEY = "key"
    """The key file of a service account."""
    USER = "user"


class _GoogleSettings(Settings):
    sign_in: GoogleSignInWith = GoogleSignInWith.KEY
    client_id: str | None = Field(default=None, pattern=_GOOGLE_CLIENT)

    @field_validator("client_id", mode="before")
    @classmethod
    def _nothing_is_none(cls, value: Any) -> Any:
        return None if value == "" else value

    def missing(self) -> tuple[str, ...]:
        by_user = self.sign_in is GoogleSignInWith.USER
        return ("client_id",) if by_user and not self.client_id else ()


class GoogleDriveSettings(_GoogleSettings):
    drive: str = Field(default="", pattern=_GOOGLE_ID)
    """The ID of a shared drive. Empty for My Drive, and for a folder that somebody shared."""
    folder: str = Field(default="", pattern=_GOOGLE_ID)
    """The ID of a folder, or “root” for all of My Drive."""
    place: str = Field(default="", max_length=2000)


class GoogleStorageSettings(_GoogleSettings):
    project: str = Field(default="", pattern=r"^[a-z0-9.:-]{0,100}$")
    """Only for the list of buckets. A service account knows its own."""
    bucket: str = Field(default="", pattern=r"^[a-z0-9._-]{0,222}$")
    prefix: str = Field(default="", max_length=1024)
    place: str = Field(default="", max_length=2000)


class ConfluenceAt(StrEnum):
    CLOUD = "cloud"
    INSIDE = "inside"
    """The company runs it, in its own network or on this computer."""
    INTERNET = "internet"
    """The company runs it, and it can be reached from the internet."""


class ConfluenceSettings(Settings):
    at: ConfluenceAt = ConfluenceAt.CLOUD
    address: str = Field(max_length=500)
    """For example https://company.atlassian.net, or https://wiki.example/confluence."""
    email: str | None = Field(default=None, pattern=r"^[^\s:@]+@[^\s:@]+$", max_length=320)
    """Of the user or the service account that the token of the cloud belongs to."""
    token_has_scopes: bool = True
    """The user chose at Atlassian what the token may do. Only for the cloud."""
    space: str = Field(default="", pattern=r"^(\*|[^\s/?#*]*)$", max_length=256)
    """The key of a space, or “*” for all but the personal ones."""
    place: str = Field(default="", max_length=2000)

    @field_validator("email", mode="before")
    @classmethod
    def _nothing_is_none(cls, value: Any) -> Any:
        return None if value == "" else value

    @field_validator("address")
    @classmethod
    def _is_an_address(cls, value: str) -> str:
        return _address(value if "://" in value else f"https://{value}")

    @model_validator(mode="after")
    def _is_the_cloud(self) -> Self:
        parts = urlsplit(self.address)
        host = parts.hostname or ""
        in_cloud = parts.scheme == "https" and host.endswith((".atlassian.net", ".jira.com"))
        if in_cloud != (self.at is ConfluenceAt.CLOUD):
            raise ValueError("not where this Confluence is")
        return self

    @property
    def base(self) -> str:
        """Without the part that people copy along, such as “/wiki/home” in the cloud."""
        if self.at is not ConfluenceAt.CLOUD:
            return self.address
        return f"https://{urlsplit(self.address).hostname}"

    def missing(self) -> tuple[str, ...]:
        return ("email",) if self.at is ConfluenceAt.CLOUD and not self.email else ()


class ShareAt(StrEnum):
    INSIDE = "inside"
    INTERNET = "internet"
    """Such as Azure Files. Then only a connection that is encrypted is good enough."""


class SmbSettings(Settings):
    at: ShareAt = ShareAt.INSIDE
    address: str = Field(max_length=1000)
    r"""``\\files\claims`` or ``smb://files.example/claims``. When somebody enters more, the rest
    becomes ``folder``."""
    folder: str = Field(default="", max_length=2000)
    user: str = Field(pattern=r"^[^\x00-\x1f/:*?\"<>|]+$", max_length=320)
    r"""``COMPANY\name`` or ``name@company.example``, or only a name."""
    place: str = Field(default="", max_length=2000)

    @model_validator(mode="before")
    @classmethod
    def _folder_in_the_address(cls, values: Any) -> Any:
        if not isinstance(values, Mapping) or not isinstance(values.get("address"), str):
            return values
        typed = values["address"].strip()
        host, share, folder = _share(typed)
        address = f"smb://{host}/{quote(share)}" if _is_smb_link(typed) else f"\\\\{host}\\{share}"
        return {**values, "address": address, "folder": values.get("folder") or folder}

    @field_validator("folder")
    @classmethod
    def _is_below_the_share(cls, value: str) -> str:
        parts = [part for part in value.replace("\\", "/").split("/") if part]
        if not {".", ".."}.isdisjoint(parts):
            raise ValueError("not a folder")
        return "/".join(parts)

    @property
    def host(self) -> str:
        return urlsplit(f"//{_share(self.address)[0]}").hostname or ""

    @property
    def port(self) -> int:
        return urlsplit(f"//{_share(self.address)[0]}").port or _SMB_PORT

    @property
    def share(self) -> str:
        return _share(self.address)[1]


def _is_smb_link(address: str) -> bool:
    return address.lower().startswith("smb://")


def _share(address: str) -> tuple[str, str, str]:
    r"""The computer with its port, the share, and the folder in it. In ``\\server\share``, a
    “%” is only a “%”."""
    if _is_smb_link(address):
        parts = [unquote(part) for part in address[6:].split("/")]
    else:
        parts = address.replace("\\", "/").lstrip("/").split("/")
    host, share, *folders = [*parts, "", ""]
    if (
        not _SHARE_HOST.fullmatch(host)
        or urlsplit(f"//{host}").port == 0
        or not _SHARE_NAME.fullmatch(share)
    ):
        raise ValueError("not the address of a share")
    return host.lower(), share, "/".join(part for part in folders if part)


def _only_a_computer(address: str) -> str:
    """An address without a path, a name or a password in it."""
    checked = _address(address)
    if urlsplit(checked).path:
        raise ValueError("not the address of a computer")
    return checked


def _address(address: str) -> str:
    """An address without a name, a password or a question in it, and without the last “/”."""
    parts = urlsplit(address)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
    ):
        raise ValueError("not an address")
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}{parts.path.rstrip('/')}"
