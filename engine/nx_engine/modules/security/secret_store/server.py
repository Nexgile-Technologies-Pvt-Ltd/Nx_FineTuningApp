"""The secret store of a team server. A pod has no keyring, so the values lie in the database, each one
encrypted with a key that the database does not have (`encryption/server_key.py`)."""

from __future__ import annotations

import os
from typing import Final

import sqlalchemy as sa
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from nx_engine.contracts.security import (
    SecretStoreState,
    SecretStoreStatus,
    SecretStoreUnavailableError,
)
from nx_engine.modules.security.encryption.held import HeldKey
from nx_engine.modules.security.encryption.server_key import MAKE_ONE, NAME
from nx_engine.modules.security.models import ServerSecretRow, Sessions

_NONCE: Final = 12


class ServerStore:
    name = "The encrypted store of this server"
    max_length: int | None = None

    def __init__(self, sessions: Sessions, held: HeldKey) -> None:
        self._sessions = sessions
        self._held = held

    def _box(self) -> AESGCM:
        """Raises ServerKeyLockedError while the customer does not let the app use the key."""
        return AESGCM(self._held.get().derive("secrets"))

    def status(self) -> SecretStoreStatus:
        if problem := self._held.problem:
            return SecretStoreStatus(
                state=SecretStoreState.LOCKED, name=self.name, reason=problem.detail,
                next_step=problem.next_step,
            )  # fmt: skip
        return SecretStoreStatus(state=SecretStoreState.READY, name=self.name)

    def read(self, key: str) -> str | None:
        with self._sessions.read_session() as session:
            row = session.get(ServerSecretRow, key)
            box = row.box if row else None
        if box is None:
            return None
        try:
            # The name belongs to the value, so nobody can put one secret in the place of another.
            return self._box().decrypt(box[:_NONCE], box[_NONCE:], key.encode()).decode()
        except InvalidTag:
            raise SecretStoreUnavailableError(
                "This value was changed outside the app, or belongs to another server."
            ) from None

    def write(self, key: str, value: str) -> None:
        nonce = os.urandom(_NONCE)
        box = nonce + self._box().encrypt(nonce, value.encode(), key.encode())
        with self._sessions.session() as session:
            session.merge(ServerSecretRow(key=key, box=box))

    def remove(self, key: str) -> None:
        with self._sessions.session() as session:
            session.execute(sa.delete(ServerSecretRow).where(ServerSecretRow.key == key))

    def unlock(self) -> None:
        """Only the key service of the customer can open it."""
        self._held.get()


class NoServerStore:
    """For a server whose admin gave it no key."""

    name = "No secret store"
    max_length: int | None = None
    _reason: Final = f"This server has no key for its secrets: the file `{NAME}` is missing."
    _next_step: Final = (
        f"Make a key with `{MAKE_ONE}`, add it as `{NAME}` to the secret of this server, and start the "
        "server again."
    )

    def status(self) -> SecretStoreStatus:
        return SecretStoreStatus(
            state=SecretStoreState.UNAVAILABLE,
            name=self.name,
            reason=self._reason,
            next_step=self._next_step,
        )

    def _refuse(self) -> SecretStoreUnavailableError:
        return SecretStoreUnavailableError(self._reason, next_step=self._next_step)

    def read(self, key: str) -> str | None:
        raise self._refuse()

    def write(self, key: str, value: str) -> None:
        raise self._refuse()

    def remove(self, key: str) -> None:
        raise self._refuse()

    def unlock(self) -> None:
        raise self._refuse()
