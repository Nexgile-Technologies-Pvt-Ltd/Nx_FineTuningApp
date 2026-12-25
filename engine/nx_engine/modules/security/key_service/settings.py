"""Where the key service of the customer is. The admin of the server says so in two files.

They lie beside the other secrets of the server, and no screen can change them: whoever can sign in to the app
must not be able to choose another key service, because that would take away the control of the customer.

    key-service.json     what is not secret, for example {"kind": "azure", "address": …, "key": …}
    key-service-login    the password of the app at the key service, if it needs one
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, replace
from typing import Any, Final

from nx_engine.contracts.security import EgressPurpose, EgressRule, Secret, SecurityError
from nx_engine.core.types import utc_now
from nx_engine.modules.security.encryption.server_key import ServerKeyError, folder
from nx_engine.modules.security.vault.settings import (
    KINDS,
    Kind,
    VaultSettings,
    aws_address,
    checked,
    places,
)

FILE: Final = "key-service.json"
LOGIN: Final = "key-service-login"
GOOGLE: Final = "https://cloudkms.googleapis.com"
NAMES: Final[Mapping[Kind, str]] = {
    "hashicorp": "HashiCorp Vault or OpenBao (Transit)",
    "azure": "Azure Key Vault",
    "aws": "AWS Key Management Service",
    "google": "Google Cloud KMS",
}
_KEYS: Final[Mapping[Kind, tuple[str, str]]] = {
    "hashicorp": (r"[\w.-]{1,200}", "the name of a key in the engine “Transit”"),
    "azure": (r"[0-9a-zA-Z-]{1,127}", "the name of a key in the vault, without its address"),
    "aws": (r"[\w/:-]{1,2048}", "the ID, the alias or the ARN of a key"),
    "google": (
        r"projects/[^/\s]+/locations/[^/\s]+/keyRings/[\w-]+/cryptoKeys/[\w-]+",
        "projects/…/locations/…/keyRings/…/cryptoKeys/…",
    ),
}
_FIELDS: Final = frozenset(
    {it.name for it in fields(VaultSettings)} - {"test_path", "begins_with", "version"}
)
_STARTED: Final = utc_now()


@dataclass(frozen=True, slots=True, kw_only=True)
class KeyServiceSettings:
    kind: Kind
    key: str
    login: VaultSettings
    """The address, and how the app logs in. The same as for a vault with passwords."""

    @property
    def name(self) -> str:
        """Says which key this is, for people and for the database. It holds nothing secret."""
        where = "" if self.kind == "google" else f"{self.login.address.partition('://')[2]}/"
        middle = f"{self.login.mount}/" if self.kind == "hashicorp" else ""
        return f"{self.kind}:{where}{middle}{self.key}"


def from_files() -> Sequence[KeyServiceSettings]:
    """The key services, the one to use first. The others only open what they have locked before."""
    try:
        text = (folder() / FILE).read_text("utf-8")
    except FileNotFoundError:
        return ()
    except (OSError, UnicodeDecodeError) as error:
        raise _wrong("cannot be read") from error
    try:
        found = json.loads(text)
    except ValueError as error:
        raise _wrong("is not valid JSON") from error
    if not isinstance(found, dict) or not isinstance(earlier := found.pop("earlier", []), list):
        raise _wrong("needs the form that docs/customer-keys.md shows")
    return [_read(it) for it in (found, *earlier)]


def login() -> Secret:
    try:
        text = (folder() / LOGIN).read_text("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        text = ""
    if not text:
        raise ServerKeyError(
            f"The file `{LOGIN}` of this server is missing, or it cannot be read.",
            next_step=f"Add `{LOGIN}` to the secret of this server, with the password for the key service.",
        )
    return Secret(text)


def addresses(settings: Sequence[KeyServiceSettings]) -> Sequence[EgressRule]:
    """The admin of the server has allowed these. Nobody can take them back in the app."""
    return [
        EgressRule(
            id=f"server:key_service:{target.host}:{target.port}", purpose=EgressPurpose.KEY_SERVICE,
            host=target.host, port=target.port, internal=internal, managed=True,
            note="The key service of this server", added_at=_STARTED,
        )
        for it in settings
        for target, internal in places(it.kind, it.login)
    ]  # fmt: skip


def _read(given: object) -> KeyServiceSettings:
    if not isinstance(given, dict):
        raise _wrong("needs the form that docs/customer-keys.md shows")
    values: dict[str, Any] = dict(given)
    kind, key = values.pop("kind", None), values.pop("key", None)
    if kind not in KINDS:
        raise _wrong(f"needs a `kind`: {', '.join(KINDS)}")
    pattern, says = _KEYS[kind]
    if not isinstance(key, str) or not re.fullmatch(pattern, key):
        raise _wrong(f"needs a `key`: {says}")
    if unknown := sorted(set(values) - _FIELDS):
        raise _wrong(f"has a value that the app does not know: `{unknown[0]}`")
    internal = values.pop("internal", False)
    if not isinstance(internal, bool) or not all(isinstance(it, str) for it in values.values()):
        raise _wrong("has a value of the wrong kind")
    if values.get("way", "computer") not in ("credential", "token", "computer"):
        raise _wrong("needs a `way`: credential, token or computer")
    if kind == "google":
        values["google_project"] = key.split("/")[1]
    if kind == "hashicorp":
        values.setdefault("mount", "transit")
    known: dict[str, Any] = {"way": "computer", "test_path": "key", "internal": internal, **values}
    try:
        found = checked(kind, VaultSettings(**known))
    except SecurityError as error:
        raise _wrong(f"is not right. {error.detail}") from None
    if kind == "google":
        found = replace(found, address=GOOGLE)
    if kind == "aws" and not values.get("address"):
        found = replace(found, address=aws_address("kms", found.region))
    return KeyServiceSettings(kind=kind, key=key, login=found)


def _wrong(what: str) -> ServerKeyError:
    return ServerKeyError(f"The file `{FILE}` of this server {what}.".replace("..", "."))
