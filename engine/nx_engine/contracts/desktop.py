"""Contract of `desktop`: what the desktop app needs from the engine for itself.

The app has no way to the network of its own. It asks here for the files of an update, so that they go
through `security.egress` like every other connection. See docs/decisions/E03.6.md.

It also asks here for what a backup needs beside the files of the workspace. See docs/decisions/E03.7.md.

And it asks which training runs have a worker, so that it does not close while more of them wait. See
docs/decisions/E03.4.md.

And it reaches the team servers of the user through here. The engine keeps the keys and passes requests on, so that
the app sees neither. See docs/decisions/E03.10.md.

And it says what the organisation has set on this computer, for the modules whose settings these are. See
docs/decisions/E03.9.md.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from nx_engine.contracts.security import EgressPurpose, Secret
from nx_engine.core.errors import (
    AppError,
    ConflictError,
    InvalidError,
    NotAvailableError,
    NotFoundError,
    RefusedError,
)

if TYPE_CHECKING:
    import httpx


@dataclass(frozen=True, slots=True, kw_only=True)
class ManagedConnection:
    """A connection that the organisation wants. The user is not asked, and cannot take it back."""

    host: str
    port: int
    purpose: EgressPurpose


@dataclass(frozen=True, slots=True, kw_only=True)
class ManagedSettings:
    """What the organisation has set on this computer (DSK-17). It never changes while the engine runs.

    None means that the user decides. Never write one of these values into the settings of the user: they come
    back when the organisation removes its own.
    """

    allowed_hosts: tuple[str, ...] | None = None
    """No other host can be reached or allowed. `nx.example.com`, `nx.example.com:8443` or `*.example.com`."""
    model_store: str | None = None
    """The only address from which base models may come. Empty: none, because the value was not valid."""
    team_server: str | None = None
    """The only team server that may be used. Empty: none, because the value was not valid."""
    connections: tuple[ManagedConnection, ...] = ()
    """What the addresses above need, and the one for updates."""

    def may_connect(self, host: str, port: int) -> bool:
        """Whether the organisation lets the app connect there. It says nothing about the user."""
        if self.allowed_hosts is None:
            return True
        host = host.lower().rstrip(".")
        if any((host, port) == (it.host, it.port) for it in self.connections):
            return True
        for allowed in self.allowed_hosts:
            name, _, wanted = allowed.partition(":")
            if wanted and int(wanted) != port:
                continue
            if host == name or (name.startswith("*.") and host.endswith(name[1:])):
                return True
        return False


class SetByOrganisationError(RefusedError):
    """This setting is locked."""

    code = "desktop.set_by_organisation"

    def __init__(self, detail: str) -> None:
        super().__init__(
            detail, next_step="Ask the person who manages this app in your organisation."
        )


@dataclass(frozen=True, slots=True)
class UpdateFile:
    """A file of a release, on its way."""

    start: int
    """The first byte that comes. 0 when the server cannot go on in the middle."""
    chunks: Iterator[bytes]
    """Close it, or read it to the end. Raises `httpx.TransportError` when the connection breaks off."""


@dataclass(frozen=True, slots=True, kw_only=True)
class BackupCopy:
    """The parts of a backup that only the engine can make."""

    folder: Path
    """The folder of the workspace, with all its other files."""
    name: str
    created_at: datetime
    database: Path
    """A copy of the database, made while the workspace is in use. The caller removes it."""
    made_at: datetime
    recovery_key: Secret
    """Opens the copy on another computer. Made for this backup, and unknown to everybody else."""
    key_file: str
    """The text of a `workspace-key.json` that this recovery key opens."""
    own_key_file: str
    """The one that the workspace has now. It takes its place back after the restore."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunAtWork:
    """A training run that has a worker now, and how far it is. None means not known yet."""

    run_id: str
    step: int | None = None
    total_steps: int | None = None
    """Of the part that it is in. A run with preferences has two parts."""
    seconds: float | None = None
    """Working time so far, without pauses."""
    seconds_left: float | None = None


class UpdateAddressInvalidError(InvalidError):
    """Not the address of a folder over HTTPS."""

    code = "desktop.update_address_invalid"

    def __init__(self) -> None:
        super().__init__(
            "The update address has to start with “https://” and lead to a folder.",
            next_step="Correct the address in the settings, for example “https://updates.example.com/app”.",
        )


class UpdateAddressNotAllowedError(RefusedError):
    """Nobody has allowed a connection to this address for updates."""

    code = "desktop.update_address_not_allowed"

    def __init__(self, host: str) -> None:
        super().__init__(
            f"The app may not connect to {host} for updates yet.",
            next_step="Allow the address in the settings under “Updates” if you trust it.",
        )


class UpdateAddressInternalError(RefusedError):
    """The address leads into the own network, which needs a permission of its own."""

    code = "desktop.update_address_internal"

    def __init__(self, host: str) -> None:
        super().__init__(
            f"{host} is a computer inside your network, and the app may not connect to it yet.",
            next_step="Allow it in the settings under “Updates” if your company keeps its updates there.",
        )


class UpdateServerAwayError(NotAvailableError):
    """The server does not answer, or answers with an error."""

    code = "desktop.update_server_away"

    def __init__(self, host: str) -> None:
        super().__init__(
            f"The update server {host} does not answer.",
            next_step="Nothing to do. The app tries again later. If this lasts for days, check the address.",
        )


class UpdateFileMissingError(NotFoundError):
    """The server answers, and does not have the file."""

    code = "desktop.update_file_missing"

    def __init__(self, host: str, name: str) -> None:
        super().__init__(
            f"{host} has no file “{name}” at the update address.",
            next_step="Check the update address in the settings, or ask IT.",
        )


class BackupNotReadyError(NotAvailableError):
    """`core` or `security` does not have what a copy needs yet."""

    code = "desktop.backup_not_ready"

    def __init__(self) -> None:
        super().__init__(
            "This version of the app cannot make a backup yet.",
            next_step="Copy the folder of the workspace while the app is closed, or wait for the next version.",
        )


# --- Team servers -----------------------------------------------------------------------------


class ServerSignIn(StrEnum):
    """How a team server knows who calls."""

    PEOPLE = "people"
    """Everybody signs in with the login page of the company."""
    KEY = "key"
    """The server has one key for all who use it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LoginChoice:
    """One login service of a team server."""

    id: str
    name: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ServerFound:
    """What a server says about itself before anybody has signed in."""

    address: str
    """Scheme, name and port, and nothing behind it."""
    version: str
    sign_in: ServerSignIn
    logins: Sequence[LoginChoice] = ()
    needs_setup: bool = False
    """No admin has signed in yet. Somebody has to finish the setup with its code first."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TeamServer:
    """A team server that the user has added to this workspace."""

    id: str
    name: str
    address: str
    version: str
    """When the app looked last."""
    sign_in: ServerSignIn
    is_signed_in: bool
    person: str | None = None
    """Who is signed in. None for a server with one key."""
    person_id: str | None = None
    """Two people can have the same name."""
    ends_at: datetime | None = None
    """When this sign-in ends at the latest."""
    is_managed: bool = False
    """The organisation has set it, so nobody can remove it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SignInBegun:
    url: str
    """For the browser of the user."""
    state: str
    """Comes back with the code. Another value means that this answer is not ours."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ServerRequest:
    """A request of a screen, on its way to a team server."""

    method: str
    path: str
    """Starts with `/api/v1/`, still with its percent signs."""
    query: str = ""
    headers: Mapping[str, str] = field(default_factory=dict)
    body: AsyncIterator[bytes] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ServerAnswer:
    status: int
    headers: Mapping[str, str]
    body: AsyncIterator[bytes]
    close: Callable[[], Awaitable[None]]
    """Call it at the end, also when nobody has read the body."""


COPY_OF = "x-nx-copy-of"
"""This header says that the server was away, and that the answer is the stored copy of this time."""


class ServerNotFoundError(NotFoundError):
    code = "desktop.server_not_found"

    def __init__(self) -> None:
        super().__init__(
            "This team server is not set up in the open workspace.",
            next_step="Add it under “Team servers”.",
        )


class ServerAddressInvalidError(InvalidError):
    code = "desktop.server_address_invalid"

    def __init__(self) -> None:
        super().__init__(
            "This is not the address of a team server.",
            next_step="Enter it as you got it, for example “https://nx.example.com”. It has to start with “https://”.",
        )


class ServerKnownError(ConflictError):
    code = "desktop.server_known"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"This server is set up already, as “{name}”.", next_step="Choose it in the list."
        )


class ServerInternalError(RefusedError):
    """The user has to say yes to an address inside the own network."""

    code = "desktop.server_internal"

    def __init__(self, host: str) -> None:
        super().__init__(
            f"{host} is a computer inside your network, or this one.",
            next_step="Connect if your company runs its team server there.",
        )


class ServerAwayError(NotAvailableError):
    code = "desktop.server_away"

    def __init__(self, host: str, why: str = "does not answer") -> None:
        super().__init__(
            f"{host} {why}.",
            next_step="Check your network or VPN, then try again. Nothing was sent or changed.",
        )


class ServerUnclearError(NotAvailableError):
    """The connection broke off after a change was sent."""

    code = "desktop.server_unclear"

    def __init__(self, host: str) -> None:
        super().__init__(
            f"The connection to {host} broke off, so the app does not know whether your change arrived.",
            next_step="Load the page again and look, before you send it once more.",
        )


class CopiesLeftError(ConflictError):
    code = "desktop.copies_left"

    def __init__(self) -> None:
        super().__init__(
            "Some stored pages of the server could not be removed from this computer.",
            next_step="Close other programs that may read them, such as a virus scanner, then sign out again.",
        )


class ServerCertificateError(NotAvailableError):
    """The connection would not be safe, so there is none, and no way around this."""

    code = "desktop.server_certificate"

    def __init__(self, host: str, why: str, next_step: str) -> None:
        super().__init__(f"The certificate of {host} {why}.", next_step=next_step)


class NotATeamServerError(InvalidError):
    code = "desktop.not_a_team_server"

    def __init__(self, host: str) -> None:
        super().__init__(
            f"{host} answers, but it is not a team server of Nx FineTuningApp.",
            next_step="Check the address with the person who runs the server.",
        )


class AppTooOldError(ConflictError):
    code = "desktop.app_too_old"

    def __init__(self, server: str, needs: str, have: str) -> None:
        super().__init__(
            f"The team server has version {server} and needs version {needs} of this app, or a newer one. "
            f"You have {have}.",
            next_step="Update the app in the settings under “Updates”, or ask IT.",
        )


class ServerSignedOutError(AppError):
    """Nobody is signed in to this server from this workspace, or not any more."""

    code = "desktop.server_signed_out"
    status = 401
    title = "Not signed in to the team server"

    def __init__(self, name: str, why: str = "") -> None:
        """`why` is what the server says, such as that the access was removed."""
        super().__init__(
            f"You are not signed in to “{name}”. {why}".rstrip(), next_step="Sign in again."
        )


class SignInOverError(ConflictError):
    """The answer of the browser does not belong to a sign-in that the app has begun, or it is too late."""

    code = "desktop.sign_in_over"

    def __init__(self) -> None:
        super().__init__(
            "This sign-in is over, or it began somewhere else.", next_step="Start to sign in again."
        )


class ServerKeyRefusedError(RefusedError):
    code = "desktop.server_key_refused"

    def __init__(self) -> None:
        super().__init__(
            "The server does not know this key.",
            next_step="Ask the person who runs the server for its key, and enter it again.",
        )


class ServerProblemError(AppError):
    """The server refused something, in its own words."""

    def __init__(self, status: int, code: str, title: str, detail: str, next_step: str) -> None:
        super().__init__(detail, next_step=next_step, code=code)
        self.status = status
        self.title = title


@runtime_checkable
class TeamServers(Protocol):
    """The team servers of the open workspace. Each has its own sign-in and its own copies."""

    def all(self) -> Sequence[TeamServer]:
        """In the order in which they were added."""
        ...

    def look(self, address: str, *, internal: bool = False) -> ServerFound:
        """Connect for the first time, because the user asked for it: check the certificate and the version.

        `internal` says that the user knows that the address is inside the own network. Raises
        `ServerInternalError` without it, and the other errors above.
        """
        ...

    def add(self, address: str, name: str, *, internal: bool = False) -> TeamServer:
        """Keep a server that `look` has found. Raises `ServerKnownError`, and the errors of `look`."""
        ...

    def check(self, server_id: str) -> TeamServer:
        """Ask an added server for its version again. Raises `AppTooOldError`, `ServerAwayError` and others."""
        ...

    def logins(self, server_id: str) -> ServerFound:
        """How people can sign in to an added server now."""
        ...

    def begin_sign_in(
        self, server_id: str, login_id: str, *, port: int | None, session_only: bool = False
    ) -> SignInBegun:
        """`port` is where the app waits for the browser. Without it, the browser shows a code to copy.

        Raises `SecretStoreUnavailableError` when the computer cannot keep the sign-in. Then the user may
        choose `session_only`.
        """
        ...

    def finish_sign_in(self, server_id: str, code: str, state: str | None) -> TeamServer:
        """`state` is None for a code that the user has copied. Raises `SignInOverError`."""
        ...

    def enter_in_emergency(
        self, server_id: str, code: Secret, *, name: str, why: str
    ) -> TeamServer:
        """When the login service of the company does not work. The sign-in is gone when the app closes."""
        ...

    def give_key(self, server_id: str, key: Secret, *, session_only: bool = False) -> TeamServer:
        """For a server with one key, or the code for the first setup. Raises `ServerKeyRefusedError`."""
        ...

    def sign_out(self, server_id: str) -> bool:
        """Remove the sign-in and the stored copies from this computer. False when the server did not
        answer, so that the session there goes on until its end."""
        ...

    def remove(self, server_id: str) -> None:
        """Sign out, and forget the server."""
        ...

    async def pass_on(self, server_id: str, request: ServerRequest) -> ServerAnswer:
        """Send a request to the server and pass its answer back.

        When the server is away, a page that was read before comes from the stored copy, with the header
        `COPY_OF`. Raises `ServerSignedOutError`, `ServerAwayError` and `ServerCertificateError`.
        """
        ...

    def client(self, server_id: str) -> httpx.Client:
        """A client that is signed in to the server, for a job that sends something there. Its requests start
        with `/api/v1/`. Raises `ServerSignedOutError`. Close it after use."""
        ...


@runtime_checkable
class Desktop(Protocol):
    """What the desktop app asks for. Other modules need only `managed` and `servers`."""

    @property
    def managed(self) -> ManagedSettings: ...

    @property
    def servers(self) -> TeamServers: ...

    def open_update_file(self, address: str, name: str, start: int = 0) -> UpdateFile:
        """Ask the update address for one file, from the byte `start` on.

        Raises one of the errors above, or `EgressRefusedError` when the company or the offline mode
        forbids the connection.
        """
        ...

    def copy_for_backup(self) -> BackupCopy:
        """Copy the database with SQLite's own backup function. Jobs may go on.

        Raises `BackupNotReadyError`.
        """
        ...

    def training_at_work(self) -> Sequence[RunAtWork]:
        """The runs that have a worker now, at most one for each computer."""
        ...

    def pause_waiting_run(self, run_id: str) -> None:
        """Pause a run that has no worker yet. `Training.pause` refuses that. Raises the errors of
        `Compute.pause`."""
        ...

    def note_restored(self, made_at: datetime, app_version: str) -> None:
        """Write into the activity log of the open workspace that it came from a backup."""
        ...
