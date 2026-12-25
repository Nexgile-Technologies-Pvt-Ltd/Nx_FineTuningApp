"""Where a vault of the customer is, and how the app logs in to it."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Any, Final, Literal

from nx_engine.contracts.security import SecurityError, VaultReferenceError
from nx_engine.modules.security.egress.addresses import (
    CLOUD_HOST,
    LOOPBACK_HOSTS,
    BadAddressError,
    Target,
    read_url,
)
from nx_engine.modules.security.vault.references import clean_path, is_reference

type Kind = Literal["hashicorp", "azure", "aws", "google"]
type Way = Literal["credential", "token", "computer"]
"""How the app logs in. `credential`: with a name and a password for programs. `token`: with a token that
an admin made. `computer`: the cluster or the cloud knows this computer, so there is no password at all."""

KINDS: Final[Mapping[Kind, str]] = {
    "hashicorp": "HashiCorp Vault or OpenBao",
    "azure": "Azure Key Vault",
    "aws": "AWS Secrets Manager",
    "google": "Google Secret Manager",
}
GOOGLE: Final = "https://secretmanager.googleapis.com"
GOOGLE_LOGIN: Final = "https://oauth2.googleapis.com/token"
CLOUD_COMPUTER: Final = f"http://{CLOUD_HOST}"
"""Where Azure and Google tell a computer in their cloud who it is. Only that computer can reach it."""


@dataclass(frozen=True, slots=True)
class AzureCloud:
    ending: str
    login: str
    resource: str


AZURE_CLOUDS: Final[Sequence[AzureCloud]] = (
    AzureCloud(".vault.azure.net", "https://login.microsoftonline.com", "https://vault.azure.net"),
    AzureCloud(".vault.azure.cn", "https://login.chinacloudapi.cn", "https://vault.azure.cn"),
    AzureCloud(
        ".vault.usgovcloudapi.net",
        "https://login.microsoftonline.us",
        "https://vault.usgovcloudapi.net",
    ),
)
"""https://learn.microsoft.com/azure/key-vault/general/access-behind-firewall"""


class VaultNotValidError(SecurityError):
    code = "security.vault_not_valid"
    status = 422
    title = "This vault cannot be added"
    next_step = "Correct the settings, then try again."


@dataclass(frozen=True, slots=True, kw_only=True)
class VaultSettings:
    """Nothing here is secret. Which fields count depends on the kind."""

    way: Way
    begins_with: str = ""
    """The app reads only what lies here. Whoever builds in the project can use all of it."""
    test_path: str
    """A secret that the app reads when somebody adds, changes or tests the vault."""
    address: str = ""
    internal: bool = False
    """The admin says that the address is inside the network of the company."""
    client_id: str = ""
    """The role ID of an AppRole, the application ID in Azure, or the ID of an access key in AWS."""
    namespace: str = ""
    mount: str = "secret"
    version: Literal[1, 2] = 2
    login_path: str = ""
    role: str = ""
    """For `computer` in a Kubernetes cluster: the role that the vault has for this app."""
    tenant: str = ""
    region: str = ""
    google_project: str = ""


_GUID: Final = r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}"
_NAMES: Final[Mapping[Kind, tuple[str, str]]] = {
    "hashicorp": (r"[^\x00-\x1f\x7f]{1,400}", ""),
    "azure": (r"[0-9a-zA-Z-]{1,127}", "In Azure, a name has only letters, digits and “-”."),
    "aws": (
        r"[a-zA-Z0-9/_+=.@!:-]{1,512}",
        "In AWS, a name has only letters, digits and / _ + = . @ - ! :",
    ),
    "google": (r"[a-zA-Z0-9_-]{1,255}", "In Google Cloud, a name has only letters, digits, “_” and “-”."),
}  # fmt: skip


def checked(kind: Kind, settings: VaultSettings) -> VaultSettings:
    """The same settings, tidy, and without what this kind does not need."""
    found = replace(
        settings, begins_with=settings.begins_with.strip(), test_path=settings.test_path.strip()
    )
    common = VaultSettings(
        way=found.way,
        begins_with=found.begins_with,
        test_path=found.test_path,
        internal=found.internal,
    )
    if found.way == "token" and kind != "hashicorp":
        raise VaultNotValidError(f"{KINDS[kind]} has no login with a token that stays.")
    ours = {"hashicorp": _hashicorp, "azure": _azure, "aws": _aws, "google": _google}[kind]
    result = replace(common, **ours(found))
    if kind == "hashicorp" and result.begins_with:
        # Here a path has folders. “claims” must not open “claims-hr”.
        result = replace(result, begins_with=result.begins_with.strip("/") + "/")
    if is_reference(result.test_path):
        raise VaultNotValidError(
            "The secret for the test needs its path only, without the name of the vault in front."
        )
    try:
        check_path(kind, result, result.test_path.partition("#")[0])
    except VaultReferenceError as error:
        raise VaultNotValidError(f"The secret for the test: {error.detail}") from None
    return result


def check_path(kind: Kind, settings: VaultSettings, path: str) -> str:
    """Whether the app may ask this vault for this path."""
    pattern, says = _NAMES[kind]
    clean_path(path)
    if not re.fullmatch(pattern, path):
        raise VaultReferenceError(says or "This path is too long.")
    if not path.startswith(settings.begins_with):
        raise VaultReferenceError(
            f"The app may only read what begins with “{settings.begins_with}” in this vault.",
            next_step="Use another path, or ask an admin of this app to add the other part of the vault.",
        )
    return path


def _place(kind: Kind, it: VaultSettings) -> dict[str, Any]:
    """The part of the settings that says where the vault is."""
    if kind == "google":
        return {"address": GOOGLE}
    if kind == "aws":
        region = it.region.strip()
        if not re.fullmatch(r"[a-z]{2,5}(-[a-z]+)+-\d{1,2}", region):
            raise VaultNotValidError("The region is not valid. It looks like eu-central-1.")
        own = it.address.strip()
        address = _address(own) if own else aws_address("secretsmanager", region)
        return {"address": address, "region": region}
    address = _address(it.address)
    if kind == "hashicorp":
        return {"address": address, "internal": it.internal or _is_here(address)}
    if azure_cloud(address) is None:
        endings = ", ".join(cloud.ending for cloud in AZURE_CLOUDS)
        raise VaultNotValidError(
            f"The address of a vault in Azure ends with one of these: {endings}."
        )
    return {"address": address}


def _hashicorp(it: VaultSettings) -> dict[str, Any]:
    place = _place("hashicorp", it)
    if it.way == "credential" and not it.client_id.strip():
        raise VaultNotValidError("The role ID of the AppRole is missing.")
    if it.way == "computer" and not it.role.strip():
        raise VaultNotValidError("The name of the role for Kubernetes is missing.")
    usual = {"credential": "approle", "computer": "kubernetes", "token": ""}[it.way]
    return place | {
        "namespace": _path_of(it.namespace, "The namespace"),
        "mount": _path_of(it.mount, "The name of the secrets engine") or "secret",
        "version": it.version,
        "login_path": usual and (_path_of(it.login_path, "The path of the login") or usual),
        "client_id": it.client_id.strip() if it.way == "credential" else "",
        "role": it.role.strip() if it.way == "computer" else "",
    }


def _azure(it: VaultSettings) -> dict[str, Any]:
    place = _place("azure", it)
    tenant, client = it.tenant.strip(), it.client_id.strip()
    needed = [(tenant, "directory (tenant) ID"), (client, "application (client) ID")]
    for text, name in needed:
        if (text or it.way == "credential") and not re.fullmatch(_GUID, text):
            raise VaultNotValidError(f"The {name} is not valid.")
    return place | {"tenant": tenant, "client_id": client}


def _aws(it: VaultSettings) -> dict[str, Any]:
    place, key = _place("aws", it), it.client_id.strip()
    if it.way == "credential" and not re.fullmatch(r"\w{16,128}", key):
        raise VaultNotValidError("The ID of the access key is not valid.")
    return place | {"client_id": key if it.way == "credential" else ""}


def _google(it: VaultSettings) -> dict[str, Any]:
    project = it.google_project.strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9:.-]{2,99}", project):
        raise VaultNotValidError("The ID of the project in Google Cloud is not valid.")
    return _place("google", it) | {"google_project": project}


def azure_cloud(address: str) -> AzureCloud | None:
    host = read_url(address).host
    return next((cloud for cloud in AZURE_CLOUDS if host.endswith(cloud.ending)), None)


@lru_cache(maxsize=64)
def aws_address(service: str, region: str) -> str:
    """From the list of clouds that botocore brings along."""
    from botocore.loaders import create_loader  # egress: reads a file of the package

    for partition in create_loader().load_data("partitions")["partitions"]:
        if region in partition["regions"] or re.match(partition["regionRegex"], region):
            return f"https://{service}.{region}.{partition['outputs']['dnsSuffix']}"
    return f"https://{service}.{region}.amazonaws.com"


def places(kind: Kind, settings: VaultSettings) -> Sequence[tuple[Target, bool]]:
    """Every address that the app needs for this vault, and whether it is inside the network."""
    found = [(settings.address, settings.internal)]
    if kind == "azure":
        cloud = azure_cloud(settings.address)
        assert cloud is not None
        if settings.way == "credential":
            found.append((cloud.login, False))
        else:  # which of the two it is depends on where the app runs
            found += [(cloud.login, False), (CLOUD_COMPUTER, True)]
    elif kind == "aws" and settings.way == "computer":
        found.append((aws_address("sts", settings.region), settings.internal))
    elif kind == "google":
        found.append(
            (GOOGLE_LOGIN, False) if settings.way == "credential" else (CLOUD_COMPUTER, True)
        )
    return [(read_url(address), internal) for address, internal in found]


def hosts(kind: Kind, settings: VaultSettings) -> Sequence[str]:
    """The same for people, while somebody still fills in the form. Empty until it says where the vault is."""
    try:
        found = places(kind, replace(settings, **_place(kind, settings)))
    except VaultNotValidError:
        return ()
    usual = {"https": 443, "http": 80}
    return [
        target.host if target.port == usual[target.scheme] else f"{target.host}:{target.port}"
        for target, _ in found
    ]


def _address(text: str) -> str:
    text = text.strip().rstrip("/")
    try:
        target = read_url(text)
    except BadAddressError as error:
        raise VaultNotValidError(str(error)) from None
    if target.scheme != "https" and not (target.scheme == "http" and _is_here(text)):
        raise VaultNotValidError("The address of a vault begins with https://.")
    rest = text.split("://", 1)[1]
    if any(c in rest for c in "/?#@"):
        raise VaultNotValidError("Enter only the address of the vault, without a path behind it.")
    return text


def _is_here(address: str) -> bool:
    """A helper of the vault on the same computer, such as an agent beside the app in one pod."""
    return read_url(address).host in LOOPBACK_HOSTS


def _path_of(text: str, name: str) -> str:
    text = text.strip().strip("/")
    try:
        return clean_path(text) if text else ""
    except VaultReferenceError as error:
        raise VaultNotValidError(f"{name}: {error.detail}") from None
