"""Routes for smaller builds of a version (SRV-8). `api.py` includes them."""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import Health, Registry, VersionStatus
from nx_engine.contracts.serving import Engine
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.serving import build_job
from nx_engine.modules.serving.builds import Choice, form_with
from nx_engine.modules.serving.forms import Known
from nx_engine.modules.serving.service import service

router = APIRouter()


class VersionSpeed(ContractModel):
    tokens_per_second: float = Field(description="Of one answer at a time.")
    device: str
    measured_at: UtcDatetime


class FormOfVersion(ContractModel):
    """One form in which a version can run: as it is, or as a smaller build."""

    server: Engine
    bits: int = Field(description="16, 8 or 4.")
    method: str = Field(description="How the weights were made, for example `GGUF Q4_K_M`.")
    version_id: str | None = Field(None, description="Null: this build was not made yet.")
    name: str | None = None
    status: VersionStatus | None = None
    is_released: bool = Field(False, description="It passed its tests, and somebody released it.")
    is_original: bool
    memory_bytes: int = Field(description="Calculated, with the context of the requests.")
    speed: VersionSpeed | None = None
    tested_on: str | None = Field(None, description="The device of its last test here.")
    job_id: str | None = Field(None, description="The job that makes this build now.")
    blocked_reason: str | None = Field(None, description="Why this computer cannot make it.")
    next_step: str | None = None


class VersionBuilds(ContractModel):
    """A version with every form in which it can run here."""

    version_id: str
    name: str
    line_id: Id
    line_name: str
    project_id: Id
    is_damaged: bool = Field(description="Then no build can be made from it.")
    was_loaded: bool = Field(description="Before its first load, its own form is a forecast.")
    has_tests: bool = Field(description="A build can repeat the tests of this version.")
    forms: list[FormOfVersion] = Field(description="The most exact first.")


class NewBuild(ContractModel):
    server: Engine
    bits: int
    with_tests: bool = Field(True, description="Start the tests of the original with it.")


class BuildJob(ContractModel):
    job_id: Id


@router.get("/versions/{version_id}/builds", openapi_extra={"x-right": "look"})
def list_builds(version_id: Id) -> VersionBuilds:
    """Return the forms in which a version can run, with the builds that were made. For a build
    it returns those of its original."""
    found = service().builds.choices(version_id)
    original = found.original
    line = registry.get(Projects).get_line(original.line_id)
    running = build_job.at_work(original.id)
    return VersionBuilds(
        version_id=original.id,
        name=original.name,
        line_id=line.id,
        line_name=line.name,
        project_id=original.project_id,
        is_damaged=original.health is not Health.OK,
        was_loaded=found.known is not None,
        has_tests=found.has_tests,
        forms=[
            _form(
                choice,
                found.known if choice.is_original else choice.made,
                original.id,
                running.get(choice.form),
            )
            for choice in found.choices
        ],
    )


@router.post(
    "/versions/{version_id}/builds",
    status_code=202,
    openapi_extra={
        "x-right": "build",
        "x-audit": ["serving.build_made"],
    },
)
def make_build(version_id: Id, body: NewBuild) -> BuildJob:
    """Start a job that makes a build of a version, and registers it as a new version. It
    cannot serve before it has passed its own tests and has its own release."""
    form = form_with(body.server.value, body.bits)
    original = service().builds.original_of(version_id)
    if job_id := build_job.at_work(original.id).get(form):
        return BuildJob(job_id=job_id)  # Asked twice, for example with a double click.
    return BuildJob(job_id=service().builds.make(version_id, form, with_tests=body.with_tests))


def _form(
    choice: Choice, known: Known | None, original_id: str, job_id: str | None
) -> FormOfVersion:
    version_id = original_id if choice.is_original else known.version_id if known else None
    versions = registry.get(Registry)
    version = versions.get(version_id) if version_id else None
    speed = known.speed if known else None
    return FormOfVersion(
        server=choice.form.engine,
        bits=choice.form.bits,
        method=choice.form.method,
        version_id=version_id,
        name=version.name if version else None,
        status=version.status if version else None,
        is_released=version is not None and versions.can_serve(version.id).allowed,
        is_original=choice.is_original,
        memory_bytes=choice.memory_bytes,
        speed=VersionSpeed(
            tokens_per_second=speed.tokens_per_second,
            device=speed.device,
            measured_at=speed.measured_at,
        )
        if speed
        else None,
        tested_on=known.tested_on if known else None,
        job_id=job_id,
        blocked_reason=choice.blocked,
        next_step=choice.next_step,
    )
