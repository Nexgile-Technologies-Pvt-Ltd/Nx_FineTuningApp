"""What the routes of `curation` share."""

from __future__ import annotations

from typing import Any, cast

from pydantic import Field

from nx_engine.contracts.curation import Curation
from nx_engine.core import jobs, registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from .service import CurationService


def service() -> CurationService:
    return cast(CurationService, registry.get(Curation))


def logs(*actions: str) -> dict[str, Any]:
    """Which entries a route leaves in the activity log. A test of `security` checks them."""
    return {"x-audit": list(actions)}


class CurationProject(ContractModel):
    """The project to work on."""

    project_id: str = Field(min_length=1)


class CurationRun(ContractModel):
    """A piece of slow work, such as checking all documents. It is a job of `/api/v1/core/jobs`.

    Pause it, go on with it or cancel it there, with the same ID.
    """

    id: Id
    project_id: str
    kind: str
    state: jobs.JobState
    done: int
    total: int
    result: dict[str, int]
    """Counts for the user, such as how many documents are on hold. Empty until it has ended well."""
    error: str | None
    error_next_step: str | None
    created_at: UtcDatetime
    finished_at: UtcDatetime | None


def run_info(job: jobs.Job) -> CurationRun:
    done = job.state is jobs.JobState.SUCCEEDED
    return CurationRun(
        id=job.id,
        project_id=job.project_id or "",
        kind=job.kind.removeprefix("curation."),
        state=job.state,
        done=job.done or 0,
        total=job.total or 0,
        result=job.result if done else {},
        error=job.reason,
        error_next_step=job.next_step,
        created_at=job.created_at,
        finished_at=job.finished_at,
    )
