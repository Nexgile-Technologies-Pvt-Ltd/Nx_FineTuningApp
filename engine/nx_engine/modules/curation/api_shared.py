"""What the routes of `curation` share."""

from __future__ import annotations

from typing import Any, cast

from pydantic import Field

from nx_engine.contracts.curation import Curation
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from .models import RunRow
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
    """A piece of slow work, such as checking all documents."""

    id: Id
    project_id: str
    kind: str
    state: str
    """`running`, `succeeded`, `failed` or `cancelled`."""
    done: int
    total: int
    result: dict[str, int]
    error: str | None
    error_next_step: str | None
    started_at: UtcDatetime
    finished_at: UtcDatetime | None


def run_info(row: RunRow) -> CurationRun:
    return CurationRun(
        id=row.id,
        project_id=row.project_id,
        kind=row.kind,
        state=row.state,
        done=row.done,
        total=row.total,
        result=row.result,
        error=row.error,
        error_next_step=row.error_next_step,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )
