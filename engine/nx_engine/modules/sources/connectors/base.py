"""The one pattern that every connector follows: list, read, watch for changes.

The interface has no call that writes, moves or deletes, on purpose (SRC-7).
``tests/test_read_only.py`` fails when a connector gains a public method that is
not named here.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar, Protocol, runtime_checkable

from nx_engine.modules.sources.problems import Problem


@runtime_checkable
class ReadStream(Protocol):
    """The part of a file object that reading needs. It has no ``write``."""

    def read(self, size: int = -1, /) -> bytes: ...


@dataclass(frozen=True, slots=True)
class SourceItem:
    """One file as its source describes it, before its content is read."""

    id: str
    """The source's own ID when it has one that survives a move, else the path."""
    path: str
    """With ``/`` between the parts, for people to read."""
    size: int | None = None
    version: str | None = None
    """Any text that changes when the content changes. ``None`` forces a read."""
    created_at: datetime | None = None
    modified_at: datetime | None = None
    author: str | None = None
    url: str | None = None
    """Opens the original for a person, if the source offers that."""
    version_label: str | None = None
    """The version as people know it, such as ``3.0`` in SharePoint."""
    problem: Problem | None = None
    """Set when the file must not or cannot be read. It is listed, never opened."""

    @property
    def name(self) -> str:
        return self.path.rpartition("/")[2]


@dataclass(frozen=True, slots=True)
class RemovedItem:
    """A file that the source reports as deleted."""

    id: str


class ItemChangedError(Exception):
    """The file changed while it was read. Fetch it again."""


class ItemProblemError(Exception):
    """This one file cannot be read. The others continue."""

    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.message)
        self.problem = problem


class ConnectionProblemError(Exception):
    """The whole source cannot be used now. Nothing may be treated as deleted."""

    status = 409

    def __init__(self, message: str, next_step: str, *, code: str = "connection") -> None:
        super().__init__(message)
        self.detail = message
        self.next_step = next_step
        self.reason = code
        self.code = f"sources.{code}"


class Scan:
    """The result of ``list_changes``: iterate it once, then read ``marker``.

    ``full`` means that every file was listed, so a known file that is missing
    was deleted. Otherwise only the ``RemovedItem`` entries were deleted.
    """

    def __init__(self, entries: Iterable[SourceItem | RemovedItem], *, full: bool = True) -> None:
        self._entries = entries
        self.full = full
        self.marker: str | None = None
        self.finished = False

    def __iter__(self) -> Iterator[SourceItem | RemovedItem]:
        yield from self._entries
        self.finished = True


@runtime_checkable
class Connector(Protocol):
    """A source of documents that can only be read."""

    kind: ClassVar[str]

    def check(self) -> None:
        """Proves that listing and reading work. Raises ``ConnectionProblemError``."""
        ...

    def list_items(self) -> Iterator[SourceItem]:
        """Every file, one after the other. Reads no content."""
        ...

    def list_changes(self, marker: str | None) -> Scan:
        """What is new since ``marker``, or everything when that is not possible."""
        ...

    def refresh_item(self, item: SourceItem) -> SourceItem | None:
        """The same file as it is now, or ``None`` when it is gone."""
        ...

    def open_item(self, item: SourceItem) -> AbstractContextManager[ReadStream]:
        """The content, for reading only.

        Raises ``ItemProblemError`` when the file cannot be read, and
        ``ItemChangedError``, at the latest on leaving the ``with`` block, when it
        changed in between.
        """
        ...

    def close(self) -> None:
        """Ends the connection of the app. The source stays as it is."""
        ...


#: The public methods a connector may have. See ``tests/test_read_only.py``.
ALLOWED_METHODS = frozenset(
    {"check", "list_items", "list_changes", "refresh_item", "open_item", "close"}
)


def match_key(path: str) -> str:
    """One normal form for comparing paths.

    macOS can store ``é`` as two characters where Windows and Linux use one. Both
    become the same key. Upper and lower case stay different, because they are
    different files on Linux and in object stores.
    """
    return unicodedata.normalize("NFC", path)


def search_key(text: str) -> str:
    """For finding a name without caring about capitals or the form of accents."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFD", text).casefold())
