"""Stores for developers and automatic checks, on a machine without a desktop.

`MemoryStore` forgets everything when the process ends. `ReadableFileStore` keeps it in a
file that everybody can read, so that `nx dev` finds its workspace again. `select.py` offers
them only in a source checkout, so a release build cannot be told to use them.
"""

from __future__ import annotations

import json
from pathlib import Path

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


class ReadableFileStore:
    name = "Test store (a readable file, for developers only)"
    max_length: int | None = None

    def __init__(self, file: Path) -> None:
        self._file = file

    def status(self) -> SecretStoreStatus:
        return SecretStoreStatus(state=SecretStoreState.READY, name=self.name)

    def read(self, key: str) -> str | None:
        return self._items().get(key)

    def write(self, key: str, value: str) -> None:
        self._save({**self._items(), key: value})

    def remove(self, key: str) -> None:
        self._save({name: value for name, value in self._items().items() if name != key})

    def unlock(self) -> None:
        pass

    def _items(self) -> dict[str, str]:
        try:
            items: dict[str, str] = json.loads(self._file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        return items

    def _save(self, items: dict[str, str]) -> None:
        self._file.parent.mkdir(parents=True, exist_ok=True)
        self._file.write_text(json.dumps(items, indent=2), encoding="utf-8")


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
