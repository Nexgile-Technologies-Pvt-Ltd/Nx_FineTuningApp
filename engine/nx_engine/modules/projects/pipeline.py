"""The eight stages of a model line, asked from the modules that own them (WS-4).

Nothing here is stored. So the diagram and the module can never disagree.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from nx_engine.contracts.projects import LineParticipant, Stage, StageState, StageStatus
from nx_engine.core import registry
from nx_engine.core.modules import all_modules

log = logging.getLogger(__name__)

TITLES = {
    Stage.CONNECT: "Connect",
    Stage.CURATE: "Curate",
    Stage.BUILD_DATASET: "Build dataset",
    Stage.TRAIN: "Train",
    Stage.EVALUATE: "Evaluate",
    Stage.APPROVE: "Approve",
    Stage.SERVE: "Serve",
    Stage.MONITOR: "Monitor",
}
"""As in docs/images/model-line-lifecycle.png."""

OWNERS = {
    Stage.CONNECT: "sources",
    Stage.CURATE: "curation",
    Stage.BUILD_DATASET: "datasets",
    Stage.TRAIN: "training",
    Stage.EVALUATE: "evaluation",
    Stage.APPROVE: "registry",
    Stage.SERVE: "serving",
    Stage.MONITOR: "monitoring",
}
"""The module that answers for a stage, as in docs/architecture.md."""

_SCREENS = {Stage.CONNECT: "/sources", Stage.CURATE: "/curation"}
"""Where a stage is worked on while its module does not answer yet. The others say it themselves."""

_MOST_URGENT_FIRST = (
    StageState.FAILED,
    StageState.NEEDS_ATTENTION,
    StageState.RUNNING,
    StageState.WAITING,
    StageState.OUT_OF_DATE,
    StageState.NOT_STARTED,
    StageState.DONE,
    StageState.NOT_AVAILABLE,
)


class Answer(StrEnum):
    """Who says how far a stage is."""

    MODULE = "module"
    NOBODY = "nobody"
    """The module is there, but does not answer for its stage yet."""
    ABSENT = "absent"
    """The module is not in this version of the app."""


@dataclass(frozen=True, slots=True, kw_only=True)
class StageReport:
    """One stage as the screens show it."""

    title: str
    status: StageStatus
    reported: StageState
    """What the module itself says. It differs from `status` only for "out of date"."""
    answer: Answer = Answer.MODULE


def report(
    line_id: str,
    participants: Sequence[LineParticipant],
    said: Mapping[Stage, datetime] | None = None,
) -> list[StageReport]:
    """Ask each module about its stages, now.

    `said` holds the stages that the user called done. It counts only where the module is there and
    does not answer yet.
    """
    reports: list[StageReport] = []
    newest: StageStatus | None = None
    for stage in Stage:
        answer = _who_answers(stage, participants)
        status = _ask(line_id, stage, participants)
        if answer is Answer.NOBODY and said and stage in said:
            status = _done_because_said(stage, said[stage])
        shown = status
        if (
            newest is not None
            and newest.changed_at is not None
            and status.state is StageState.DONE
            and status.changed_at is not None
            and status.changed_at < newest.changed_at
        ):
            shown = replace(
                status,
                state=StageState.OUT_OF_DATE,
                reason=f"“{TITLES[newest.stage]}” has changed since this was done.",
                next_step="Do this step again, so that it uses the newest result.",
            )
        reports.append(
            StageReport(
                title=TITLES[status.stage], status=shown, reported=status.state, answer=answer
            )
        )
        if status.changed_at is not None and (
            newest is None or newest.changed_at is None or status.changed_at > newest.changed_at
        ):
            newest = status
    return reports


def _who_answers(stage: Stage, participants: Sequence[LineParticipant]) -> Answer:
    if any(stage in one.stages for one in participants):
        return Answer.MODULE
    is_there = registry.current().source(OWNERS[stage]) == "real"
    return Answer.NOBODY if is_there else Answer.ABSENT


def _done_because_said(stage: Stage, at: datetime) -> StageStatus:
    return StageStatus(
        stage=stage,
        state=StageState.DONE,
        reason="You said that this is done.",
        screen_path=_SCREENS.get(stage),
        changed_at=at,
    )


def _ask(line_id: str, stage: Stage, participants: Sequence[LineParticipant]) -> StageStatus:
    answers: list[StageStatus] = []
    for one in participants:
        if stage not in one.stages:
            continue
        try:
            answers.append(one.stage_status(line_id, stage))
        except Exception as error:
            log.exception("The part `%s` could not say how far %s is.", one.module, line_id)
            because = getattr(error, "detail", None) or "The reason is in the log of the engine."
            answers.append(
                StageStatus(
                    stage=stage,
                    state=StageState.NEEDS_ATTENTION,
                    reason=f"The part “{title_of(one.module)}” could not say how far it is. {because}",
                    next_step="Load this page again.",
                )
            )
    if not answers:
        return _not_available(stage)
    first = min(answers, key=lambda one: _MOST_URGENT_FIRST.index(one.state))
    changes = [one.changed_at for one in answers if one.changed_at is not None]
    return replace(
        first,
        changed_at=max(changes, default=None),
        active_runs=tuple(run for one in answers for run in one.active_runs),
    )


def _not_available(stage: Stage) -> StageStatus:
    owner = OWNERS[stage]
    if _who_answers(stage, ()) is Answer.NOBODY:
        reason = f"The part “{title_of(owner)}” does not say yet how far it is."
        screen_path = _SCREENS.get(stage)
    else:
        reason = f"The part “{title_of(owner)}” is not in this version of the app yet."
        screen_path = None
    return StageStatus(
        stage=stage, state=StageState.NOT_AVAILABLE, reason=reason, screen_path=screen_path
    )


def title_of(module: str) -> str:
    return next((info.title for info in all_modules() if info.name == module), module)
