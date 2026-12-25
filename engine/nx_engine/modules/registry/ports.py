"""What the ``registry`` module needs from the rest of the app.

The service takes these in its constructor, so that a test can put in a stand-in and the
start of the app puts in the real parts.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any, BinaryIO, Protocol, cast

from sqlalchemy.orm import Session

from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.registry import GateRequest
from nx_engine.contracts.security import Actor
from nx_engine.core.artifacts import FileState
from nx_engine.core.errors import NotAvailableError

type OpenSession = Callable[[], AbstractContextManager[Session]]
"""``core.db.session`` to change something, or ``core.db.read_session`` to look at it. A
session inside another one joins it, so both are saved together or not at all."""

type Publish = Callable[[str, Mapping[str, object]], None]
"""``core.events.publish(topic, data)``."""

type Clock = Callable[[], datetime]

type DeciderRule = Callable[[GateRequest, Actor, Actor], str | None]
"""Gets the request, who asked and who wants to decide. Says why this person may not decide,
or None. The second approver of R2 (#163) comes in here."""


def anyone_may_decide(request: GateRequest, asked_by: Actor, decides: Actor) -> str | None:
    """R1 has one person, who asks and decides. Each decision says so."""
    return None


_MAX_IN_LOG = 300


def one_line(text: str) -> str:
    """The activity log takes one short line. The whole text stays in the table."""
    line = " ".join(text.split())
    return line if len(line) <= _MAX_IN_LOG else line[: _MAX_IN_LOG - 1] + "…"


def is_plain_path(name: str) -> bool:
    """A name, or a path below a folder, that every system allows. Never a way out of it."""
    return (
        0 < len(name) <= 255
        and not any(c in name for c in '\\:*?"<>|')
        and all(c.isprintable() for c in name)
        and all(part.strip(" .") for part in name.split("/"))
    )


class FileStore(Protocol):
    """The part of ``core.artifacts`` that the registry uses. The module itself fits."""

    def exists(self, digest: str) -> bool:
        """A quick look. It does not read the content."""
        ...

    def check(self, digest: str) -> FileState:
        """Reads the whole file and compares its digest."""
        ...

    def open(self, digest: str) -> BinaryIO: ...

    def put(self, stream: BinaryIO, kind: str, *, size: int | None = None) -> str:
        """Stores a file and returns its digest."""
        ...

    def use(
        self,
        digest: str,
        object_type: str,
        object_id: str,
        *,
        label: str,
        file_name: str | None = None,
    ) -> None:
        """Keeps a file for as long as this object needs it."""
        ...

    def release(self, object_type: str, object_id: str) -> None:
        """This object does not need its files any more."""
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


def line_names(projects: Projects) -> Callable[[str], str]:
    """Asks for each name once. A line that is gone keeps its versions, shown by its ID."""
    known: dict[str, str] = {}

    def name_of(line_id: str) -> str:
        if line_id not in known:
            try:
                known[line_id] = projects.get_line(line_id).name
            except (ProjectsError, NotAvailableError):
                known[line_id] = line_id
        return known[line_id]

    return name_of


class TestSetFiles(Protocol):
    """What an export needs from ``evaluation`` beside its contract. Asked for on #16."""

    def export_test_set(self, test_set_id: str, version: int | None = None) -> Iterator[str]:
        """JSON lines: a head with the version, then every case that may be shown."""
        ...

    def open_blind(self, test_set_id: str, version: int, *, reason: str) -> object:
        """Shows the blind cases of a version. This cannot be taken back."""
        ...
