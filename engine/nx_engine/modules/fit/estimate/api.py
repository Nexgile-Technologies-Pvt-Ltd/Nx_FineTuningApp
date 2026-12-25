"""Routes of the estimates. The app adds `/api/v1/fit/estimates` in front of each path."""

from __future__ import annotations

from typing import cast

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.fit import Fit
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page
from nx_engine.core.web import PageQuery

from ..rivals.result import FitRivals
from ..service import FitService
from .inputs import FitEstimateInputs
from .result import FitEstimate

router = APIRouter()


def _fit() -> FitService:
    return cast(FitService, registry.get(Fit))


class FitEstimateProposal(ContractModel):
    """First values for a new estimate, and where they come from."""

    inputs: FitEstimateInputs
    notes: list[str]
    tasks: list[str] = Field(description="The tasks in the imported token use, to choose from.")


class FitEstimateRequest(ContractModel):
    line_id: Id
    inputs: FitEstimateInputs


@router.get("/proposal")
def propose_estimate(line_id: Id, task: str | None = None) -> FitEstimateProposal:
    """Return first values from the token use, the price book and the dataset of a line."""
    found = _fit().estimates.propose(line_id, task)
    return FitEstimateProposal(
        inputs=found.inputs, notes=list(found.notes), tasks=list(found.tasks)
    )


@router.post("/preview", openapi_extra={"x-audit": "It works out numbers and saves nothing."})
def preview_estimate(body: FitEstimateRequest) -> FitEstimate:
    """Work out an estimate without saving it."""
    return _fit().estimates.preview(body.line_id, body.inputs)


@router.post("/rivals", openapi_extra={"x-audit": "It works out numbers and saves nothing."})
def compare_with_rivals(body: FitEstimateRequest) -> FitRivals:
    """Return the volume from which own GPUs cost no more than each model that passes the test."""
    return _fit().rivals.compare(body.line_id, body.inputs)


@router.post(
    "",
    status_code=201,
    openapi_extra={"x-audit": ["fit.estimate_saved", "fit.override_closed"]},
)
def save_estimate(body: FitEstimateRequest) -> FitEstimate:
    """Save an estimate. The next answer of the fit check uses it, and a run needs its saving."""
    saved = _fit().estimates.save(body.line_id, body.inputs)
    _fit().close_outdated(body.line_id)
    return saved


@router.get("")
def list_estimates(line_id: Id, page: PageQuery) -> Page[FitEstimate]:
    """Return the estimates of a line, the newest first."""
    found, cursor = _fit().estimates.page(line_id, page.cursor, page.limit)
    return Page(items=list(found), next_cursor=cursor)


@router.get("/{estimate_id}")
def get_estimate(estimate_id: Id) -> FitEstimate:
    """Return one estimate, and what changed since it was saved."""
    return _fit().estimates.get(estimate_id)
