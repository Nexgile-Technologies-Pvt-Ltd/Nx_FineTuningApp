"""A job of the team server works in the name of whoever started it, and reaches one project.

The core keeps a text with each job (`read`) and runs each step of the job inside `act_as`. The text
has the person and their roles at that moment, so a role that is taken away later does not end a job
that already runs.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Final

from nx_engine.contracts.security import THE_APP, Actor, ActorKind, Right
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.rights import EVERYWHERE, Reach
from nx_engine.modules.security.identity.roles import (
    EVERY_PROJECT,
    AnyRole,
    CustomRole,
    Grant,
    Role,
)

_APP: Final = who.Caller(
    actor=THE_APP,
    session_id=None,
    grants=tuple(Grant(role, EVERY_PROJECT) for role in Role),
    ends_at=None,
    reach=EVERYWHERE,
)


def read() -> str | None:
    """Who starts a job now. None is the app itself."""
    caller, actor = who.caller(), who.current()
    if caller is None:
        return None
    return json.dumps(
        {
            "kind": actor.kind,
            "name": actor.name,
            "id": actor.id,
            "roles": [[_said(it.role), it.project_id] for it in caller.grants],
            "emergency": caller.emergency,
            "projects": None if caller.reach.everywhere else sorted(caller.reach.projects),
        }
    )


@contextmanager
def act_as(text: str | None, project_id: str | None = None) -> Iterator[None]:
    """A job with a project reaches this project and no other. One without a project reaches what
    whoever started it could reach."""
    caller = _APP if text is None else _caller(json.loads(text))
    with (
        who.acting(caller),
        who.reaching(Reach(frozenset({project_id})) if project_id else caller.reach),
    ):
        yield


def _said(role: AnyRole) -> str | dict[str, Any]:
    if isinstance(role, Role):
        return role.value
    return {"id": role.id, "title": role.title, "rights": sorted(role.rights)}


def _role(said: str | dict[str, Any]) -> AnyRole:
    if isinstance(said, str):
        return Role(said)
    return CustomRole(said["id"], said["title"], frozenset(map(Right, said["rights"])))


def _caller(said: dict[str, Any]) -> who.Caller:
    return who.Caller(
        actor=Actor(kind=ActorKind(said["kind"]), name=said["name"], id=said["id"]),
        session_id=None,
        grants=tuple(Grant(_role(role), project) for role, project in said["roles"]),
        ends_at=None,
        emergency=said.get("emergency"),
        reach=EVERYWHERE if said["projects"] is None else Reach(frozenset(said["projects"])),
    )
