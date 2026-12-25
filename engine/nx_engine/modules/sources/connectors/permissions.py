"""Who may see a file, as its source says it (SRC-6).

A connector that can say this follows ``TellsPermissions`` too. The answer is one or more gates,
and a person has to pass every one of them. SharePoint and Google Drive have one gate. A page in
Confluence has one for its space, and one for each restriction on it or on a page above it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from nx_engine.contracts.sources import GranteeKind, GrantOrigin
from nx_engine.modules.sources.problems import Problem


@dataclass(frozen=True, slots=True)
class Who:
    """A person or a group at the source, or everybody."""

    kind: GranteeKind
    key: str
    """Their ID at the source."""
    name: str
    mail: str | None = None
    login_id: str | None = None
    """Their ID at the login service of the company, when the source works with the same one."""
    is_gone: bool = False
    """The source still names them, and says that the account or the group was deleted."""


ANYONE = Who(GranteeKind.ANYONE, "*", "Everybody, also without signing in")
COMPANY = Who(GranteeKind.COMPANY, "company", "Everybody in the company")


@dataclass(frozen=True, slots=True)
class Granted:
    who: Who
    origin: GrantOrigin
    through: str = ""
    """The name of the folder, the site or the page where this was set."""


type Gate = tuple[Granted, ...]
"""Everybody named here passes. An empty one lets nobody through."""


@dataclass(frozen=True, slots=True)
class Permissions:
    gates: tuple[Gate, ...] = ()
    problem: Problem | None = None
    """Why the source did not say it. Then there are no gates."""


@dataclass(frozen=True, slots=True)
class Known:
    """What else the source knows about a person or a group."""

    is_gone: bool = False
    members: tuple[Who, ...] | None = None
    """For a group: everybody in it, also through another group. ``None`` when the source does
    not say."""


@runtime_checkable
class TellsPermissions(Protocol):
    """A connector that knows who may see each file. It reads no content for that."""

    def list_permissions(self, wanted: Mapping[str, str]) -> Iterator[tuple[str, Permissions]]:
        """For these files, given as ID and path. A file that is not in the answer was not
        found, and says nothing about its permissions."""
        ...

    def look_up(self, people: Sequence[Who]) -> Iterator[tuple[Who, Known]]:
        """What the source says about these people and groups. Those that it says nothing about
        are not in the answer."""
        ...


#: The public methods that such a connector has besides the usual ones.
ALLOWED_FOR_PERMISSIONS = frozenset({"list_permissions", "look_up"})
