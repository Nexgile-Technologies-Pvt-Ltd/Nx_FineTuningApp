"""Small values that the module keeps between two starts, as JSON by name."""

from __future__ import annotations

from typing import Protocol


class Settings(Protocol):
    def get(self, name: str) -> str | None: ...

    def put(self, name: str, value: str | None) -> None:
        """None removes it."""
        ...


class MemorySettings:
    """Forgets everything when the engine stops. For tests, and until a workspace is open."""

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> str | None:
        return self.values.get(name)

    def put(self, name: str, value: str | None) -> None:
        if value is None:
            self.values.pop(name, None)
        else:
            self.values[name] = value
