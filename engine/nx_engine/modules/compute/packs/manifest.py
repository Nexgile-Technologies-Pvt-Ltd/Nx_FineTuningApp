"""The description of a pack: a signed list of parts with their digests.

A pack is built from *parts*: a Python for the pack alone, wheels, and programs such as
the llama.cpp server. The list names the address, the size and the SHA-256 of each part.
The signature covers the exact bytes of the list, so it covers every byte of the pack.

A part comes from the address of its own publisher, such as PyPI. We do not pass it on.
For a computer without internet, `bundle.py` puts the list and all parts into one file.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Annotated, Literal, Self

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator

from nx_engine.contracts.compute import (
    GpuVendor,
    Machine,
    OperatingSystem,
    PackKind,
    PackNotTrustedError,
)

SCHEMA = "nx.pack/v1"
MAX_MANIFEST_BYTES = 4 * 1024 * 1024

_VERSION = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,63}")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def safe_relative(text: str) -> str:
    """A path that stays inside the folder of the pack, on every system."""
    path = PurePosixPath(text)
    wrong = (
        not text
        or path.is_absolute()
        or "\\" in text
        or ":" in text
        or "\0" in text
        or any(part in ("..", ".") for part in text.split("/"))
    )
    if wrong:
        raise ValueError(f"{text!r} is not a path inside the pack")
    return path.as_posix()


def _digest(text: str) -> str:
    if not _DIGEST.fullmatch(text):
        raise ValueError("must be 64 lowercase hexadecimal digits")
    return text


def _version(text: str) -> str:
    if not _VERSION.fullmatch(text) or ".." in text:
        raise ValueError("must be a short version such as 2026.12.1")
    return text


def _secure_url(text: str) -> str:
    if not text.startswith("https://"):
        raise ValueError("must start with https://")
    return text


Relative = Annotated[str, AfterValidator(safe_relative)]
Sha256 = Annotated[str, AfterValidator(_digest)]
Version = Annotated[str, AfterValidator(_version)]


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Platform(_Part):
    os: OperatingSystem
    architecture: Literal["x86_64", "arm64"]


class GpuNeeds(_Part):
    vendor: GpuVendor
    minimum_driver: str | None = None
    """The major version, for example "580"."""


class Part(_Part):
    name: Annotated[str, Field(min_length=1, max_length=300)]
    url: Annotated[str, AfterValidator(_secure_url)]
    size: Annotated[int, Field(gt=0)]
    sha256: Sha256
    format: Literal["wheel", "tar", "zip", "file"]
    to: Relative | Literal[""] = ""
    """The folder inside the pack. Wheels go to `site` instead."""
    strip: Annotated[int, Field(ge=0, le=5)] = 0
    """How many leading folders of the archive to leave out."""
    only: tuple[Relative, ...] = ()
    """Unpack only what lies below these paths. Empty means everything."""
    passes_on_to: tuple[str, ...] = ()
    """Other servers that the address leads to. The user sees and allows them too."""
    licence: str
    homepage: str = ""


class Manifest(_Part):
    schema_: Literal["nx.pack/v1"] = Field(default="nx.pack/v1", alias="schema")
    kind: PackKind
    version: Version
    name: str
    platform: Platform
    gpu: GpuNeeds | None = None
    parts: Annotated[tuple[Part, ...], Field(min_length=1)]
    site: Relative | None = None
    """Where wheels are unpacked, for example `python/lib/python3.12/site-packages`."""
    prefix: Relative | None = None
    """Where the data files of wheels go, for example `python`."""
    programs: Mapping[str, Relative]
    """Name to path, for example `python` to `python/bin/python3.12`."""
    installed_size: Annotated[int, Field(gt=0)]

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    @model_validator(mode="after")
    def _wheels_need_a_place(self) -> Self:
        if any(part.format == "wheel" for part in self.parts) and not (self.site and self.prefix):
            raise ValueError("site and prefix are needed when a part is a wheel")
        if len({part.sha256 for part in self.parts}) != len(self.parts):
            raise ValueError("a part is listed twice")
        return self

    @property
    def download_size(self) -> int:
        return sum(part.size for part in self.parts)

    def to_bytes(self) -> bytes:
        data = self.model_dump(mode="json", by_alias=True)
        return (json.dumps(data, indent=1, ensure_ascii=False, sort_keys=True) + "\n").encode()


def architecture(machine: Machine) -> str:
    """One name for each processor type. Systems call the same one by different names."""
    name = (machine.architecture or "").lower()
    return {"amd64": "x86_64", "x64": "x86_64", "aarch64": "arm64"}.get(name, name)


@dataclass(frozen=True, slots=True)
class SignedManifest:
    """A list whose signature was checked. Only `open_manifest` makes one."""

    manifest: Manifest
    raw: bytes
    signature: bytes
    key_id: str


TrustedKeys = Mapping[str, str]
"""Key ID to Ed25519 public key, in base64."""


def open_manifest(raw: bytes, signature: bytes, keys: TrustedKeys) -> SignedManifest:
    """Check the signature first, and read the list only when it is good.

    Raises PackNotTrustedError. The signature file is JSON: `{"key": ..., "ed25519": ...}`.
    """
    if len(raw) > MAX_MANIFEST_BYTES:
        raise PackNotTrustedError("The list of this pack is far too large.")
    try:
        data = json.loads(signature)
        key_id, value = str(data["key"]), base64.b64decode(data["ed25519"], validate=True)
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise PackNotTrustedError("The signature of this pack cannot be read.") from None
    if key_id not in keys:
        raise PackNotTrustedError(
            f"This pack is signed with the key “{key_id[:40]}”, which this app does not know."
        )
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(keys[key_id], validate=True))
        key.verify(value, raw)
    except (InvalidSignature, ValueError):
        raise PackNotTrustedError(
            "The signature of this pack is wrong. Its list was changed after signing."
        ) from None
    try:
        manifest = Manifest.model_validate_json(raw)
    except ValidationError as error:
        first = error.errors(include_input=False, include_url=False)[0]
        place = ".".join(str(part) for part in first["loc"])
        raise PackNotTrustedError(
            f"This version of the app cannot read the list of this pack ({place}: {first['msg']}).",
            next_step="Update the app, then try again.",
        ) from None
    return SignedManifest(manifest, raw, signature, key_id)


def sign(raw: bytes, key_id: str, private_key: Ed25519PrivateKey) -> bytes:
    """Used by the release build. The private key never comes near this repository."""
    value = base64.b64encode(private_key.sign(raw)).decode()
    return json.dumps({"key": key_id, "ed25519": value}).encode()
