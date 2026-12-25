"""Stand-in for `desktop`. There is never an update, a backup holds nothing real, and the only team server has the
address `SERVER` and answers each request with `respond`."""

from __future__ import annotations

import tempfile
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from nx_engine.contracts.desktop import (
    BackupCopy,
    LoginChoice,
    ManagedSettings,
    RunAtWork,
    ServerAddressInvalidError,
    ServerAnswer,
    ServerAwayError,
    ServerFound,
    ServerKeyRefusedError,
    ServerKnownError,
    ServerNotFoundError,
    ServerRequest,
    ServerSignedOutError,
    ServerSignIn,
    SignInBegun,
    SignInOverError,
    TeamServer,
    UpdateFile,
    UpdateServerAwayError,
)
from nx_engine.contracts.security import Secret

if TYPE_CHECKING:
    import httpx

SERVER = "https://nx.example.com"
CODE = "made-up-code"
"""What the browser would bring back."""


class FakeTeamServers:
    """Knows one team server, where Ana Diaz (made up) signs in with `CODE`."""

    def __init__(self) -> None:
        self.respond: Callable[[httpx.Request], httpx.Response] | None = None
        """Plays the server. Without it, the server is away."""
        self._servers: dict[str, TeamServer] = {}
        self._states: dict[str, str] = {}

    def all(self) -> Sequence[TeamServer]:
        return tuple(self._servers.values())

    def look(self, address: str, *, internal: bool = False) -> ServerFound:
        if not address.startswith("https://"):
            raise ServerAddressInvalidError
        if address != SERVER:
            raise ServerAwayError(address.removeprefix("https://"))
        return ServerFound(
            address=SERVER,
            version="0.1.0",
            sign_in=ServerSignIn.PEOPLE,
            logins=(LoginChoice(id="sample", name="Sample login"),),
        )

    def add(self, address: str, name: str, *, internal: bool = False) -> TeamServer:
        found = self.look(address, internal=internal)
        if self._servers:
            raise ServerKnownError(next(iter(self._servers.values())).name)
        server = TeamServer(
            id=str(uuid4()),
            name=name or "nx.example.com",
            address=address,
            version=found.version,
            sign_in=found.sign_in,
            is_signed_in=False,
        )
        return self._put(server)

    def check(self, server_id: str) -> TeamServer:
        return self._get(server_id)

    def logins(self, server_id: str) -> ServerFound:
        return self.look(self._get(server_id).address)

    def begin_sign_in(
        self, server_id: str, login_id: str, *, port: int | None, session_only: bool = False
    ) -> SignInBegun:
        self._get(server_id)
        self._states[server_id] = state = uuid4().hex
        return SignInBegun(url=f"{SERVER}/sign-in?state={state}", state=state)

    def finish_sign_in(self, server_id: str, code: str, state: str | None) -> TeamServer:
        expected = self._states.get(server_id)
        if code != CODE or expected is None or state not in (None, expected):
            raise SignInOverError
        del self._states[server_id]
        ends_at = datetime.now(UTC) + timedelta(hours=8)
        server = self._get(server_id)
        return self._put(
            replace(server, is_signed_in=True, person="Ana Diaz", person_id="ana", ends_at=ends_at)
        )

    def enter_in_emergency(
        self, server_id: str, code: Secret, *, name: str, why: str
    ) -> TeamServer:
        raise SignInOverError

    def give_key(self, server_id: str, key: Secret, *, session_only: bool = False) -> TeamServer:
        raise ServerKeyRefusedError

    def sign_out(self, server_id: str) -> bool:
        server = self._get(server_id)
        self._put(replace(server, is_signed_in=False, person=None, ends_at=None))
        return True

    def remove(self, server_id: str) -> None:
        del self._servers[self._get(server_id).id]

    async def pass_on(self, server_id: str, request: ServerRequest) -> ServerAnswer:
        query = f"?{request.query}" if request.query else ""
        body = b"".join([part async for part in request.body]) if request.body else None
        with self.client(server_id) as client:
            answer = client.request(request.method, f"{request.path}{query}", content=body)

        async def content() -> AsyncIterator[bytes]:
            yield answer.content

        async def close() -> None: ...

        headers = {"content-type": answer.headers.get("content-type", "")}
        return ServerAnswer(status=answer.status_code, headers=headers, body=content(), close=close)

    def client(self, server_id: str) -> httpx.Client:
        import httpx

        server = self._get(server_id)
        if not server.is_signed_in:
            raise ServerSignedOutError(server.name)

        def answer(request: httpx.Request) -> httpx.Response:
            if self.respond is None:
                raise httpx.ConnectError("made up: the server is away", request=request)
            return self.respond(request)

        transport = httpx.MockTransport(answer)
        return httpx.Client(base_url=server.address, transport=transport)  # egress: never connects

    def _get(self, server_id: str) -> TeamServer:
        if server_id not in self._servers:
            raise ServerNotFoundError
        return self._servers[server_id]

    def _put(self, server: TeamServer) -> TeamServer:
        self._servers[server.id] = server
        return server


class FakeDesktop:
    """Plays a computer without a network."""

    restored: tuple[datetime, str] | None = None
    managed = ManagedSettings()
    """A test can put its own here."""

    def __init__(self) -> None:
        self.servers = FakeTeamServers()

    def open_update_file(self, address: str, name: str, start: int = 0) -> UpdateFile:
        raise UpdateServerAwayError(address)

    def copy_for_backup(self) -> BackupCopy:
        folder = Path(tempfile.mkdtemp(prefix="nx-"))
        database = folder / "copy.db"
        database.write_bytes(b"MADE-UP DATABASE")
        now = datetime.now(UTC)
        return BackupCopy(
            folder=folder,
            name="Made-up workspace",
            created_at=now,
            database=database,
            made_at=now,
            recovery_key=Secret("MADE-UP-RECOVERY-KEY"),
            key_file="{}",
            own_key_file="{}",
        )

    def training_at_work(self) -> tuple[RunAtWork, ...]:
        return ()

    def pause_waiting_run(self, run_id: str) -> None: ...

    def note_restored(self, made_at: datetime, app_version: str) -> None:
        self.restored = (made_at, app_version)
