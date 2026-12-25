"""Routes for the guardrails of a live model. `api.py` includes them."""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.projects import Projects
from nx_engine.contracts.serving import EndpointState
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, UtcDatetime, utc_now
from nx_engine.modules.serving.figure_api import PeriodError, Speed
from nx_engine.modules.serving.figures import percentiles
from nx_engine.modules.serving.guard.asking import CheckFailedError
from nx_engine.modules.serving.guard.check import Guard, Notes, StoppedError, without
from nx_engine.modules.serving.guard.rules import (
    GuardAction,
    GuardDirection,
    GuardMode,
    Guardrails,
    require_sound,
)
from nx_engine.modules.serving.line_api import version_names
from nx_engine.modules.serving.service import service

router = APIRouter()

LATEST = 100


class SmallModelState(ContractModel):
    """A model that a rule asks. It runs as long as the line is live."""

    model_id: str
    state: EndpointState | None = Field(None, description="Null: the line is not live.")
    step: str | None = None
    reason: str | None = None
    next_step: str | None = None


class LineGuardrails(ContractModel):
    line_id: Id
    line_name: str
    is_live: bool = Field(description="A version answers the real users of this line.")
    settings: Guardrails
    revision: int = Field(description="Send it back with a change. 0: nothing was set yet.")
    changed_at: UtcDatetime | None = None
    changed_by: str | None = None
    small_models: list[SmallModelState]


class NewGuardrails(ContractModel):
    settings: Guardrails
    revision: int = Field(ge=0, description="The one that you have changed.")


class GuardTrial(ContractModel):
    """A text to try the rules with. Nothing of it is kept."""

    text: str = Field(min_length=1, max_length=20_000)
    direction: GuardDirection
    settings: Guardrails = Field(description="Also settings that are not saved yet.")


class GuardTrialHit(ContractModel):
    rule_id: str
    rule_name: str
    action: GuardAction
    failed: bool = Field(False, description="The check did not work, for example without a model.")
    reason: str | None = None
    found: list[str] = Field(description="What the rule has found. Empty for a small model.")


class GuardTrialResult(ContractModel):
    """What would happen when the guardrails are on."""

    stopped: bool
    text_after: str = Field(description="What would go on, or what the caller would read.")
    hits: list[GuardTrialHit]


class GuardRuleActivity(ContractModel):
    """What one rule did in the period."""

    rule_id: str
    rule_name: str
    direction: GuardDirection
    action: GuardAction
    is_test: bool = Field(description="Nothing was done. This is what would have happened.")
    failed: bool = Field(description="The check itself did not work.")
    requests: int
    last_at: UtcDatetime


class GuardrailEvent(ContractModel):
    """One request in which a rule has found something. The text is never kept."""

    at: UtcDatetime
    version_name: str
    request_id: str | None = Field(None, description="The ID in the log of the router.")
    rule_name: str
    direction: GuardDirection
    action: GuardAction
    count: int = Field(description="How often it was found in this request.")
    is_test: bool
    failed: bool


class GuardrailActivity(ContractModel):
    since: UtcDatetime
    until: UtcDatetime
    rules: list[GuardRuleActivity] = Field(description="The rule with the most requests first.")
    latest: list[GuardrailEvent] = Field(description="Newest first, at most 100.")
    added_first: Speed | None = Field(
        None, description="What the guardrails added to the time to the first word."
    )
    added_total: Speed | None = Field(
        None, description="What the guardrails added to the time to the end of the answer."
    )


@router.get(
    "/lines/{line_id}/guardrails",
    openapi_extra={
        "x-right": "look",
        "x-no-training-content": "what a rule asks a small model, from the settings",
    },
)
def get_guardrails(line_id: Id) -> LineGuardrails:
    """Return the guardrails of a model line."""
    line = registry.get(Projects).get_line(line_id)
    keeper = service().guardrails
    saved = keeper.get(line_id)
    return LineGuardrails(
        line_id=line_id,
        line_name=line.name,
        is_live=service().lines.live_version(line_id) is not None,
        settings=saved.settings,
        revision=saved.revision,
        changed_at=saved.changed_at,
        changed_by=saved.changed_by,
        small_models=[
            SmallModelState(
                model_id=it.model_id,
                state=it.state,
                step=it.step,
                reason=it.reason,
                next_step=it.next_step,
            )
            for it in keeper.models(line_id)
        ],
    )


@router.put(
    "/lines/{line_id}/guardrails",
    openapi_extra={"x-right": "approve", "x-audit": ["serving.guardrails_changed"]},
)
def change_guardrails(line_id: Id, body: NewGuardrails) -> LineGuardrails:
    """Set the guardrails of a model line. They count from the next request on."""
    service().guardrails.save(line_id, body.settings, body.revision)
    return get_guardrails(line_id)


@router.post(
    "/lines/{line_id}/guardrails/try",
    openapi_extra={"x-right": "look", "x-audit": "It only calculates. Nothing is kept."},
)
async def try_guardrails(line_id: Id, body: GuardTrial) -> GuardTrialResult:
    """Show what the rules would do with a text, as if the guardrails were on."""
    require_sound(body.settings)
    settings = body.settings.model_copy(update={"mode": GuardMode.ON})
    guard = Guard(settings, line_id=line_id)
    notes = Notes()
    hits, stopped, text = [], False, body.text
    try:
        found = guard.find(body.text, body.direction, notes)
    except StoppedError as error:
        return GuardTrialResult(stopped=True, text_after=str(error), hits=[])
    for finder in guard.finders(body.direction):
        mine = [hit for hit in found if hit.rule is finder.rule]
        if mine:
            hits.append(
                GuardTrialHit(
                    rule_id=finder.rule.id,
                    rule_name=finder.rule.name,
                    action=finder.rule.action,
                    found=[body.text[hit.start : hit.end] for hit in mine],
                )
            )
            stopped |= finder.rule.action is GuardAction.BLOCK
    text = without(body.text, [hit for hit in found if hit.rule.action is GuardAction.REDACT])
    message = settings.message
    for rule in guard.askers(body.direction):
        failed, reason = False, None
        try:
            applies = await service().guardrails.ask(rule, line_id, body.text)
        except CheckFailedError as error:
            applies, failed, reason = False, True, str(error)
        if applies or failed:
            hits.append(
                GuardTrialHit(
                    rule_id=rule.id,
                    rule_name=rule.name,
                    action=rule.action,
                    failed=failed,
                    reason=reason,
                    found=[],
                )
            )
            stops = applies or guard.stops_when_check_fails
            stopped |= stops and rule.action is GuardAction.BLOCK
    return GuardTrialResult(stopped=stopped, text_after=message if stopped else text, hits=hits)


@router.get("/lines/{line_id}/guardrails/activity", openapi_extra={"x-right": "look"})
def get_guardrail_activity(
    line_id: Id,
    since: Annotated[UtcDatetime | None, Query(description="Included. A day ago if empty.")] = None,
    until: Annotated[UtcDatetime | None, Query(description="Not included. Now if empty.")] = None,
) -> GuardrailActivity:
    """Return what the rules did, and the time that they added to the answers."""
    until = until or utc_now()
    since = since or until - timedelta(days=1)
    if since >= until:
        raise PeriodError("The start of the period is not before its end.")
    registry.get(Projects).get_line(line_id)  # Says so when there is no such line.
    saved, name_of = service().guardrails.saved, version_names()
    first: list[float] = []
    total: list[float] = []
    for version_id in service().figures.all_versions(line_id):
        one, whole = saved.times(version_id, since, until)
        first += one
        total += whole
    return GuardrailActivity(
        since=since,
        until=until,
        rules=[
            GuardRuleActivity(
                rule_id=it.rule_id,
                rule_name=it.rule_name,
                direction=GuardDirection(it.direction),
                action=GuardAction(it.action),
                is_test=it.is_test,
                failed=it.failed,
                requests=it.count,
                last_at=it.last_at,
            )
            for it in saved.counts(line_id, since, until)
        ],
        latest=[
            GuardrailEvent(
                at=row.at,
                version_name=name_of(row.version_id),
                request_id=row.request_id,
                rule_name=row.rule_name,
                direction=GuardDirection(row.direction),
                action=GuardAction(row.action),
                count=row.count,
                is_test=row.is_test,
                failed=row.failed,
            )
            for row in saved.latest(line_id, since, until, LATEST)
        ],
        added_first=Speed.of(percentiles(first)),
        added_total=Speed.of(percentiles(total)),
    )
