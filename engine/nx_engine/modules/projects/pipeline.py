"""The eight stages of a model line, asked from the modules that own them (WS-4).

Nothing here is stored. So the diagram and the module can never disagree.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace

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


@dataclass(frozen=True, slots=True, kw_only=True)
class StageReport:
    """One stage as the screens show it."""

    title: str
    status: StageStatus
    reported: StageState
    """What the module itself says. It differs from `status` only for "out of date"."""


def report(line_id: str, participants: Sequence[LineParticipant]) -> list[StageReport]:
    """Ask each module about its stages, now."""
    said = [_ask(line_id, stage, participants) for stage in Stage]
    reports: list[StageReport] = []
    newest: StageStatus | None = None
    for status in said:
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
        reports.append(StageReport(title=TITLES[status.stage], status=shown, reported=status.state))
        if status.changed_at is not None and (
            newest is None or newest.changed_at is None or status.changed_at > newest.changed_at
        ):
            newest = status
    return reports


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
    if registry.current().source(owner) == "real":
        reason = f"The part “{title_of(owner)}” does not say yet how far it is."
    else:
        reason = f"The part “{title_of(owner)}” is not in this version of the app yet."
    return StageStatus(stage=stage, state=StageState.NOT_AVAILABLE, reason=reason)


def title_of(module: str) -> str:
    return next((info.title for info in all_modules() if info.name == module), module)
