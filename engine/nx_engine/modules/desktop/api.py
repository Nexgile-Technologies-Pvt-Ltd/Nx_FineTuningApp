"""Routes of `desktop`. The app adds `/api/v1/desktop` in front of each path."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Self

import anyio
from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import Field, SecretStr, StringConstraints
from starlette.types import Receive, Scope, Send

from nx_engine.contracts.desktop import (
    Desktop,
    ServerAnswer,
    ServerFound,
    ServerRequest,
    ServerSignIn,
    TeamServer,
    TeamServers,
)
from nx_engine.contracts.security import Secret
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.desktop.service import can_back_up

router = APIRouter()


@router.get(
    "/updates/file",
    response_class=StreamingResponse,
    openapi_extra={
        "x-right": "desktop_only",
        "x-internal": "The app checks what comes and installs it.",
    },
)
def get_update_file(
    address: Annotated[str, Query(max_length=2000)],
    name: Annotated[str, Query(max_length=300)],
    start: Annotated[int, Query(ge=0)] = 0,
) -> StreamingResponse:
    """Pass on one file from the update address. 206 says that it begins at `start`."""
    file = registry.get(Desktop).open_update_file(address, name, start)
    return StreamingResponse(
        file.chunks,
        status_code=206 if file.start else 200,
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )


class RunAtWorkView(ContractModel):
    run_id: Id
    step: int | None
    total_steps: int | None
    seconds: float | None
    seconds_left: float | None


class TrainingAtWork(ContractModel):
    runs: list[RunAtWorkView]


@router.get("/training-at-work", openapi_extra={"x-right": "desktop_only"})
def get_training_at_work() -> TrainingAtWork:
    """List the training runs that have a worker now, on this computer and on servers, and how far they
    are. The app starts from them when it looks for the work that is still open."""
    found = registry.get(Desktop).training_at_work()
    return TrainingAtWork(runs=[RunAtWorkView(**asdict(run)) for run in found])


@router.post(
    "/training-waiting/{run_id}/pause",
    status_code=204,
    openapi_extra={
        "x-right": "desktop_only",
        "x-audit": "`compute` records `compute.run_paused`.",
    },
)
def pause_waiting_run(run_id: Id) -> None:
    """Pause a run that waits for the GPU. When the user pauses everything and quits, it would
    otherwise start as soon as the run before it has stopped."""
    registry.get(Desktop).pause_waiting_run(run_id)


class BackupReady(ContractModel):
    ready: bool


@router.get("/backup-ready", openapi_extra={"x-right": "desktop_only"})
def get_backup_ready() -> BackupReady:
    """Say whether this version can make a backup. The app shows no backups without it."""
    return BackupReady(ready=can_back_up())


class BackupCopyInfo(ContractModel):
    """For the main process of the app alone, which never passes it on to a window."""

    folder: str
    name: str
    created_at: UtcDatetime
    database: str
    made_at: UtcDatetime
    recovery_key: str
    """Opens the copy on another computer. It goes into the encrypted file and nowhere else."""
    key_file: str
    own_key_file: str


@router.post(
    "/backup-copy",
    openapi_extra={"x-right": "desktop_only", "x-audit": ["desktop.backup_started"]},
)
def copy_for_backup() -> BackupCopyInfo:
    """Copy the database of the open workspace, also while jobs work. The app removes the copy."""
    copy = registry.get(Desktop).copy_for_backup()
    return BackupCopyInfo(
        folder=str(copy.folder),
        name=copy.name,
        created_at=copy.created_at,
        database=str(copy.database),
        made_at=copy.made_at,
        recovery_key=copy.recovery_key.reveal(),
        key_file=copy.key_file,
        own_key_file=copy.own_key_file,
    )


class RestoredFrom(ContractModel):
    made_at: UtcDatetime
    app: Annotated[str, StringConstraints(pattern=r"^[\w.+-]{1,40}$")]


@router.post(
    "/backup-restored",
    status_code=204,
    openapi_extra={"x-right": "desktop_only", "x-audit": ["desktop.backup_restored"]},
)
def note_restored(body: RestoredFrom) -> None:
    """The app has restored a backup as the workspace that is open now."""
    registry.get(Desktop).note_restored(body.made_at, body.app)


# -- team servers ----------------------------------------------------------------------------------------- #


class AddressText(ContractModel):
    address: Annotated[str, StringConstraints(min_length=1, max_length=2000)]
    internal: bool = False
    """The user knows that this address is inside the own network."""


class NewTeamServer(AddressText):
    name: Annotated[str, StringConstraints(max_length=200)] = ""
    """Without one, the server is called like its address."""


class LoginChoiceView(ContractModel):
    id: str
    name: str


class ServerFoundView(ContractModel):
    address: str
    version: str
    sign_in: ServerSignIn
    logins: list[LoginChoiceView]
    needs_setup: bool

    @classmethod
    def of(cls, found: ServerFound) -> Self:
        return cls.model_validate(asdict(found))


class TeamServerView(ContractModel):
    id: Id
    name: str
    address: str
    version: str
    sign_in: ServerSignIn
    is_signed_in: bool
    person: str | None
    person_id: str | None
    ends_at: UtcDatetime | None
    is_managed: bool

    @classmethod
    def of(cls, server: TeamServer) -> Self:
        return cls.model_validate(asdict(server))


class TeamServerList(ContractModel):
    items: list[TeamServerView]


SERVERS = "/team-servers"
_FOR_THE_APP = {
    "x-right": "desktop_only",
    "x-internal": "The screens reach a team server through the app.",
}


def _servers() -> TeamServers:
    return registry.get(Desktop).servers


@router.get(SERVERS, openapi_extra=_FOR_THE_APP)
def list_team_servers() -> TeamServerList:
    """The team servers that the user has added to the open workspace."""
    return TeamServerList(items=[TeamServerView.of(it) for it in _servers().all()])


@router.post(
    f"{SERVERS}/look",
    openapi_extra={
        **_FOR_THE_APP,
        "x-audit": "`security` records the permission for the address.",
    },
)
def look_at_team_server(body: AddressText) -> ServerFoundView:
    """Check the certificate and the version of a server, and ask how people sign in there."""
    return ServerFoundView.of(_servers().look(body.address, internal=body.internal))


@router.post(
    SERVERS,
    status_code=201,
    openapi_extra={**_FOR_THE_APP, "x-audit": ["desktop.server_added"]},
)
def add_team_server(body: NewTeamServer) -> TeamServerView:
    return TeamServerView.of(_servers().add(body.address, body.name, internal=body.internal))


ONE = f"{SERVERS}/{{server_id}}"


@router.delete(
    ONE,
    status_code=204,
    openapi_extra={**_FOR_THE_APP, "x-audit": ["desktop.server_removed"]},
)
def remove_team_server(server_id: Id) -> None:
    """Sign out, remove the stored copies, and forget the server."""
    _servers().remove(server_id)


@router.get(f"{ONE}/logins", openapi_extra=_FOR_THE_APP)
def get_team_server_logins(server_id: Id) -> ServerFoundView:
    """Ask the server for its version, and how people can sign in now."""
    return ServerFoundView.of(_servers().logins(server_id))


class SignInStart(ContractModel):
    login_id: Annotated[str, StringConstraints(max_length=64)]
    port: Annotated[int, Field(ge=1024, le=65535)] | None = None
    """Where the app waits for the browser. Without it, the browser shows a code to copy."""
    session_only: bool = False


class SignInBegunView(ContractModel):
    url: str
    state: str


@router.post(
    f"{ONE}/sign-in",
    openapi_extra={
        **_FOR_THE_APP,
        "x-audit": "Nothing is kept until the sign-in is finished.",
    },
)
def begin_team_sign_in(server_id: Id, body: SignInStart) -> SignInBegunView:
    """Prepare a sign-in. The app opens the address in the browser of the user."""
    begun = _servers().begin_sign_in(
        server_id, body.login_id, port=body.port, session_only=body.session_only
    )
    return SignInBegunView(url=begun.url, state=begun.state)


class SignInAnswer(ContractModel):
    code: Annotated[SecretStr, Field(min_length=1, max_length=500)]
    state: Annotated[str, StringConstraints(max_length=300)] | None = None
    """Empty for a code that the user has copied."""


@router.post(
    f"{ONE}/sign-in/finish",
    openapi_extra={**_FOR_THE_APP, "x-audit": ["desktop.server_signed_in"]},
)
def finish_team_sign_in(server_id: Id, body: SignInAnswer) -> TeamServerView:
    done = _servers().finish_sign_in(server_id, body.code.get_secret_value(), body.state)
    return TeamServerView.of(done)


class EmergencyEntry(ContractModel):
    code: Annotated[SecretStr, Field(min_length=1, max_length=100)]
    name: Annotated[str, StringConstraints(min_length=2, max_length=100)]
    why: Annotated[str, StringConstraints(min_length=10, max_length=250)]


@router.post(
    f"{ONE}/emergency",
    openapi_extra={**_FOR_THE_APP, "x-audit": ["desktop.server_signed_in"]},
)
def enter_team_server_in_emergency(server_id: Id, body: EmergencyEntry) -> TeamServerView:
    """For somebody with an emergency code, when the login service does not work."""
    code = Secret(body.code.get_secret_value())
    done = _servers().enter_in_emergency(server_id, code, name=body.name, why=body.why)
    return TeamServerView.of(done)


class ServerKey(ContractModel):
    key: Annotated[SecretStr, Field(min_length=1, max_length=4000)]
    session_only: bool = False


@router.post(
    f"{ONE}/key",
    openapi_extra={**_FOR_THE_APP, "x-audit": ["desktop.server_signed_in"]},
)
def give_team_server_key(server_id: Id, body: ServerKey) -> TeamServerView:
    """For a server that has one key for all, and for the code of the first setup."""
    key = Secret(body.key.get_secret_value())
    return TeamServerView.of(_servers().give_key(server_id, key, session_only=body.session_only))


class SignedOut(ContractModel):
    ended_there: bool
    """False when the server did not answer. The session there then goes on until its end."""


@router.post(
    f"{ONE}/sign-out",
    openapi_extra={**_FOR_THE_APP, "x-audit": ["desktop.server_signed_out"]},
)
def sign_out_of_team_server(server_id: Id) -> SignedOut:
    """Remove the sign-in and the stored copies from this computer."""
    return SignedOut(ended_there=_servers().sign_out(server_id))


class _Passed(StreamingResponse):
    """Closes the connection to the server, also when the app has gone before the answer began."""

    def __init__(self, answer: ServerAnswer) -> None:
        super().__init__(answer.body, status_code=answer.status, headers=dict(answer.headers))
        self._close = answer.close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                await self._close()


async def _pass_on(server_id: str, request: Request) -> Response:
    raw: bytes = request.scope.get("raw_path") or request.url.path.encode()
    path = raw.decode("ascii").partition(f"{server_id}/api/v1/")[2]
    has_body = "content-length" in request.headers or "transfer-encoding" in request.headers
    asked = ServerRequest(
        method=request.method,
        path=f"/api/v1/{path}",
        query=request.url.query,
        headers=dict(request.headers),
        body=request.stream() if has_body else None,
    )
    return _Passed(await _servers().pass_on(server_id, asked))


_ON_SERVER = {
    **_FOR_THE_APP,
    "x-audit": "The team server notes what happens there, in the name of the person.",
}
PASSED = f"{ONE}/api/v1/{{path:path}}"


@router.get(PASSED, response_class=StreamingResponse, openapi_extra=_FOR_THE_APP)
async def get_from_team_server(server_id: Id, path: str, request: Request) -> Response:
    """Pass a request of a screen on to a team server. Without a network, a page that was read before comes
    from its stored copy, and the header `x-nx-copy-of` says from when it is."""
    return await _pass_on(server_id, request)


@router.post(PASSED, response_class=StreamingResponse, openapi_extra=_ON_SERVER)
async def post_to_team_server(server_id: Id, path: str, request: Request) -> Response:
    return await _pass_on(server_id, request)


@router.put(PASSED, response_class=StreamingResponse, openapi_extra=_ON_SERVER)
async def put_to_team_server(server_id: Id, path: str, request: Request) -> Response:
    return await _pass_on(server_id, request)


@router.patch(PASSED, response_class=StreamingResponse, openapi_extra=_ON_SERVER)
async def patch_on_team_server(server_id: Id, path: str, request: Request) -> Response:
    return await _pass_on(server_id, request)


@router.delete(PASSED, response_class=StreamingResponse, openapi_extra=_ON_SERVER)
async def delete_on_team_server(server_id: Id, path: str, request: Request) -> Response:
    return await _pass_on(server_id, request)
