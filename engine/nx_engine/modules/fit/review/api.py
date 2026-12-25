"""Routes of the check whether an answer was right. The app adds `/api/v1/fit` in front."""

from __future__ import annotations

from typing import cast

from fastapi import APIRouter

from nx_engine.contracts.fit import Fit
from nx_engine.core import registry
from nx_engine.core.types import Id

from ..service import FitService
from .service import FitReviewDetails, FitReviewReport

router = APIRouter()


def _fit() -> FitService:
    return cast(FitService, registry.get(Fit))


@router.get("/reviews", openapi_extra={"x-right": "look"})
def get_review_report(project_id: Id) -> FitReviewReport:
    """Return how often the answers of a project were right, with the number of cases."""
    return _fit().reviews.of_project(project_id)


@router.get("/verdicts/{verdict_id}/review", openapi_extra={"x-right": "look"})
def get_verdict_review(verdict_id: Id) -> FitReviewDetails:
    """Return what an answer expected beside what was measured. It changes nothing."""
    return _fit().reviews.of_verdict(verdict_id)
