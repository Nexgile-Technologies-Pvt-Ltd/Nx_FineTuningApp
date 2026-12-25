"""Routes for the user's own GPU servers. Only the app on one computer has them: the team
server trains on the GPUs of its cluster."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.compute import Machine, PackProgress
from nx_engine.core.types import ContractModel
from nx_engine.modules.compute.servers.saved import (
    FOLDER,
    Item,
    NewServer,
    Server,
    Servers,
    ServerState,
)
from nx_engine.modules.compute.service import service

router = APIRouter()

DESKTOP = {"x-right": "desktop_only"}
Text = Annotated[str, Field(max_length=300)]
Port = Annotated[int, Field(ge=1, le=65535)]


class GpuServerForm(ContractModel):
    """What the user fills in for a GPU server."""

    name: Text
    host: Text = Field(description="A name or an address, without `ssh://`.")
    port: Port = 22
    user: Text
    key_path: Annotated[str, Field(max_length=2000)] | None = Field(
        default=None,
        description="The file with the private key. Empty means the SSH agent of this computer.",
    )
    key_password: Annotated[str, Field(max_length=2000)] | None = Field(
        default=None, repr=False, description="Empty keeps the password that is saved."
    )
    session_only: bool = Field(
        default=False, description="Keep the password only until the app closes."
    )
    jump_host: Text | None = None
    jump_port: Port | None = None
    jump_user: Text | None = None
    folder: Annotated[str, Field(max_length=1000)] = Field(
        default=FOLDER, description="Where the app keeps its files on the server."
    )
    removes_runs: bool = Field(
        default=True, description="Remove the data and all files of a run when it has ended."
    )

    def to_new(self) -> NewServer:
        return NewServer(**self.model_dump())


class GpuServerKey(ContractModel):
    """A key that a server shows and that nobody has confirmed."""

    at: str = Field(description="The address of the server, or of the jump host.")
    kind: str
    fingerprint: str
    is_jump_host: bool


class GpuServerPack(ContractModel):
    """One version of the training software on a server."""

    version: str
    bytes: int
    damaged_files: int


class GpuServerCheck(ContractModel):
    """What the last check found."""

    machine: Machine
    container_program: str | None = Field(description="Docker or Podman, with its version.")
    can_use_containers: bool = Field(description="This user may start containers.")
    containers_with_gpu: bool = Field(description="The NVIDIA Container Toolkit is there.")
    notes: list[str]
    packs: list[GpuServerPack]


class GpuServer(ContractModel):
    """One GPU server with its state."""

    id: str
    name: str
    host: str
    port: int
    user: str
    key_path: str | None
    has_password: bool
    jump_host: str | None
    jump_port: int | None
    jump_user: str | None
    folder: str
    removes_runs: bool
    gpu_id: str | None = Field(description="Empty means one that is free.")
    state: ServerState
    key_to_confirm: GpuServerKey | None
    known_key: str | None = Field(description="The fingerprint of the confirmed key.")
    problem: str | None
    next_step: str | None
    checked_at: datetime | None
    check: GpuServerCheck | None
    installing: PackProgress | None
    install_problem: str | None
    install_next_step: str | None
    software_offered: str | None = Field(description="The version that the app would install.")
    software_hosts: list[str] = Field(description="Where this computer would load it from.")
    download_bytes: int | None = Field(description="What this computer still has to load for it.")
    runs: list[str] = Field(description="The names of the runs that need this server.")


class GpuServerList(ContractModel):
    """Every GPU server, by name."""

    items: list[GpuServer]


class KeyConfirmation(ContractModel):
    """The fingerprint that the user has compared."""

    fingerprint: Text


class GpuOfServer(ContractModel):
    """Which GPU of a server to use."""

    gpu_id: Text | None = Field(description="Empty means one that is free.")


class ServerFile(ContractModel):
    """One thing that the app keeps on a server."""

    path: str = Field(description="Below the folder of the app on the server.")
    kind: str = Field(description="`software`, `model` or `run`.")
    name: str
    bytes: int
    files: int
    in_use: bool = Field(description="A run that has not ended still needs it.")


class ServerFileList(ContractModel):
    """A listing of the server, made for this answer."""

    items: list[ServerFile]


class FileOfServer(ContractModel):
    """One entry of the listing."""

    path: Annotated[str, Field(max_length=1000)]


def _servers() -> Servers:
    return service().servers


def _shown(server: Server) -> GpuServer:
    check = None
    if server.checked:
        looked = server.checked.looked
        check = GpuServerCheck(
            machine=looked.machine,
            container_program=looked.containers.program,
            can_use_containers=looked.containers.can_use,
            containers_with_gpu=looked.containers.with_gpu,
            notes=list(looked.notes),
            packs=[
                GpuServerPack(
                    version=pack.version, bytes=pack.bytes, damaged_files=pack.damaged_files
                )
                for pack in server.checked.packs
            ],
        )
    key = server.key
    return GpuServer(
        id=server.id,
        name=server.name,
        host=server.host,
        port=server.port,
        user=server.user,
        key_path=server.key_path,
        has_password=server.has_password,
        jump_host=server.jump_host,
        jump_port=server.jump_port,
        jump_user=server.jump_user,
        folder=server.folder,
        removes_runs=server.removes_runs,
        gpu_id=server.gpu_id,
        state=server.state,
        key_to_confirm=GpuServerKey(
            at=key.at, kind=key.kind, fingerprint=key.fingerprint, is_jump_host=key.is_jump_host
        )
        if key
        else None,
        known_key=server.known_key,
        problem=server.problem,
        next_step=server.next_step,
        checked_at=server.checked_at,
        check=check,
        installing=server.installing,
        install_problem=server.install_problem,
        install_next_step=server.install_next_step,
        software_offered=server.software_offered,
        software_hosts=list(server.software_hosts),
        download_bytes=server.download_bytes,
        runs=list(server.runs),
    )


def _listing(items: list[Item]) -> ServerFileList:
    return ServerFileList(
        items=[
            ServerFile(
                path=item.path,
                kind=item.kind,
                name=item.name,
                bytes=item.bytes,
                files=item.files,
                in_use=item.in_use,
            )
            for item in items
        ]
    )


@router.get("/servers", openapi_extra=DESKTOP)
def list_servers() -> GpuServerList:
    """List the GPU servers with the result of their last check."""
    return GpuServerList(items=[_shown(server) for server in _servers().all()])


@router.post(
    "/servers", status_code=201, openapi_extra={**DESKTOP, "x-audit": ["compute.server_added"]}
)
def add_server(body: GpuServerForm) -> GpuServer:
    """Add a GPU server. It is not reached before its first check."""
    return _shown(_servers().add(body.to_new()))


@router.get("/servers/{server_id}", openapi_extra=DESKTOP)
def get_server(server_id: str) -> GpuServer:
    """Return one GPU server with the result of its last check."""
    return _shown(_servers().get(server_id))


@router.put(
    "/servers/{server_id}", openapi_extra={**DESKTOP, "x-audit": ["compute.server_changed"]}
)
def change_server(server_id: str, body: GpuServerForm) -> GpuServer:
    """Change the settings. Another address needs a new check, and its key a new yes."""
    return _shown(_servers().change(server_id, body.to_new()))


@router.delete(
    "/servers/{server_id}",
    status_code=204,
    openapi_extra={**DESKTOP, "x-audit": ["compute.server_removed"]},
)
def remove_server(
    server_id: str,
    also_there: Annotated[
        bool, Query(description="First remove everything of the app from the server.")
    ] = False,
    anyway: Annotated[
        bool, Query(description="Also when files of ended runs are still there.")
    ] = False,
) -> None:
    """Forget a GPU server. This is refused while a run needs it."""
    _servers().remove(server_id, also_there=also_there, anyway=anyway)


@router.post(
    "/servers/{server_id}/check",
    openapi_extra={**DESKTOP, "x-audit": "Changes nothing on the server: it only looks."},
)
def check_server(server_id: str) -> GpuServer:
    """Connect to the server and look at its GPU, disk, driver and container support. The
    answer names the problem when that does not work."""
    return _shown(_servers().check(server_id))


@router.post(
    "/servers/{server_id}/confirm-key",
    openapi_extra={**DESKTOP, "x-audit": ["compute.server_key_confirmed"]},
)
def confirm_server_key(server_id: str, body: KeyConfirmation) -> GpuServer:
    """Trust the key that the server has shown, then check the server."""
    return _shown(_servers().confirm_key(server_id, body.fingerprint))


@router.put(
    "/servers/{server_id}/gpu",
    openapi_extra={**DESKTOP, "x-audit": ["compute.server_gpu_chosen"]},
)
def choose_server_gpu(server_id: str, body: GpuOfServer) -> GpuServer:
    """Use this GPU of the server for runs."""
    return _shown(_servers().choose_gpu(server_id, body.gpu_id))


@router.post(
    "/servers/{server_id}/software",
    status_code=202,
    openapi_extra={**DESKTOP, "x-audit": ["compute.server_software_installed"]},
)
def install_server_software(server_id: str) -> GpuServer:
    """Load the training software here and send it to the server, in the background."""
    return _shown(_servers().install(server_id))


@router.post(
    "/servers/{server_id}/software/cancel",
    openapi_extra={**DESKTOP, "x-audit": ["compute.server_software_installed"]},
)
def cancel_server_software(server_id: str) -> GpuServer:
    """Stop the installation. What was loaded is kept."""
    return _shown(_servers().cancel_install(server_id))


@router.get("/servers/{server_id}/files", openapi_extra=DESKTOP)
def list_server_files(server_id: str) -> ServerFileList:
    """List what the app keeps on the server now: software, models and runs."""
    return _listing(_servers().contents(server_id))


@router.post(
    "/servers/{server_id}/files/remove",
    openapi_extra={**DESKTOP, "x-audit": ["compute.server_file_removed"]},
)
def remove_server_file(server_id: str, body: FileOfServer) -> ServerFileList:
    """Remove one entry of the listing from the server, and list again."""
    return _listing(_servers().remove_item(server_id, body.path))
