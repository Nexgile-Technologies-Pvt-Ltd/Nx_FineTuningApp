"""What the ``registry`` module needs from the rest of the app.

The service takes these in its constructor, so that a test can put in a stand-in and the
start of the app puts in the real parts.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from datetime import datetime
from enum import StrEnum
from typing import Any, BinaryIO, Protocol, cast

from sqlalchemy.orm import Session

type OpenSession = Callable[[], AbstractContextManager[Session]]
"""``core.db.session`` to change something, or ``core.db.read_session`` to look at it.
Never open one inside another: SQLite has one writer at a time."""

type Publish = Callable[[str, Mapping[str, object]], None]
"""``core.events.publish(topic, data)``."""

type Clock = Callable[[], datetime]


class FileState(StrEnum):
    OK = "ok"
    MISSING = "missing"
    CHANGED = "changed"


class FileStore(Protocol):
    """The part of ``core.artifacts`` that the registry uses."""

    def exists(self, digest: str) -> bool:
        """A quick look. It does not read the content."""
        ...

    def check(self, digest: str) -> FileState:
        """Reads the whole file and compares its digest."""
        ...

    def open(self, digest: str) -> BinaryIO: ...

    def put(self, stream: BinaryIO, kind: str) -> str:
        """Stores a file and returns its digest."""
        ...


class _Later:
    def __init__(self, find: Callable[[], object]) -> None:
        self._find = find

    def __getattr__(self, name: str) -> Any:
        return getattr(self._find(), name)


def later[C](find: Callable[[], C]) -> C:
    """Looks another module up at each call. Modules that need each other can then start in
    any order, and a module that is missing gives its error only when it is needed."""
    return cast(C, _Later(find))
