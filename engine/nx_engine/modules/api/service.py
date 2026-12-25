"""What `api` does: it keeps the keys, opens and closes the address for scripts, and sends copies of runs."""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
import time
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from datetime import datetime, timedelta
from typing import cast

from fastapi import FastAPI, Request
from sqlalchemy import select
from starlette.datastructures import Headers

from nx_engine.contracts.api import (
    DEFAULT_PORT,
    Access,
    AccessState,
    Api,
    ApiKey,
    KeyEndedError,
    KeyKind,
    KeyNotFoundError,
    KeyWrongError,
    NewApiKey,
    check_new_key,
)
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import (
    LOCAL_USER,
    Actor,
    ActorKind,
    AuditCategory,
    AuditResult,
    Security,
    SecurityError,
)
from nx_engine.core import db, host, registry
from nx_engine.core.errors import AppError, DesktopOnlyError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from .agents.calls import ToolCalls
from .agents.errands import Errands
from .agents.inside import Inside
from .door import HOST, Door, address_of
from .models import AccessRow, KeyRow
from .run_copies.sender import Sender
from .tuning import files
from .tuning.jobs import Ask
from .tuning.keeper import Keeper

log = logging.getLogger(__name__)

THE_ROW = "local"
PREFIX = "nxapi-"
REMEMBER_USE_EVERY = timedelta(minutes=1)
TELL_EVERY = 60.0
"""(proposed) Seconds between two entries in the activity log about refusals for the same reason."""

_REASONS = {
    AccessState.OFF: "Scripts cannot call the app.",
    AccessState.STARTING: "The app is opening the address for scripts.",
    AccessState.RUNNING: "Scripts on this computer can call the app with a key.",
}


def create() -> Api:
    """Return the implementation of this module's contract. The registry calls this once."""
    return ApiService()


def start() -> None:
    """The engine calls this when the workspace is open."""
    here = service()
    if not host.current().is_server:
        here.open()
    registry.get(Projects).register(here.sender.targets)
    registry.get(Projects).register(here.errands)
    registry.get(Projects).register(here.tuning)
    here.sender.start()
    host.every_hour(files.remove_old)
    if not host.current().is_server:
        here.tuning.start(inside_as_the_user())


def stop() -> None:
    """The engine calls this before the workspace closes."""
    here = service()
    here.tuning.close()
    here.sender.close()
    here.close()


def service() -> ApiService:
    return cast(ApiService, registry.get(Api))


def inside(request: Request) -> Ask:
    """Asks the app with the rights of whoever sent this call."""
    app = host.current().app
    assert app is not None
    asker = Inside(app, request.headers)
    return lambda method, path, body: asker.ask(method, f"/api/v1{path}", body)


def inside_as_the_user() -> Ask:
    """Asks the app as its only user. Not on a team server."""
    app = host.current().app
    assert app is not None, "the app is built before a workspace opens"
    # The engine wants the name with a port, whichever it is.
    headers = Headers({"host": f"{HOST}:0", "authorization": f"Bearer {_token_of(app)}"})
    asker = Inside(app, headers, own_loop=True)
    return lambda method, path, body: asker.ask(method, f"/api/v1{path}", body)


class ApiService:
    """Each workspace has its own switch and its own keys."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        """For the address. Whoever has it may wait for calls to end, so no call may wait for it."""
        self._door: Door | None = None
        self._keys: dict[str, ApiKey] = {}
        """By the digest of the key. A call must not wait for the database."""
        self._keys_lock = threading.Lock()
        self._refusals = Refusals()
        self.sender = Sender()
        self.errands = Errands()
        self.tool_calls = ToolCalls()
        self.tuning = Keeper()

    # --- the address ---

    def open(self) -> None:
        """Do what the user has chosen."""
        with self._lock, db.read_session() as session:
            self._keys = {row.digest: _to_key(row) for row in session.scalars(select(KeyRow))}
            chosen = session.get(AccessRow, THE_ROW)
            if chosen and chosen.is_on:
                self._open_door(chosen.port)

    def close(self) -> None:
        with self._lock:
            if self._door:
                self._door.close()
                self._door = None

    def access(self) -> Access:
        with self._lock:
            with db.read_session() as session:
                chosen = session.get(AccessRow, THE_ROW)
            port = chosen.port if chosen else DEFAULT_PORT
            state = self._door.state if self._door else AccessState.OFF
        taken = state is AccessState.PORT_TAKEN
        return Access(
            on=chosen is not None and chosen.is_on,
            state=state,
            port=port,
            address=address_of(port),
            reason=f"Another program on this computer uses port {port}, so scripts get no answer."
            if taken
            else _REASONS[state],
            next_step="Close the other program, and the API starts by itself. Or choose another port, and give "
            "your scripts the new address."
            if taken
            else None,
        )

    def change_access(self, *, on: bool, port: int) -> Access:
        _only_on_a_desktop()
        with self._lock:
            before = self.access()
            if (before.on, before.port) == (on, port):
                return before
            with db.session() as session:
                session.merge(AccessRow(id=THE_ROW, is_on=on, port=port))
                registry.get(Security).audit.record(
                    "api.access_changed",
                    "api_access",
                    THE_ROW,
                    {"on": on, "port": port},
                    category=AuditCategory.SECURITY,
                    session=session,
                )
            self.close()
            if on:
                self._open_door(port)
            return self.access()

    def _open_door(self, port: int) -> None:
        app = host.current().app
        assert app is not None, "the app is built before a workspace opens"
        self._door = Door(self, app, _token_of(app), port)
        self._door.open()

    # --- the keys ---

    def list_keys(self) -> Sequence[ApiKey]:
        with db.read_session() as session:
            rows = session.scalars(select(KeyRow).order_by(KeyRow.id.desc()))
            return [_to_key(row) for row in rows]

    def make_key(self, name: str, ends_at: datetime, kind: KeyKind = KeyKind.SCRIPT) -> NewApiKey:
        _only_on_a_desktop()
        now = utc_now()
        name = check_new_key(name, ends_at, now)
        # 256 random bits. That is too many to guess, so a plain digest is enough.
        key = PREFIX + secrets.token_urlsafe(32)
        row = KeyRow(
            id=new_id(),
            name=name,
            digest=_digest_of(key),
            ending=key[-4:],
            created_at=now,
            ends_at=ends_at,
            taken_back_at=None,
            last_used_at=None,
            kind=kind,
        )
        with self._keys_lock:
            with db.session() as session:
                session.add(row)
                registry.get(Security).audit.record(
                    "api.key_made",
                    "api_key",
                    row.id,
                    {"name": name, "kind": kind.value, "ends_at": ends_at.isoformat()},
                    category=AuditCategory.SECURITY,
                    session=session,
                )
            info = self._keys[row.digest] = _to_key(row)
        return NewApiKey(key=key, info=info)

    def take_back_key(self, key_id: str) -> ApiKey:
        with self._keys_lock:
            with db.session() as session:
                row = session.get(KeyRow, key_id)
                if row is None:
                    raise KeyNotFoundError
                if row.taken_back_at is None:
                    row.taken_back_at = utc_now()
                    registry.get(Security).audit.record(
                        "api.key_taken_back",
                        "api_key",
                        row.id,
                        {"name": row.name},
                        category=AuditCategory.SECURITY,
                        session=session,
                    )
            info = self._keys[row.digest] = _to_key(row)
        return info

    # --- for the door ---

    def let_in(self, key: str) -> ApiKey:
        found = self._keys.get(_digest_of(key))
        if found is None:
            raise KeyWrongError
        if not _is_good(found):
            raise KeyEndedError(found.name, taken_back=found.taken_back_at is not None)
        return found

    def works(self, key_id: str) -> bool:
        return any(key.id == key_id and _is_good(key) for key in list(self._keys.values()))

    def note_refusal(self, error: AppError, origin: str | None, key: ApiKey | None = None) -> None:
        """Write to the activity log that somebody was not let in, once a minute for each reason."""
        tries = self._refusals.count(f"{error.code} {key.id}" if key else error.code)
        if not tries:
            return
        try:
            registry.get(Security).audit.record(
                "api.call_refused",
                "api_access",
                THE_ROW,
                {"reason": error.code, "tries": tries, "web_page": _one_line(origin)},
                category=AuditCategory.SECURITY,
                result=AuditResult.REFUSED,
                actor=actor_of(key)
                if key
                else Actor(kind=ActorKind.AGENT, name="Unknown program on this computer"),
            )
        except SecurityError:
            log.warning("A refused call is not in the activity log.", exc_info=True)

    def acting_as(self, key: ApiKey) -> AbstractContextManager[None]:
        return registry.get(Security).identity.acting_as(actor_of(key))

    def use_errand(self, digest: str) -> None:
        self.errands.use(digest)

    def remember_use(self, key: ApiKey) -> None:
        now = utc_now()
        if key.last_used_at and now - key.last_used_at < REMEMBER_USE_EVERY:
            return
        with self._keys_lock, db.session() as session:
            row = session.get(KeyRow, key.id)
            if row:
                row.last_used_at = now
                self._keys[row.digest] = _to_key(row)


class Refusals:
    """Counts refused calls, so that a thousand of them are one entry in the activity log."""

    def __init__(self, now: Callable[[], float] = time.monotonic) -> None:
        self._now = now
        self._told: dict[str, float] = {}
        self._waiting: Counter[str] = Counter()
        self._lock = threading.Lock()

    def count(self, reason: str) -> int:
        """Return how many calls the entry that is due now stands for, or 0 when none is due."""
        with self._lock:
            self._waiting[reason] += 1
            now = self._now()
            if now - self._told.get(reason, -TELL_EVERY) < TELL_EVERY:
                return 0
            self._told[reason] = now
            return self._waiting.pop(reason)


def _only_on_a_desktop() -> None:
    if host.current().is_server:
        raise DesktopOnlyError("The API for scripts on the same computer")


def actor_of(key: ApiKey) -> Actor:
    """The name in the activity log. A script does what its user wants, so it acts as this person."""
    if key.kind is KeyKind.AGENT:
        return Actor(kind=ActorKind.AGENT, name=key.name, id=key.id)
    return Actor(kind=ActorKind.USER, name=f"{LOCAL_USER.name}, with the key “{key.name}”")


def _is_good(key: ApiKey) -> bool:
    return key.taken_back_at is None and utc_now() < key.ends_at


def _token_of(app: FastAPI) -> str:
    return str(app.state.settings.token)


def _digest_of(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def _one_line(text: str | None) -> str | None:
    return "".join(c for c in text if c.isprintable())[:200] if text else None


def _to_key(row: KeyRow) -> ApiKey:
    return ApiKey(
        id=row.id,
        name=row.name,
        kind=KeyKind(row.kind),
        ending=row.ending,
        created_at=row.created_at,
        ends_at=row.ends_at,
        taken_back_at=row.taken_back_at,
        last_used_at=row.last_used_at,
    )
