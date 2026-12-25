"""Routes of the verdict and of the limits. The app adds `/api/v1/fit` in front."""

from __future__ import annotations

from typing import Annotated, cast

from fastapi import APIRouter
from pydantic import Field, StringConstraints

from nx_engine.contracts.fit import Fit, Outcome, RuleFinding, Verdict
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from ..service import FitService
from .facts import FitFacts, FitLimits, FitTaskAnswers
from .gather import FitHint
from .rules import FitScore
from .service import SavedVerdict

router = APIRouter()


def _fit() -> FitService:
    return cast(FitService, registry.get(Fit))


class FitRuleFinding(ContractModel):
    """One written rule and what it found."""

    rule: str
    title: str
    outcome: Outcome
    detail: str
    value: str | None
    limit: str | None
    points_to: Verdict | None = Field(description="The answer it asks for. Empty when it passed.")


class FitNextStep(ContractModel):
    text: str
    action: str = Field(description="A stable name, which the screen turns into a button.")


class FitVerdictView(ContractModel):
    """A saved answer. It never changes, and only a newer one can take its place."""

    id: Id
    line_id: Id
    verdict: Verdict
    is_no: bool
    decided_at: UtcDatetime
    rules_version: str
    headline: str
    decided_by: FitRuleFinding
    findings: list[FitRuleFinding]
    next_step: FitNextStep
    missing: list[str] = Field(description="For “not yet”: what would change the answer.")
    warnings: list[str]
    changed_since: list[str] = Field(description="Not empty: check again.")
    scores: list[FitScore]
    facts: FitFacts = Field(description="Everything that the answer rests on.")
    limits: FitLimits


class FitVerdictInput(ContractModel):
    line_id: Id
    answers: FitTaskAnswers


class FitQuestions(ContractModel):
    """What the form starts with: the last answers, and what the data says about them."""

    answers: FitTaskAnswers
    hints: list[FitHint]
    limits: FitLimits


@router.get("/verdicts/questions")
def get_questions(line_id: Id) -> FitQuestions:
    """Return the answers of the last time, and hints from the examples."""
    found = _fit().verdict_service.questions(line_id)
    return FitQuestions(answers=found.answers, hints=found.hints, limits=found.limits)


@router.get("/verdicts")
def list_verdicts(line_id: Id) -> list[FitVerdictView]:
    """Return every answer of a line, the newest first."""
    return [_view(one) for one in _fit().verdict_service.of_line(line_id)]


@router.post(
    "/verdicts",
    status_code=201,
    openapi_extra={"x-audit": ["fit.verdict_decided", "fit.override_closed"]},
)
def decide_verdict(body: FitVerdictInput) -> FitVerdictView:
    """Apply the written rules to what is known now, and save the answer."""
    return _view(_fit().verdict_service.decide(body.line_id, body.answers))


@router.get("/verdicts/{verdict_id}")
def get_verdict(verdict_id: Id) -> FitVerdictView:
    """Return one answer."""
    return _view(_fit().verdict_service.get(verdict_id))


class FitLimitsInput(ContractModel):
    project_id: Id
    limits: FitLimits
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2_000)]


@router.get("/limits")
def get_limits(project_id: Id) -> FitLimits:
    """Return the limits that the rules use in a project."""
    return _fit().verdict_service.limits(project_id)


@router.post("/limits", openapi_extra={"x-audit": ["fit.limits_changed"]})
def set_limits(body: FitLimitsInput) -> FitLimits:
    """Change the limits of a project. Saved answers stay as they are."""
    return _fit().verdict_service.set_limits(body.project_id, body.limits, body.reason)


def _view(saved: SavedVerdict) -> FitVerdictView:
    found = saved.verdict
    return FitVerdictView(
        id=found.id,
        line_id=found.line_id,
        verdict=found.verdict,
        is_no=found.is_no,
        decided_at=found.decided_at,
        rules_version=found.rules_version,
        headline=found.headline,
        decided_by=_finding(found.decided_by),
        findings=[_finding(one) for one in found.findings],
        next_step=FitNextStep(text=found.next_step.text, action=found.next_step.action),
        missing=list(found.missing),
        warnings=list(found.warnings),
        changed_since=list(found.changed_since),
        scores=list(saved.scores),
        facts=saved.facts,
        limits=saved.limits,
    )


def _finding(one: RuleFinding) -> FitRuleFinding:
    return FitRuleFinding(
        rule=one.rule,
        title=one.title,
        outcome=one.outcome,
        detail=one.detail,
        value=one.value,
        limit=one.limit,
        points_to=one.points_to,
    )
