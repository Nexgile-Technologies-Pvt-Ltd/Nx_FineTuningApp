"""Who is acting now. Each request and each job of the team server has its own answer."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime

from nx_engine.contracts.security import (
    LOCAL_USER,
    THE_APP,
    Actor,
    Details,
    Right,
    SecurityError,
)
from nx_engine.core import host
from nx_engine.core.errors import NotAvailableError
from nx_engine.modules.security.audit.service import EMERGENCY
from nx_engine.modules.security.identity.rights import (
    EVERYWHERE,
    NOWHERE,
    RIGHTS_OF,
    Reach,
    reach_of,
    rights_of,
)
from nx_engine.modules.security.identity.roles import EVERY_PROJECT, AnyRole, Grant, Role


@dataclass(frozen=True, slots=True, kw_only=True)
class Caller:
    """Somebody with an open session or with the code for the first setup, or a login service."""

    actor: Actor
    session_id: str | None
    """None during the first setup, for a login service and for a program."""
    grants: Sequence[Grant]
    ends_at: datetime | None
    reach: Reach = NOWHERE
    """The projects in which they have the right that this request needs."""
    provider_id: str | None = None
    """Set for a login service that sends its people and groups. It may do nothing else."""
    service_key: str | None = None
    """The ID of the key with which a program comes in (`service_accounts.py`)."""
    emergency: str | None = None
    """The ID of this use of emergency access. The log marks everything with it (ADM-11)."""


class SignInNeededError(SecurityError):
    code = "security.no_sign_in_here"
    status = 409
    title = "Nobody signs in here"
    next_step = "This works on a team server where people sign in."


class NotInEmergencyError(SecurityError):
    code = "security.emergency_not_allowed"
    next_step = "End the emergency access first, or ask an admin of this server."


_caller: ContextVar[Caller | None] = ContextVar("security_caller", default=None)
_named: ContextVar[Actor | None] = ContextVar("security_named", default=None)
"""A program that calls with a key of its own (`acting_as`)."""


def on_server() -> bool:
    """Whether this engine is the team server. dev209 adds `--mode server` with #29."""
    try:
        return getattr(host.current(), "mode", "desktop") == "server"
    except NotAvailableError:  # no engine is running, as in a tool on the command line
        return False


def caller() -> Caller | None:
    return _caller.get()


@contextmanager
def acting(caller: Caller | None) -> Iterator[None]:
    """Everything inside happens in the name of this person."""
    token, name = _caller.set(caller), _named.set(None)
    try:
        yield
    finally:
        _named.reset(name)
        _caller.reset(token)


@contextmanager
def acting_as(actor: Actor) -> Iterator[None]:
    """The log names this actor. What they may do stays the same."""
    token = _named.set(actor)
    try:
        yield
    finally:
        _named.reset(token)


def mark() -> Details:
    """What the activity log adds to each entry."""
    found = _caller.get()
    return {EMERGENCY: found.emergency} if found and found.emergency else {}


def not_in_an_emergency() -> None:
    """For what watches over emergency access, and for who may approve. Nobody can use the emergency
    to switch this off."""
    found = _caller.get()
    if found and found.emergency:
        raise NotInEmergencyError("Nobody can change this during emergency access.")


def lets_approve(role: AnyRole) -> bool:
    """Whether this role has a right that only an Approver has."""
    others = (rights for it, rights in RIGHTS_OF.items() if it is not Role.APPROVER)
    return bool(rights_of(role) & RIGHTS_OF[Role.APPROVER].difference(*others))


def reach() -> Reach:
    """The projects whose data this request may touch. What the app does by itself, and the
    user of the desktop app, reach everything."""
    found = _caller.get()
    return EVERYWHERE if found is None else found.reach


@contextmanager
def reaching(wanted: Reach) -> Iterator[None]:
    """The same person acts, in other projects."""
    found, name = _caller.get(), _named.get()
    with (
        acting(replace(found, reach=wanted) if found else None),
        acting_as(name) if name else nullcontext(),
    ):
        yield


def rights() -> tuple[list[Right], dict[str, list[Right]]]:
    """The rights for every project, and those in each project."""
    found = _caller.get()
    if found is None:
        return list(Right), {}
    reaches = {right: reach_of(found.grants, right) for right in Right}
    projects = sorted({it.project_id for it in found.grants} - {EVERY_PROJECT})
    return (
        [right for right, where in reaches.items() if where.everywhere],
        {it: [right for right, where in reaches.items() if where.covers(it)] for it in projects},
    )


def current() -> Actor:
    if named := _named.get():
        return named
    if found := _caller.get():
        return found.actor
    return THE_APP if on_server() else LOCAL_USER
