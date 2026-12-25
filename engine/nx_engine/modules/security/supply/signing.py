"""Our own signatures: for the lists of the packs and for the record of a release.

The installers are signed with the certificates of Windows and Apple as well (E03.5). Ours cover
what those do not: packs, updates on Linux, and the way from a file back to its commit.

The format is that of the packs (docs/decisions/E15.2.md): Ed25519 over the exact bytes of the
file, in `<file>.sig` as `{"key": <key ID>, "ed25519": <base64>}`. The plan for the keys is in
docs/decisions/E20.5.md.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

TRUSTED = Path(__file__).with_name("keys.json")


class SigningError(Exception):
    """The file is not signed, or not with a key that we trust."""


class Role(StrEnum):
    CURRENT = "current"
    """The release build signs with it."""
    SPARE = "spare"
    """Kept offline. Every app trusts it already, so it can take over on the same day."""
    WITHDRAWN = "withdrawn"
    """Lost or stolen. Kept in the list so that its ID is never used again."""


@dataclass(frozen=True, slots=True)
class PublicKey:
    id: str
    ed25519: str
    role: Role
    since: str
    note: str = ""


def key_id(public: Ed25519PublicKey) -> str:
    return "nx-" + hashlib.sha256(public.public_bytes_raw()).hexdigest()[:16]


def new_key(password: str) -> tuple[bytes, str, str]:
    """The private key, encrypted with the password, then its ID and its public part."""
    if len(password) < 16:
        raise SigningError("The password of a signing key needs at least 16 characters.")
    private = Ed25519PrivateKey.generate()
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(password.encode()),
    )
    public = private.public_key()
    return pem, key_id(public), base64.b64encode(public.public_bytes_raw()).decode()


def open_key(pem: bytes, password: str) -> Ed25519PrivateKey:
    try:
        private = serialization.load_pem_private_key(pem, password.encode())
    except (ValueError, TypeError) as error:
        raise SigningError("The signing key cannot be opened with this password.") from error
    if not isinstance(private, Ed25519PrivateKey):
        raise SigningError("This is not an Ed25519 key.")
    return private


def read_keys(file: Path = TRUSTED) -> list[PublicKey]:
    """Raises SigningError when the list cannot be right, such as two current keys."""
    try:
        entries: list[dict[str, Any]] = json.loads(file.read_text("utf-8"))["keys"]
        keys = [PublicKey(**{**entry, "role": Role(entry["role"])}) for entry in entries]
        right = all(key.id == key_id(_public(key.ed25519)) for key in keys)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise SigningError(f"{file.name} cannot be read: {error}") from error
    if not right:
        raise SigningError(f"{file.name}: an ID does not belong to its key.")
    if len({key.id for key in keys}) != len(keys):
        raise SigningError(f"{file.name} names a key twice.")
    for role in (Role.CURRENT, Role.SPARE):
        if keys and sum(key.role is role for key in keys) != 1:
            raise SigningError(f"{file.name} needs exactly one {role.value} key.")
    return keys


def trusted(keys: list[PublicKey]) -> dict[str, str]:
    """What the app needs: ID and public part of the keys that count."""
    return {key.id: key.ed25519 for key in keys if key.role is not Role.WITHDRAWN}


def sign(content: bytes, private: Ed25519PrivateKey, keys: list[PublicKey]) -> bytes:
    """Refuses a key that no app would trust, before a release goes out with it."""
    name = key_id(private.public_key())
    if name not in trusted(keys):
        raise SigningError(f"No app trusts the key {name}. It is not in keys.json, or withdrawn.")
    signature = base64.b64encode(private.sign(content)).decode()
    return (json.dumps({"key": name, "ed25519": signature}) + "\n").encode()


def verify(content: bytes, signature: bytes, keys: Mapping[str, str]) -> str:
    """Return the ID of the key. Raises SigningError."""
    try:
        data = json.loads(signature)
        name, value = str(data["key"]), base64.b64decode(data["ed25519"], validate=True)
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise SigningError("The signature cannot be read.") from None
    if name not in keys:
        raise SigningError(f"It is signed with the key {name[:40]}, which is not trusted.")
    try:
        _public(keys[name]).verify(value, content)
    except InvalidSignature:
        raise SigningError("The signature is wrong. The file was changed after signing.") from None
    return name


def _public(text: str) -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(text, validate=True))
