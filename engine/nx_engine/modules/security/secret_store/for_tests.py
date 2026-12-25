"""A store for automatic checks on a machine without a desktop.

It forgets everything when the process ends. `select.py` offers it only in a source
checkout, so a release build cannot be told to use it.
"""

from __future__ import annotations

from nx_engine.contracts.security import (
    SecretStoreLockedError,
    SecretStoreState,
    SecretStoreStatus,
    SecretStoreUnavailableError,
)
from nx_engine.modules.security.secret_store.service import ListedSecret


class MemoryStore:
    name = "Test store (saves nothing)"

    def __init__(self, *, max_length: int | None = None) -> None:
        self.max_length = max_length
        self.state = SecretStoreState.READY
        self.items: dict[str, str] = {}

    def status(self) -> SecretStoreStatus:
        return SecretStoreStatus(state=self.state, name=self.name)

    def read(self, key: str) -> str | None:
        self._require_ready()
        return self.items.get(key)

    def write(self, key: str, value: str) -> None:
        self._require_ready()
        if self.max_length is not None and len(value) > self.max_length:
            raise SecretStoreUnavailableError("The value does not fit in one item.")
        self.items[key] = value

    def remove(self, key: str) -> None:
        self._require_ready()
        self.items.pop(key, None)

    def unlock(self) -> None:
        if self.state is SecretStoreState.LOCKED:
            self.state = SecretStoreState.READY

    def _require_ready(self) -> None:
        if self.state is SecretStoreState.LOCKED:
            raise SecretStoreLockedError(f"{self.name} is locked.")
        if self.state is SecretStoreState.UNAVAILABLE:
            raise SecretStoreUnavailableError("This computer has no secret store.")


class MemoryList:
    """Stands in for the list in the workspace database."""

    def __init__(self) -> None:
        self.rows: dict[str, ListedSecret] = {}

    def all(self) -> list[ListedSecret]:
        return list(self.rows.values())

    def find(self, name: str) -> ListedSecret | None:
        return self.rows.get(name)

    def save(self, secret: ListedSecret) -> None:
        self.rows[secret.name] = secret

    def remove(self, name: str) -> None:
        self.rows.pop(name, None)
