"""Who may still hear about a project.

In the desktop app there is no list of people: whoever makes the rule types the address. On the team server the
person comes from the login service, and the app asks before each message whether they are still in the project.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from nx_engine.contracts.security import Identity, Right
from nx_engine.core import host, registry
from nx_engine.core.errors import NotAvailableError


@dataclass(frozen=True, slots=True, kw_only=True)
class Person:
    id: str
    name: str
    email: str | None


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
    """Asks `security`. dev200 has these four calls on the list (#20)."""

    @property
    def has_list(self) -> bool:
        try:
            return host.current().is_server
        except NotAvailableError:
            return False

    def in_project(self, project_id: str | None) -> Sequence[Person]:
        ask = self._call("people")
        return [_person(one) for one in ask(Right.LOOK, project_id)] if ask else []

    def find(self, person_id: str) -> Person | None:
        ask = self._call("person")
        found = ask(person_id) if ask else None
        return _person(found) if found else None

    def may_look(self, person_id: str, project_id: str | None) -> bool:
        # Nobody can say it: then nothing goes out. A message to somebody who has left would be worse.
        ask = self._call("person_can")
        return bool(ask and ask(person_id, Right.LOOK, project_id))

    def server_address(self) -> str | None:
        ask = self._call("server_address")
        return ask() if ask else None

    def _call(self, name: str) -> Any:
        found = getattr(registry.get(Identity), name, None)
        return found if callable(found) else None  # The service has a part called `people` already.


def _person(one: Any) -> Person:
    return Person(id=one.id, name=one.name, email=one.email)
