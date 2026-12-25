"""Small values that the module keeps between two starts, as JSON by name."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Protocol

from sqlalchemy.orm import Session

from nx_engine.core.types import utc_now
from nx_engine.modules.compute.models import SettingRow

type Sessions = Callable[[], AbstractContextManager[Session]]


class Settings(Protocol):
    def get(self, name: str) -> str | None: ...

    def put(self, name: str, value: str | None) -> None:
        """None removes it."""
        ...


class MemorySettings:
    """Forgets everything when the engine stops. For tests."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def put(self, name: str, value: str | None) -> None:
        if value is None:
            self.values.pop(name, None)
        else:
            self.values[name] = value


class SavedSettings:
    """Keeps the values in the workspace."""

    def __init__(self, session: Sessions, read_session: Sessions) -> None:
        self._session = session
        self._read_session = read_session

    def get(self, name: str) -> str | None:
        with self._read_session() as session:
            row = session.get(SettingRow, name)
        return row.value if row else None

    def put(self, name: str, value: str | None) -> None:
        with self._session() as session:
            row = session.get(SettingRow, name)
            if value is None:
                if row:
                    session.delete(row)
            elif row:
                row.value, row.changed_at = value, utc_now()
            else:
                session.add(SettingRow(name=name, value=value, changed_at=utc_now()))
