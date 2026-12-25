"""Who is acting now. Each request and each job of the team server has its own answer."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime

from nx_engine.contracts.security import LOCAL_USER, THE_APP, Actor
from nx_engine.core import host
from nx_engine.core.errors import NotAvailableError
from nx_engine.modules.security.identity.roles import Grant


@dataclass(frozen=True, slots=True, kw_only=True)
class Caller:
    """Somebody with an open session, or with the code for the first setup."""

    actor: Actor
    session_id: str | None
    """None during the first setup."""
    grants: Sequence[Grant]
    ends_at: datetime | None


_caller: ContextVar[Caller | None] = ContextVar("security_caller", default=None)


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
    token = _caller.set(caller)
    try:
        yield
    finally:
        _caller.reset(token)


def current() -> Actor:
    if found := _caller.get():
        return found.actor
    return THE_APP if on_server() else LOCAL_USER
