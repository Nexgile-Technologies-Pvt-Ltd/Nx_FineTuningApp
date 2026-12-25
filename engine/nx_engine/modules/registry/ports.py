"""What the ``registry`` module needs from the rest of the app.

The service takes these in its constructor, so that a test can put in a stand-in and the
start of the app puts in the real parts.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from typing import Any, BinaryIO, Protocol, cast

from sqlalchemy.orm import Session

from nx_engine.contracts.projects import Projects, ProjectsError
from nx_engine.contracts.security import Actor, ActorKind, Identity, Right
from nx_engine.contracts.security import Person as KnownPerson
from nx_engine.core.artifacts import FileState, FileUse
from nx_engine.core.errors import NotAvailableError

type OpenSession = Callable[[], AbstractContextManager[Session]]
"""``core.db.session`` to change something, or ``core.db.read_session`` to look at it. A
session inside another one joins it, so both are saved together or not at all."""

type Publish = Callable[[str, Mapping[str, object]], None]
"""``core.events.publish(topic, data)``."""

type Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True, kw_only=True)
class Person:
    """Somebody who has a role in a project of the team server."""

    actor: Actor
    mail: str | None
    may_approve: bool
    is_shared: bool = False
    """An admin marked the account as used by several people."""


class People:
    """Who is there in a project now. In the desktop app nobody is."""

    def __init__(self, identity: Identity) -> None:
        self._identity = identity

    def of(self, project_id: str) -> Sequence[Person]:
        approvers = {it.id for it in self._identity.people_with(Right.APPROVE, project_id)}
        everybody = self._identity.people_with(Right.LOOK, project_id)
        return tuple(_person(it, may_approve=it.id in approvers) for it in everybody)

    def find(self, person_id: str, project_id: str) -> Person | None:
        """None as well for somebody who left, or has no role in this project any more."""
        found = self._identity.person(person_id)
        if found is None or not self._identity.person_can(person_id, Right.LOOK, project_id):
            return None
        return _person(
            found, may_approve=self._identity.person_can(person_id, Right.APPROVE, project_id)
        )


def _person(found: KnownPerson, *, may_approve: bool) -> Person:
    return Person(
        actor=Actor(kind=ActorKind.USER, name=found.name, id=found.id),
        mail=found.email,
        may_approve=may_approve,
        is_shared=found.is_shared,
    )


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


EVIDENCE_PACK = "registry.evidence_pack"
CHART = "registry.chart"
"""How the file store names the objects of the registry that keep a file of their own."""


class FileStore(Protocol):
    """The part of ``core.artifacts`` that the registry uses. The module itself fits.

    On a team server each project has files of its own (NFR-4), so every call says the project.
    Without one, a file is for everybody."""

    def exists(self, digest: str, *, project_id: str | None = None) -> bool:
        """A quick look. It does not read the content."""
        ...

    def check(self, digest: str, *, project_id: str | None = None) -> FileState:
        """Reads the whole file and compares its digest."""
        ...

    def open(self, digest: str, *, project_id: str | None = None) -> BinaryIO: ...

    def put(
        self,
        stream: BinaryIO,
        kind: str,
        *,
        size: int | None = None,
        project_id: str | None = None,
    ) -> str:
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
        project_id: str | None = None,
    ) -> None:
        """Keeps a file for as long as this object needs it."""
        ...

    def release(self, object_type: str, object_id: str) -> None:
        """This object does not need its files any more."""
        ...

    def users(self, digest: str, *, project_id: str | None = None) -> Sequence[FileUse]:
        """Every object that needs a file."""
        ...

    def delete(self, digest: str, *, project_id: str | None = None) -> None:
        """Removes a file at once. Refused while an object needs it."""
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


def practice_projects(projects: Projects) -> Callable[[str], bool]:
    """Is it the project of the guide for new users? Everything in there is made up. Asks for each
    project once."""

    @cache
    def is_practice(project_id: str) -> bool:
        try:
            return projects.get(project_id).is_sample
        except (ProjectsError, NotAvailableError):
            return False

    return is_practice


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
