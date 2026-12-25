"""Who may still hear about a project.

In the desktop app there is no list of people: whoever makes the rule types the address. On the team server the
person comes from the login service, and the app asks before each message whether they are still in the project.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from nx_engine.contracts.security import Identity, Person, Right
from nx_engine.core import host, registry
from nx_engine.core.errors import NotAvailableError


class People(Protocol):
    @property
    def has_list(self) -> bool:
        """On the team server. Then a rule for email needs a person from the list."""
        ...

    def in_project(self, project_id: str | None) -> Sequence[Person]:
        """Everybody who may look at the project now. None stands for all projects."""
        ...

    def find(self, person_id: str) -> Person | None:
        """None when they are gone."""
        ...

    def may_look(self, person_id: str, project_id: str | None) -> bool: ...

    def server_address(self) -> str | None:
        """What people type to get to the team server. None in the desktop app."""
        ...


class LoginPeople:
    """Asks `security`, which knows the login service."""

    @property
    def has_list(self) -> bool:
        try:
            return host.current().is_server
        except NotAvailableError:
            return False

    def in_project(self, project_id: str | None) -> Sequence[Person]:
        return registry.get(Identity).people_with(Right.LOOK, project_id)

    def find(self, person_id: str) -> Person | None:
        return registry.get(Identity).person(person_id)

    def may_look(self, person_id: str, project_id: str | None) -> bool:
        return registry.get(Identity).person_can(person_id, Right.LOOK, project_id)

    def server_address(self) -> str | None:
        return registry.get(Identity).server_address()
