"""The file with a newer list. It is signed by us, so it does not matter how it got here.

    {"format": "nx-catalogue", "version": 1, "key": "nx-…", "ed25519": "…", "catalogue": "…"}

`catalogue` is the exact text of `data/catalogue.json`, and the signature covers these bytes. It is one
file, so that somebody can carry it to a computer without internet.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Mapping
from importlib import resources
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from nx_engine.contracts.catalogue import CatalogueError
from nx_engine.modules.catalogue import installed

FORMAT, VERSION = "nx-catalogue", 1
MAX_BYTES = 8 * 1024 * 1024
DEVELOPMENT_KEY = "development"

type TrustedKeys = Mapping[str, str]
"""The public keys by their ID, in base64."""


class UpdateError(CatalogueError):
    """The file cannot be used. Nothing was changed."""

    code = "catalogue.update_not_readable"
    status = 422
    next_step = (
        "Get the file again from where it came from. It has to be the whole file, unchanged."
    )


class UpdateNotTrustedError(UpdateError):
    """The signature is missing or wrong."""

    code = "catalogue.update_not_trusted"
    next_step = "Do not use this file. Ask for a new one from where the app comes from."


class UpdateNeedsNewAppError(UpdateError):
    code = "catalogue.update_needs_new_app"
    status = 409
    next_step = "Update the app. A new version brings the newest list with it."


def trusted_keys() -> TrustedKeys:
    """The release build writes them. The app of a release knows no other keys."""
    file = resources.files("nx_engine.modules.catalogue").joinpath("data", "keys.json")
    keys: TrustedKeys = json.loads(file.read_text("utf-8"))
    return keys


def development_key(place: Path) -> Ed25519PrivateKey:
    """A key of this computer. It is made here, and is worth nothing anywhere else."""
    if not place.is_file():
        place.parent.mkdir(parents=True, exist_ok=True)
        place.touch(mode=0o600)
        place.write_bytes(Ed25519PrivateKey.generate().private_bytes_raw())
    return Ed25519PrivateKey.from_private_bytes(place.read_bytes())


def public_part(key: Ed25519PrivateKey) -> str:
    return base64.b64encode(key.public_key().public_bytes_raw()).decode()


def sign(catalogue: str, key_id: str, key: Ed25519PrivateKey) -> bytes:
    """Make an update file. It has to be a list that this version of the app can read."""
    installed.read_catalogue(json.loads(catalogue))
    signature = base64.b64encode(key.sign(catalogue.encode())).decode()
    return json.dumps(
        {
            "format": FORMAT,
            "version": VERSION,
            "key": key_id,
            "ed25519": signature,
            "catalogue": catalogue,
        }
    ).encode()


def open_signed(content: bytes, keys: TrustedKeys) -> tuple[installed.InstalledCatalogue, str]:
    """The list and the ID of its key. The signature is checked before the list is read."""
    if len(content) > MAX_BYTES:
        raise UpdateError("This file is far too large for a list of models.")
    try:
        data = json.loads(content)
        if data["format"] != FORMAT:
            raise ValueError
        version = int(data["version"])
    except (ValueError, KeyError, TypeError, RecursionError):
        raise UpdateError("This file is not a list of models for this app.") from None
    if version != VERSION:
        raise UpdateNeedsNewAppError("This list was made for a newer version of the app.")
    try:
        key_id, text = str(data["key"]), str(data["catalogue"])
        signature = base64.b64decode(data["ed25519"], validate=True)
    except (KeyError, TypeError, ValueError, binascii.Error):
        raise UpdateNotTrustedError("The signature of this list cannot be read.") from None
    if key_id not in keys:
        raise UpdateNotTrustedError(
            f"This list is signed with the key “{key_id[:40]}”, which this app does not know."
        )
    try:
        public = Ed25519PublicKey.from_public_bytes(base64.b64decode(keys[key_id], validate=True))
        public.verify(signature, text.encode())
    except (InvalidSignature, ValueError):
        raise UpdateNotTrustedError(
            "The signature of this list is wrong. Somebody changed the list after it was signed."
        ) from None
    return _read(text), key_id


def _read(text: str) -> installed.InstalledCatalogue:
    data: dict[str, Any] = json.loads(text)
    if data.get("format") != installed.FORMAT:
        raise UpdateNeedsNewAppError("This list was made for a newer version of the app.")
    try:
        return installed.read_catalogue(data)
    except (KeyError, ValueError) as error:
        raise UpdateError(f"This version of the app cannot read the list: {error}") from error
