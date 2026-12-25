"""Routes of `compute`. The app adds `/api/v1/compute` in front of each path."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.compute import PackKind, PackStatus, ProbeReport
from nx_engine.core.types import ContractModel
from nx_engine.modules.compute.service import service

router = APIRouter()


# --- this computer ---


@router.get("/probe")
def get_probe() -> ProbeReport:
    """Return the last check of this computer. The first call makes one."""
    return service().probe()


@router.post("/probe")
def check_again() -> ProbeReport:
    """Check this computer again. It takes 10 seconds at most and needs no network."""
    return service().probe(refresh=True)


class GpuChoice(ContractModel):
    """Which GPU to use."""

    gpu_id: str | None = Field(max_length=200, description="Empty means the strongest one.")


@router.put("/probe/gpu")
def choose_gpu(body: GpuChoice) -> ProbeReport:
    """Use this GPU for training and chat from now on."""
    return service().choose_gpu(body.gpu_id)


class SupportCopy(ContractModel):
    """A file to send to support."""

    file_name: str
    content: str = Field(description="JSON, without user names, folders or device numbers.")


@router.get("/probe/support-copy")
def get_support_copy() -> SupportCopy:
    """Return the last check as a file for support."""
    return SupportCopy(file_name="computer-check.json", content=service().support_copy())


# --- add-on packs ---


class PackList(ContractModel):
    """Every kind of pack, installed or not."""

    items: list[PackStatus]


class PackFile(ContractModel):
    """A pack that was loaded on another computer."""

    path: Path = Field(description="Where the `.nxpack` file is on this computer.")


@router.get("/packs")
def list_packs() -> PackList:
    """List the add-on packs with their state."""
    return PackList(items=list(service().packs()))


@router.post("/packs/{kind}/install", status_code=202)
def install_pack(kind: PackKind) -> PackStatus:
    """Load and install the newest version. It runs in the background."""
    return service().install_pack(kind)


@router.post("/packs/{kind}/install-from-file", status_code=202)
def install_pack_from_file(kind: PackKind, body: PackFile) -> PackStatus:
    """Install a pack from a file, without internet."""
    return service().install_pack(kind, from_file=body.path)


class NewPackFile(ContractModel):
    """Where to save a pack."""

    path: Path = Field(description="The new file on this computer. Its name ends in `.nxpack`.")


@router.post(
    "/packs/{kind}/save-to-file",
    status_code=202,
    openapi_extra={"x-audit": ["compute.pack_saved"]},
)
def save_pack_to_file(kind: PackKind, body: NewPackFile) -> PackStatus:
    """Load a pack and save it as one file, for a computer without internet."""
    return service().save_pack(kind, body.path)


@router.post("/packs/{kind}/cancel")
def cancel_pack(kind: PackKind) -> PackStatus:
    """Stop an installation. What was loaded is kept."""
    return service().cancel_pack(kind)


@router.post("/packs/{kind}/versions/{version}/repair", status_code=202)
def repair_pack(kind: PackKind, version: str) -> PackStatus:
    """Bring back files that are missing or changed."""
    return service().repair_pack(kind, version)


@router.delete("/packs/{kind}/versions/{version}")
def remove_pack(kind: PackKind, version: str) -> PackStatus:
    """Remove one version with every file."""
    return service().remove_pack(kind, version)
