"""What the routes of this module share."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import Depends
from pydantic import Field

from nx_engine.contracts import pricing
from nx_engine.contracts.router import Candidate, ModelKind
from nx_engine.core.types import ContractModel, Money
from nx_engine.modules.router.service import RouterService, current


def _started() -> RouterService:
    """The core starts the router with the workspace. If that failed, the screen tries it
    again. Starting twice does nothing."""
    service = current()
    service.start_if_used()
    return service


Service = Annotated[RouterService, Depends(_started)]


def logs(*actions: str) -> dict[str, list[str]]:
    """Which entries a route leaves in the activity log. A test of `security` checks it."""
    return {"x-audit": list(actions)}


class CandidateView(ContractModel):
    target_id: str
    name: str
    kind: ModelKind
    verdict: Literal["chosen", "not_needed", "refused", "failed"]
    reason_code: str
    reason: str
    evaluation_id: str | None = Field(description="The test run that this model passed.")
    estimated_cost: Money | None = Field(description="For this request. None: not known.")


def candidate_view(candidate: Candidate) -> CandidateView:
    return CandidateView(
        target_id=candidate.target_id,
        name=candidate.target_name,
        kind=candidate.kind,
        verdict=candidate.verdict.value,
        reason_code=candidate.reason_code,
        reason=candidate.reason,
        evaluation_id=candidate.evidence.evaluation_id if candidate.evidence else None,
        estimated_cost=money_view(candidate.estimated_cost),
    )


def money_view(amount: pricing.Money | None) -> Money | None:
    """Rounded to one millionth of the currency, for the screen only."""
    if amount is None:
        return None
    micros = amount.micros + (2 * amount.picos >= pricing.PICOS_PER_MICRO)
    return Money(amount_micros=micros, currency=amount.currency)
