"""Routes for the test cases that rest on changed documents (MON-7)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter
from pydantic import Field

from nx_engine.contracts.monitoring import CaseDecision, CaseSuggestion, CaseWatch
from nx_engine.contracts.projects import ModelLine
from nx_engine.contracts.security import Actor, Security
from nx_engine.core import registry as modules
from nx_engine.core.types import ContractModel, Id
from nx_engine.modules.monitoring.cases import TestCases
from nx_engine.modules.monitoring.service import the_service

router = APIRouter()

MAX_TEXT = 100_000
MAX_REASON = 2000


def _who() -> Actor:
    return modules.get(Security).identity.current()


def _book() -> TestCases:
    return the_service().test_case_book


def _line(line_id: str) -> ModelLine:
    return the_service().line(line_id)


class CaseSuggestionList(ContractModel):
    watch: CaseWatch
    items: list[CaseSuggestion]


class ChangedTestSet(ContractModel):
    id: str
    name: str
    version: int


@router.get("/lines/{line_id}/test-cases/watch", openapi_extra={"x-right": "look"})
def get_case_watch(line_id: Id) -> CaseWatch:
    """Return how many test cases of a model line rest on documents that changed since."""
    return the_service().test_cases(line_id)


@router.get("/lines/{line_id}/test-cases", openapi_extra={"x-right": "read_content"})
def list_case_suggestions(line_id: Id) -> CaseSuggestionList:
    """List the suggestions, those that need a decision first. Blind cases are only counted."""
    line = _line(line_id)
    return CaseSuggestionList(watch=_book().watch(line.id), items=_book().suggestions(line.id))


@router.post(
    "/lines/{line_id}/test-cases/look",
    openapi_extra={"x-right": "review", "x-audit": ["monitoring.test_cases_compared"]},
)
def compare_test_cases(line_id: Id) -> CaseWatch:
    """Compare the test cases with the documents now. No case changes."""
    return _book().look(_line(line_id), again=True)


class CaseDecisionRequest(ContractModel):
    decision: CaseDecision
    question: str = Field(default="", max_length=MAX_TEXT)
    """For `take`: the question as it goes into the test set."""
    reference: str = Field(default="", max_length=MAX_TEXT)
    reason: str = Field(default="", max_length=MAX_REASON)


@router.post(
    "/test-cases/{suggestion_id}/decision",
    openapi_extra={"x-right": "set_rules", "x-audit": ["monitoring.test_case_decided"]},
)
def decide_case(suggestion_id: Id, body: CaseDecisionRequest) -> CaseSuggestion:
    """Decide about one suggestion. The test set changes when the decisions are put into it."""
    return _book().decide(
        suggestion_id,
        body.decision,
        question=body.question,
        reference=body.reference,
        reason=body.reason,
        actor=_who(),
    )


@router.post(
    "/test-cases/{suggestion_id}/decide-again",
    openapi_extra={"x-right": "set_rules", "x-audit": ["monitoring.test_case_decision_undone"]},
)
def decide_case_again(suggestion_id: Id) -> CaseSuggestion:
    """Take a decision back that is not in the test set yet."""
    return _book().decide_again(suggestion_id, actor=_who())


class ApplyCasesRequest(ContractModel):
    reason: str = Field(default="", max_length=MAX_REASON)
    """Left out, it names the documents that changed."""


@router.post(
    "/lines/{line_id}/test-cases/apply",
    openapi_extra={"x-right": "set_rules", "x-audit": ["monitoring.test_cases_changed"]},
)
def apply_case_decisions(line_id: Id, body: ApplyCasesRequest) -> list[ChangedTestSet]:
    """Make a new version of the test set with all decisions, and take it into use."""
    made = _book().apply(_line(line_id), reason=body.reason, actor=_who())
    return [ChangedTestSet(id=it.id, name=it.name, version=it.version) for it in made]


class CaseDraftsRequest(ContractModel):
    model_id: str = Field(min_length=1, max_length=200)
    suggestion_ids: list[Id] = Field(min_length=1, max_length=500)


@router.post(
    "/lines/{line_id}/test-cases/drafts",
    status_code=202,
    openapi_extra={"x-right": "set_rules", "x-audit": ["monitoring.test_case_drafts_asked"]},
)
def ask_for_case_drafts(line_id: Id, body: CaseDraftsRequest) -> list[CaseSuggestion]:
    """Let a model write a question and an answer for these suggestions, one after the other."""
    return _book().ask_model(_line(line_id), body.suggestion_ids, body.model_id, actor=_who())


class OpenBlindCasesRequest(ContractModel):
    reason: Annotated[str, Field(min_length=1, max_length=MAX_REASON)]


class OpenedBlindCases(ContractModel):
    count: int


@router.post(
    "/lines/{line_id}/test-cases/open-blind",
    openapi_extra={"x-right": "read_blind_test", "x-audit": ["monitoring.blind_cases_opened"]},
)
def open_affected_blind_cases(line_id: Id, body: OpenBlindCasesRequest) -> OpenedBlindCases:
    """Open the blind cases that rest on a changed passage. They are not blind any more after
    that. All others stay hidden."""
    return OpenedBlindCases(
        count=_book().open_blind(_line(line_id), reason=body.reason, actor=_who())
    )
