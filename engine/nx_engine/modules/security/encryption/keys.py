"""The key of a workspace, and the recovery key that opens it when the secret store is lost.

One random key for each workspace. The database and the files get keys of their own, made
from it, so that one never helps against the other.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
from dataclasses import dataclass
from typing import Any, Final, Literal, Self, final

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from nx_engine.contracts.security import Secret, WrongRecoveryKeyError

ID_BYTES: Final = 16
_KEY_BYTES: Final = 32
_RECOVERY_BYTES: Final = 20
"""160 random bits. Nobody can guess them, so no slow password function is needed."""

_LETTERS: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
"""Without I, L, O and U, because people mix them up with 1, 1, 0 and V."""
_MISREAD: Final = str.maketrans({"I": "1", "L": "1", "O": "0"})
_GROUP: Final = 4
_CHECK_LETTERS: Final = 4


@final
class WorkspaceKey:
    """Never shows itself. `id` is not secret: it only says which key a workspace needs."""

    __slots__ = ("_key", "id")

    def __init__(self, key_id: bytes, key: bytes) -> None:
        if len(key_id) != ID_BYTES or len(key) != _KEY_BYTES:
            raise ValueError("the key of a workspace has a fixed length")
        self.id = key_id
        self._key = key

    @classmethod
    def new(cls) -> Self:
        return cls(os.urandom(ID_BYTES), os.urandom(_KEY_BYTES))

    def derive(self, use: Literal["database", "files", "secrets"]) -> bytes:
        return _derive(self._key, salt=self.id, info=f"nx workspace 1 {use}")

    def to_text(self) -> str:
        """For the secret store only."""
        return base64.b64encode(self.id + self._key).decode()

    @classmethod
    def from_text(cls, text: str) -> Self | None:
        try:
            data = base64.b64decode(text, validate=True)
            return cls(data[:ID_BYTES], data[ID_BYTES:])
        except (binascii.Error, ValueError):
            return None

    def __repr__(self) -> str:
        return f"WorkspaceKey({self.id.hex()})"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, WorkspaceKey) and (other.id, other._key) == (self.id, self._key)

    def __hash__(self) -> int:
        return hash(self.id)

    def __reduce__(self) -> tuple[object, ...]:
        raise TypeError("A key cannot be saved or sent to another process.")


# --- The recovery key --------------------------------------------------------------------------------


def new_recovery_key() -> Secret:
    """Nine groups of four letters, the last one for finding typing mistakes."""
    return Secret(_write(os.urandom(_RECOVERY_BYTES)))


def last_group(recovery_key: Secret) -> str:
    return recovery_key.reveal().rpartition("-")[2]


def tidy(text: str) -> str:
    """As the user meant it: any case, any spaces and dashes, and O for 0."""
    return re.sub(r"[\W_]+", "", text).upper().translate(_MISREAD)


def _write(data: bytes) -> str:
    number, letters = int.from_bytes(data), []
    for _ in range(len(data) * 8 // 5):
        number, place = divmod(number, 32)
        letters.append(_LETTERS[place])
    text = "".join(reversed(letters)) + _check_letters(data)
    return "-".join(text[at : at + _GROUP] for at in range(0, len(text), _GROUP))


def _read(text: str) -> bytes:
    letters = tidy(text)
    wanted = _RECOVERY_BYTES * 8 // 5 + _CHECK_LETTERS
    if len(letters) != wanted:
        raise WrongRecoveryKeyError(
            f"The recovery key has {wanted} letters and numbers. You entered {len(letters)}."
        )
    if set(letters) - set(_LETTERS):
        raise WrongRecoveryKeyError("A recovery key has no letter U and no special letters.")
    number = 0
    for letter in letters[:-_CHECK_LETTERS]:
        number = number * 32 + _LETTERS.index(letter)
    data = number.to_bytes(_RECOVERY_BYTES)
    if _check_letters(data) != letters[-_CHECK_LETTERS:]:
        raise WrongRecoveryKeyError("There is a typing mistake in the recovery key.")
    return data


def _check_letters(data: bytes) -> str:
    number = int.from_bytes(hashlib.sha256(b"nx recovery key 1" + data).digest()[:4])
    return "".join(_LETTERS[(number >> (5 * place)) % 32] for place in range(_CHECK_LETTERS))


@dataclass(frozen=True, slots=True)
class LockedKey:
    """The key of the workspace, readable only with the recovery key. Safe to write down."""

    key_id: bytes
    salt: bytes
    box: bytes

    @classmethod
    def lock(cls, key: WorkspaceKey, recovery_key: Secret) -> Self:
        salt = os.urandom(32)
        box = _box(recovery_key, salt).encrypt(bytes(12), key.to_text().encode(), key.id)
        return cls(key.id, salt, box)

    def unlock(self, recovery_key: str) -> WorkspaceKey:
        try:
            text = _box(Secret(recovery_key), self.salt).decrypt(bytes(12), self.box, self.key_id)
        except InvalidTag:
            raise WrongRecoveryKeyError(
                "This recovery key belongs to another workspace, or a newer one replaced it."
            ) from None
        key = WorkspaceKey.from_text(text.decode())
        if key is None or key.id != self.key_id:
            raise WrongRecoveryKeyError("This recovery key belongs to another workspace.")
        return key

    def to_json(self) -> dict[str, str]:
        return {"key_id": self.key_id.hex(), "salt": self.salt.hex(), "box": self.box.hex()}

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Self:
        return cls(*(bytes.fromhex(data[name]) for name in ("key_id", "salt", "box")))


def _box(recovery_key: Secret, salt: bytes) -> AESGCM:
    # A new salt gives a new key each time, so the fixed nonce is never used twice with one key.
    return AESGCM(_derive(_read(recovery_key.reveal()), salt=salt, info="nx recovery key 1"))


def for_project(key: bytes, project_id: str) -> bytes:
    """Another key for the files of each project. Nobody gets from one to the other."""
    return _derive(key, salt=b"", info=f"nx project 1 {project_id}")


def _derive(key: bytes, *, salt: bytes, info: str) -> bytes:
    return HKDF(algorithm=SHA256(), length=32, salt=salt, info=info.encode()).derive(key)
