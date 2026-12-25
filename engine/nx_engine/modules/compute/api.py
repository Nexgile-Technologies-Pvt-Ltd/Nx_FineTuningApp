"""Routes of `compute`. The app adds `/api/v1/compute` in front of each path."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.compute import PackKind, PackStatus, ProbeReport
from nx_engine.core.types import ContractModel
from nx_engine.modules.compute import cluster_api, server_api
from nx_engine.modules.compute.service import service

router = APIRouter()
router.include_router(server_api.router)
router.include_router(cluster_api.router)


# --- this computer ---


@router.get("/probe")
def get_probe() -> ProbeReport:
    """Return the last check of this computer. The first call makes one."""
    return service().probe()


@router.post("/probe", openapi_extra={"x-audit": "Changes nothing: it looks at this computer."})
def check_again() -> ProbeReport:
    """Check this computer again. It takes 10 seconds at most and needs no network."""
    return service().probe(refresh=True)


class GpuChoice(ContractModel):
    """Which GPU to use."""

    gpu_id: str | None = Field(max_length=200, description="Empty means the strongest one.")


@router.put("/probe/gpu", openapi_extra={"x-audit": ["compute.gpu_chosen"]})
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


@router.post(
    "/packs/{kind}/install", status_code=202, openapi_extra={"x-audit": ["compute.pack_installed"]}
)
def install_pack(kind: PackKind) -> PackStatus:
    """Load and install the newest version. It runs in the background."""
    return service().install_pack(kind)


@router.post(
    "/packs/{kind}/install-from-file",
    status_code=202,
    openapi_extra={"x-audit": ["compute.pack_installed"]},
)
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


@router.post("/packs/{kind}/cancel", openapi_extra={"x-audit": ["compute.pack_installed"]})
def cancel_pack(kind: PackKind) -> PackStatus:
    """Stop an installation. What was loaded is kept."""
    return service().cancel_pack(kind)


@router.post(
    "/packs/{kind}/versions/{version}/repair",
    status_code=202,
    openapi_extra={"x-audit": ["compute.pack_repaired"]},
)
def repair_pack(kind: PackKind, version: str) -> PackStatus:
    """Bring back files that are missing or changed."""
    return service().repair_pack(kind, version)


@router.delete(
    "/packs/{kind}/versions/{version}", openapi_extra={"x-audit": ["compute.pack_removed"]}
)
def remove_pack(kind: PackKind, version: str) -> PackStatus:
    """Remove one version with every file."""
    return service().remove_pack(kind, version)


# --- estimates and measurements ---


class PartComparison(ContractModel):
    """One part of the memory of a run."""

    name: str
    label: str
    formula: str = Field(description="With the numbers of this run filled in.")
    estimated_bytes: int
    measured_bytes: int | None = Field(description="Empty when it was not measured.")


class RunComparison(ContractModel):
    """The estimate for one run beside what was measured in it."""

    run_id: str
    created_at: datetime
    device: str = Field(description="The name of the GPU, or `processor`.")
    model_id: str
    method: str
    weight_bits: int
    parts: list[PartComparison]
    estimated_bytes: int
    measured_bytes: int | None = Field(description="Empty until the run has ended.")
    error: float | None = Field(description="0.1 means that the estimate was 10 % too high.")
    low_seconds: int | None
    high_seconds: int | None
    measured_seconds: float | None = Field(description="From the first step to the last one.")
    tokens_per_second: float | None


class ComparisonList(ContractModel):
    """The newest 100 runs."""

    items: list[RunComparison]


@router.get("/estimates")
def compare_estimates() -> ComparisonList:
    """Return the estimate of each run beside its measurement, newest first."""
    return ComparisonList(
        items=[
            RunComparison(
                run_id=one.run_id,
                created_at=one.created_at,
                device=one.device,
                model_id=one.model_id,
                method=one.method,
                weight_bits=one.weight_bits,
                parts=[
                    PartComparison(
                        name=part.name,
                        label=part.label,
                        formula=part.formula,
                        estimated_bytes=part.estimated_bytes,
                        measured_bytes=part.measured_bytes,
                    )
                    for part in one.parts
                ],
                estimated_bytes=one.estimated_bytes,
                measured_bytes=one.measured_bytes,
                error=one.error,
                low_seconds=one.low_seconds,
                high_seconds=one.high_seconds,
                measured_seconds=one.measured_seconds,
                tokens_per_second=one.tokens_per_second,
            )
            for one in service().comparisons()
        ]
    )
