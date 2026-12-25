"""What the app does with its team servers."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import platform
import re
import secrets
import socket
import threading
import time
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlalchemy import select

from nx_engine import __version__
from nx_engine.contracts.desktop import (
    LoginChoice,
    ManagedSettings,
    NotATeamServerError,
    ServerAnswer,
    ServerFound,
    ServerKeyRefusedError,
    ServerKnownError,
    ServerNotFoundError,
    ServerRequest,
    ServerSignedOutError,
    ServerSignIn,
    SetByOrganisationError,
    SignInBegun,
    SignInOverError,
    TeamServer,
)
from nx_engine.contracts.security import (
    AuditResult,
    EgressPurpose,
    EgressRule,
    Secret,
    SecretNeedsEntryError,
    SecretNotFoundError,
    SecretState,
    SecretStoreState,
    SecretStoreUnavailableError,
    Security,
)
from nx_engine.core import db, registry
from nx_engine.core.errors import InvalidError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.desktop.models import ServerRow
from nx_engine.modules.desktop.servers import calls
from nx_engine.modules.desktop.servers.address import (
    THIS_COMPUTER,
    VERSION,
    check_version,
    host_of,
    port_of,
    read_address,
)
from nx_engine.modules.desktop.servers.copies import Copies
from nx_engine.modules.desktop.servers.passing import Passing

HEALTH = "/health/live"
SECURITY = "/api/v1/security"
TIME_TO_SIGN_IN = 11 * 60
"""Seconds. The server gives ten minutes, so it is the one that ends a sign-in."""
SIGN_OUT_TIMEOUT = httpx.Timeout(5.0)
SCREEN = "/desktop/workspaces"
"""Where the user signs in again."""
MAX_NAME = 80
SETUP_ONLY = "security.setup_code_not_allowed"


@dataclass(frozen=True, slots=True, kw_only=True)
class _Begun:
    server_id: str
    verifier: str
    state: str
    session_only: bool
    until: float


@dataclass(frozen=True, slots=True, kw_only=True)
class _Person:
    """Empty for a server with one key."""

    name: str | None = None
    id: str | None = None
    ends_at: datetime | None = None


def _security() -> Security:
    return registry.get(Security)


def _secret(server_id: str) -> str:
    return f"desktop/{server_id}/session"


def _this_computer() -> str:
    """The user reads it in the list of their sessions on the server."""
    system = {"Darwin": "macOS"}.get(platform.system(), platform.system())
    return f"{socket.gethostname()} ({system})"[:100]


def _kept() -> frozenset[str]:
    """The sign-ins that this computer has. One for a single session is gone after a new start of the app, and
    a backup on another computer has none."""
    secrets_here = _security().secrets.list()
    return frozenset(it.name for it in secrets_here if it.state is not SecretState.NEEDS_ENTRY)


def _view(row: ServerRow, kept: Collection[str], managed: ManagedSettings) -> TeamServer:
    # Only the server says when a sign-in is over: the clock of this computer can be wrong, and without a
    # network the stored copies can still be read.
    return TeamServer(
        id=row.id,
        name=row.name,
        address=row.address,
        version=row.version,
        sign_in=ServerSignIn(row.sign_in),
        is_signed_in=row.is_signed_in and _secret(row.id) in kept,
        person=row.person,
        person_id=row.person_id,
        ends_at=row.ends_at,
        is_managed=row.address == managed.team_server,
    )


class TeamServersService:
    def __init__(self, managed: ManagedSettings | None = None) -> None:
        self._managed = managed or ManagedSettings()
        self._begun: dict[str, _Begun] = {}
        self._lock = threading.Lock()
        self._copies = Copies()
        self._passing = Passing(self._copies, self.token, self._ended)

    # -- which ones there are ---------------------------------------------------------------- #

    def all(self) -> Sequence[TeamServer]:
        rows = self._rows()
        wanted = self._managed.team_server
        if wanted and not any(row.address == wanted for row in rows):
            self._add_managed(wanted)
            rows = self._rows()
        elif left := [row.id for row in rows if row.is_managed and row.address != wanted]:
            for server_id in left:
                self._remove(server_id)
            rows = self._rows()
        if wanted is not None:  # The others come back when the organisation removes its own.
            rows = [row for row in rows if row.address == wanted]
        kept = _kept() if rows else ()
        return [_view(row, kept, self._managed) for row in rows]

    @staticmethod
    def _rows() -> Sequence[ServerRow]:
        with db.read_session() as session:
            return session.scalars(select(ServerRow).order_by(ServerRow.id)).all()

    def _row(self, session: Any, server_id: str) -> ServerRow:
        row = session.get(ServerRow, server_id)
        if row is None or self._managed.team_server not in (None, row.address):
            raise ServerNotFoundError
        return row  # type: ignore[no-any-return]

    def get(self, server_id: str) -> TeamServer:
        with db.read_session() as session:
            row = self._row(session, server_id)
        return _view(row, _kept(), self._managed)

    # -- adding one ----------------------------------------------------------------------------- #

    def look(self, address: str, *, internal: bool = False) -> ServerFound:
        address = self._read_address(address)
        with db.read_session() as session:
            known = session.scalar(select(ServerRow.name).where(ServerRow.address == address))
        if known is not None:
            raise ServerKnownError(known)
        with self._allowed(address, internal=internal, keep=False):
            return self._ask_about(address)

    def _read_address(self, text: str) -> str:
        address, wanted = read_address(text), self._managed.team_server
        if wanted is not None and address != wanted:
            raise SetByOrganisationError(
                f"Your organisation has set {host_of(wanted)} as the only team server."
                if wanted
                else "Your organisation does not allow a team server."
            )
        return address

    def _add_managed(self, address: str) -> None:
        """Without asking the server, which may be away now. The app looks at it before each sign-in."""
        with self._lock, self._allowed(address, internal=True, keep=True) as rule:
            row = ServerRow(
                id=new_id(),
                name=host_of(address),
                address=address,
                version="",
                sign_in=ServerSignIn.PEOPLE.value,
                is_signed_in=False,
                person=None,
                person_id=None,
                ends_at=None,
                rule_id=rule.id if rule else None,
                added_at=utc_now(),
                is_managed=True,
            )
            with db.session() as session:
                if session.scalar(select(ServerRow.id).where(ServerRow.address == address)) is None:
                    session.add(row)
                    details = {"host": host_of(address), "by": "the organisation"}
                    self._note("desktop.server_added", row.id, details, session)

    def add(self, address: str, name: str, *, internal: bool = False) -> TeamServer:
        address = self._read_address(address)
        name = " ".join(name.split())[:MAX_NAME] or host_of(address)
        with self._allowed(address, internal=internal, keep=True) as rule:
            found = self._ask_about(address)
            row = ServerRow(
                id=new_id(),
                name=name,
                address=address,
                version=found.version,
                sign_in=found.sign_in.value,
                is_signed_in=False,
                person=None,
                person_id=None,
                ends_at=None,
                rule_id=rule.id if rule else None,
                added_at=utc_now(),
                is_managed=False,
            )
            with db.session() as session:
                known = session.scalar(select(ServerRow.name).where(ServerRow.address == address))
                if known is not None:
                    raise ServerKnownError(known)
                session.add(row)
                self._note("desktop.server_added", row.id, {"host": host_of(address)}, session)
        return _view(row, (), self._managed)

    @contextmanager
    def _allowed(self, address: str, *, internal: bool, keep: bool) -> Iterator[EgressRule | None]:
        """The user has asked for this address, so the app may connect to it. Without `keep`, or when the block
        raises, the permission goes away again, unless it was there before."""
        egress, host, port = _security().egress, host_of(address), port_of(address)
        internal = internal or host in THIS_COMPUTER
        before = next(
            (
                rule
                for rule in egress.rules()
                if (rule.purpose, rule.host, rule.port) == (EgressPurpose.TEAM_SERVER, host, port)
            ),
            None,
        )
        if before is not None and (before.internal or before.managed or not internal):
            yield None
            return
        rule = egress.allow(
            host, port, EgressPurpose.TEAM_SERVER, internal=internal, note="Team server"
        )
        done = False
        try:
            yield rule
            done = keep
        finally:
            if not done and before is None:
                egress.take_back(rule.id)
            elif not done and before is not None:
                egress.allow(host, port, EgressPurpose.TEAM_SERVER, note=before.note)

    def _ask_about(self, address: str) -> ServerFound:
        """Before anybody has signed in, a server says only its version and how to sign in."""
        health = calls.ask(address, "GET", HEALTH)
        said = calls.json_in(health)
        version = said.get("version")
        if not health.is_success or not isinstance(version, str) or not VERSION.fullmatch(version):
            raise NotATeamServerError(host_of(address))
        oldest = said.get("oldest_app")
        check_version(version, oldest if isinstance(oldest, str) else None, __version__)
        options = calls.ask(address, "GET", f"{SECURITY}/sign-in")
        if options.status_code == httpx.codes.UNAUTHORIZED:
            return ServerFound(address=address, version=version, sign_in=ServerSignIn.KEY)
        content = calls.good(address, options)
        choices = content.get("choices")
        if not isinstance(choices, list):
            raise NotATeamServerError(host_of(address))
        return ServerFound(
            address=address,
            version=version,
            sign_in=ServerSignIn.PEOPLE,
            logins=tuple(LoginChoice(id=str(it["id"]), name=str(it["name"])) for it in choices),
            needs_setup=content.get("setup_is_open") is True,
        )

    def logins(self, server_id: str) -> ServerFound:
        server = self.get(server_id)
        found = self._ask_about(server.address)
        with db.session() as session:
            row = self._row(session, server_id)
            row.version, row.sign_in = found.version, found.sign_in.value
        return found

    def check(self, server_id: str) -> TeamServer:
        self.logins(server_id)
        return self.get(server_id)

    # -- signing in -------------------------------------------------------------------------------- #

    def begin_sign_in(
        self, server_id: str, login_id: str, *, port: int | None, session_only: bool = False
    ) -> SignInBegun:
        server = self.get(server_id)
        if not re.fullmatch(r"[\w-]{1,64}", login_id, re.ASCII):
            raise InvalidError(
                "This login service does not exist.", next_step="Load the page again."
            )
        self._must_have_a_place(session_only)
        now = time.monotonic()
        begun = _Begun(
            server_id=server_id,
            verifier=secrets.token_urlsafe(48),
            state=secrets.token_urlsafe(24),
            session_only=session_only,
            until=now + TIME_TO_SIGN_IN,
        )
        with self._lock:
            self._begun[server_id] = begun
        digest = hashlib.sha256(begun.verifier.encode()).digest()
        query = {
            "provider": login_id,
            "challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
            "state": begun.state,
        }
        if port is not None:
            query["port"] = str(port)
        url = f"{server.address}{SECURITY}/sign-in/start?{urlencode(query)}"
        return SignInBegun(url=url, state=begun.state)

    def finish_sign_in(self, server_id: str, code: str, state: str | None) -> TeamServer:
        server = self.get(server_id)
        with self._lock:
            begun = self._begun.get(server_id)
        if begun is None or begun.until < time.monotonic():
            raise SignInOverError
        if state is not None and not secrets.compare_digest(state.encode(), begun.state.encode()):
            raise SignInOverError
        answer = calls.ask(
            server.address,
            "POST",
            f"{SECURITY}/sign-in/exchange",
            body={"code": code.strip(), "verifier": begun.verifier, "device": _this_computer()},
        )
        done = self._begin_session(server, answer, session_only=begun.session_only)
        with self._lock:
            if self._begun.get(server_id) is begun:
                del self._begun[server_id]
        return done

    def enter_in_emergency(
        self, server_id: str, code: Secret, *, name: str, why: str
    ) -> TeamServer:
        server = self.get(server_id)
        answer = calls.ask(
            server.address,
            "POST",
            f"{SECURITY}/sign-in/emergency",
            body={
                "code": code.reveal().strip(),
                "name": " ".join(name.split()),
                "why": " ".join(why.split()),
                "device": _this_computer(),
            },
        )
        return self._begin_session(server, answer, session_only=True)

    def _begin_session(
        self, server: TeamServer, answer: httpx.Response, *, session_only: bool
    ) -> TeamServer:
        content = calls.good(server.address, answer)
        token, ends_at = content.get("token"), content.get("ends_at")
        if not (isinstance(token, str) and token and isinstance(ends_at, str)):
            raise NotATeamServerError(host_of(server.address))
        person = _Person(
            name=str(content.get("name"))[:200],
            id=str(content.get("person_id"))[:100],
            ends_at=datetime.fromisoformat(ends_at),
        )
        return self._keep(server, Secret(token), person, session_only=session_only)

    def give_key(self, server_id: str, key: Secret, *, session_only: bool = False) -> TeamServer:
        server = self.get(server_id)
        self._must_have_a_place(session_only)
        text = key.reveal().strip()
        if not text.isascii() or not text.isprintable() or " " in text:
            raise ServerKeyRefusedError
        answer = calls.ask(server.address, "GET", "/api/v1/core/status", token=text)
        if answer.status_code == httpx.codes.UNAUTHORIZED:
            raise ServerKeyRefusedError
        problem = calls.problem_in(answer)
        if problem is not None and problem.code == SETUP_ONLY:
            # The code for the first setup. It opens the settings of the login and nothing else.
            return self._keep(server, Secret(text), _Person(name="First setup"), session_only=True)
        calls.good(server.address, answer)
        return self._keep(server, Secret(text), _Person(), session_only=session_only)

    def _must_have_a_place(self, session_only: bool) -> None:
        status = _security().secrets.status()
        if not session_only and status.state is SecretStoreState.UNAVAILABLE:
            raise SecretStoreUnavailableError(
                "This computer has no safe place for the sign-in.",
                next_step="Sign in for this session only, or set up a secret store and try again.",
            )

    def _keep(
        self, server: TeamServer, token: Secret, person: _Person, *, session_only: bool
    ) -> TeamServer:
        server_id, before = server.id, self.token(server.id)
        with db.session() as session:
            row = self._row(session, server_id)
            if row.person_id != person.id:
                self._copies.clear(server_id)
            _security().secrets.put(
                _secret(server_id),
                token,
                label=f"Sign-in to “{row.name}”",
                screen_path=SCREEN,
                session_only=session_only,
            )
            row.is_signed_in = True
            row.person, row.person_id, row.ends_at = person.name, person.id, person.ends_at
            self._note("desktop.server_signed_in", server_id, None, session)
            done = _view(row, (_secret(server_id),), self._managed)
        if before is not None and before != token.reveal():
            self._end_there(server, before)  # somebody signed in again before the time was over
        return done

    # -- signing out --------------------------------------------------------------------------------- #

    def sign_out(self, server_id: str) -> bool:
        server = self.get(server_id)
        with self._lock:
            self._begun.pop(server_id, None)
        token = self.token(server_id)
        self._forget(server_id, "desktop.server_signed_out")
        try:
            return token is None or self._end_there(server, token)
        finally:
            self._copies.clear(server_id)

    @staticmethod
    def _end_there(server: TeamServer, token: str) -> bool:
        if server.sign_in is ServerSignIn.KEY:
            return True
        try:
            answer = calls.ask(
                server.address,
                "DELETE",
                f"{SECURITY}/session",
                token=token,
                timeout=SIGN_OUT_TIMEOUT,
            )
        except Exception:  # The sign-in is gone from this computer, and that is what counts here.
            return False
        return answer.is_success or answer.status_code == httpx.codes.UNAUTHORIZED

    def remove(self, server_id: str) -> None:
        if self.get(server_id).is_managed:
            raise SetByOrganisationError("Your organisation has set this team server.")
        self.sign_out(server_id)
        self._remove(server_id)

    def _remove(self, server_id: str) -> None:
        self._copies.clear(server_id)
        _security().secrets.delete(_secret(server_id))
        with db.session() as session:
            row = session.get_one(ServerRow, server_id)
            rule_id = row.rule_id
            self._note("desktop.server_removed", server_id, {"host": host_of(row.address)}, session)
            session.delete(row)
        if rule_id is not None:
            _security().egress.take_back(rule_id)

    def _ended(self, server_id: str, token: str) -> None:
        """The server says that this sign-in is over: its time has come, or the access was removed."""
        # A late answer to an older sign-in must not end the one that the user has just begun.
        if self.token(server_id) == token:
            self._forget(server_id, "desktop.server_session_ended")
            self._copies.clear(server_id)

    def _forget(self, server_id: str, action: str) -> None:
        _security().secrets.delete(_secret(server_id))
        with db.session() as session:
            row = self._row(session, server_id)
            was, row.is_signed_in, row.ends_at = row.is_signed_in, False, None
            row.person = row.person_id = None
            if was:
                self._note(action, server_id, None, session)

    def token(self, server_id: str) -> str | None:
        with contextlib.suppress(SecretNotFoundError, SecretNeedsEntryError):
            return _security().secrets.get(_secret(server_id)).reveal()
        return None

    # -- working with one ------------------------------------------------------------------------------ #

    async def pass_on(self, server_id: str, request: ServerRequest) -> ServerAnswer:
        return await self._passing.send(lambda: self.get(server_id), request)

    def client(self, server_id: str) -> httpx.Client:
        server, token = self.get(server_id), self.token(server_id)
        if token is None or not server.is_signed_in:
            raise ServerSignedOutError(server.name)
        return _security().egress.client(
            EgressPurpose.TEAM_SERVER,
            base_url=server.address,
            headers={"authorization": f"Bearer {token}"},
            timeout=calls.TIMEOUT,
        )

    @staticmethod
    def _note(action: str, server_id: str, details: dict[str, Any] | None, session: Any) -> None:
        _security().audit.record(
            action, "team_server", server_id, details, result=AuditResult.SUCCEEDED, session=session
        )
