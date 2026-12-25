"""Keeps the text of blind cases unreadable in the database file.

This stops a look by accident: in a database browser, a backup or a copy of the
workspace. It cannot stop a determined owner of the computer, because the same
person also holds the key. docs/decisions/E16.1.md says so, and the screen too.
"""

from __future__ import annotations

import hmac
import os
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_VERSION = b"\x01"
_NONCE = 12


class SealBrokenError(Exception):
    code = "evaluation.blind_text_unreadable"
    next_step = "Restore the workspace from a backup, together with its keys."

    def __init__(self) -> None:
        self.detail = "The hidden text of a blind case could not be read with this workspace's key."
        super().__init__(self.detail)


class Sealer(Protocol):
    def seal(self, text: str, *, about: str) -> bytes: ...

    def open(self, sealed: bytes, *, about: str) -> str: ...

    def fingerprint(self, text: str) -> str: ...


class AesSealer:
    """AES-256-GCM. `about` is the case ID, so that two sealed texts cannot be swapped."""

    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("The key needs 32 bytes.")
        self._cipher = AESGCM(key)
        self._fingerprint_key = hmac.digest(key, b"nx.evaluation.fingerprint", "sha256")

    @staticmethod
    def new_key() -> bytes:
        return AESGCM.generate_key(bit_length=256)

    def seal(self, text: str, *, about: str) -> bytes:
        nonce = os.urandom(_NONCE)
        body = self._cipher.encrypt(nonce, text.encode("utf-8"), about.encode("utf-8"))
        return _VERSION + nonce + body

    def fingerprint(self, text: str) -> str:
        """Tells whether two texts are the same, without a guess being testable by others."""
        return hmac.new(self._fingerprint_key, text.encode("utf-8"), "sha256").hexdigest()

    def open(self, sealed: bytes, *, about: str) -> str:
        if sealed[:1] != _VERSION:
            raise SealBrokenError
        nonce, body = sealed[1 : 1 + _NONCE], sealed[1 + _NONCE :]
        try:
            return self._cipher.decrypt(nonce, body, about.encode("utf-8")).decode("utf-8")
        except InvalidTag:
            raise SealBrokenError from None
