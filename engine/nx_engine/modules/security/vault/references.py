"""A reference: `vault:<name of the vault>/<path>#<field>`. It is not secret, so the app may store and show it."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from nx_engine.contracts.security import VAULT_REFERENCE, VaultReferenceError

NAME: Final = r"[a-z0-9][a-z0-9-]{0,39}"
_WHOLE: Final = re.compile(
    rf"{re.escape(VAULT_REFERENCE)}(?P<vault>{NAME})/(?P<path>[^#]+)(?:#(?P<field>.+))?", re.DOTALL
)
_LONGEST: Final = 500


@dataclass(frozen=True, slots=True)
class Reference:
    vault: str
    path: str
    field: str | None

    def __str__(self) -> str:
        return f"{VAULT_REFERENCE}{self.vault}/{self.path}" + (
            f"#{self.field}" if self.field else ""
        )


def is_reference(text: str) -> bool:
    return text.lstrip().startswith(VAULT_REFERENCE)


def read_reference(text: str) -> Reference:
    found = _WHOLE.fullmatch(text.strip())
    if found is None or len(text) > _LONGEST:
        raise VaultReferenceError("This is not a complete reference to a secret in a vault.")
    path, field = clean_path(found["path"]), found["field"]
    if field is not None and not field.isprintable():
        raise VaultReferenceError("The name of the field has a character that is not allowed.")
    return Reference(found["vault"], path, field)


def clean_path(path: str) -> str:
    """Refuse a path that could lead out of the part of the vault that the app may use."""
    if not path.isprintable() or path != path.strip() or "\\" in path or "%" in path:
        raise VaultReferenceError("The path has a character that is not allowed.")
    if any(part in {"", ".", ".."} for part in path.split("/")):
        raise VaultReferenceError(
            "The path cannot begin or end with “/”, and cannot have “//”, “.” or “..” in it."
        )
    return path
