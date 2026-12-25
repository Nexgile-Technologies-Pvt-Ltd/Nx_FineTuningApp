"""The way from documents to approved rows, and why items were lost on it (VIS-6).

Each module counts its own steps. This file puts them in one row, and makes sure that every
step adds up and starts where the one before has ended.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace

from nx_engine.contracts.projects import (
    LostItem,
    ProjectsError,
    RowScope,
    RowStep,
    Stage,
    StepLoss,
    StepParticipant,
)
from nx_engine.core.types import Page, PageRequest

from .pipeline import OWNERS, title_of

log = logging.getLogger(__name__)

STAGES = (Stage.CONNECT, Stage.CURATE, Stage.BUILD_DATASET)
"""The stages between a document and an approved row."""

NOT_YET = "projects.not_yet"
"""The loss that this file adds: items that the next step has not looked at yet."""


class LossNotFoundError(ProjectsError):
    code = "projects.loss_not_found"
    status = 404
    next_step = "Load the page again. The numbers have changed since."


@dataclass(frozen=True, slots=True, kw_only=True)
class CountedStep:
    module: str
    step: RowStep
    too_many: int = 0
    """How many more items came in than came out of the step before. They were counted at
    different times, or one of the two modules counts wrongly."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Missing:
    """A module that did not count."""

    module: str
    title: str
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Funnel:
    steps: Sequence[CountedStep]
    missing: Sequence[Missing]


@dataclass(frozen=True, slots=True, kw_only=True)
class Wanted:
    module: str
    step_id: str
    loss_id: str


def count(scope: RowScope, participants: Sequence[StepParticipant]) -> Funnel:
    """Ask each module, now."""
    by_module = {one.module: one for one in participants}
    steps: list[CountedStep] = []
    missing: list[Missing] = []
    for stage in STAGES:
        module = OWNERS[stage]
        title = title_of(module)
        if module not in by_module:
            missing.append(
                Missing(module=module, title=title, reason=f"“{title}” does not count yet.")
            )
            continue
        try:
            found = [_checked(step) for step in by_module[module].row_steps(scope)]
        except Exception as error:
            log.exception("The part `%s` could not count for %s.", module, scope.line_id)
            because = getattr(error, "detail", None) or "The reason is in the log of the engine."
            missing.append(
                Missing(module=module, title=title, reason=f"“{title}” could not count. {because}")
            )
            continue
        for step in found:
            before = steps[-1].step if steps and not missing else None
            steps.append(_after(before, CountedStep(module=module, step=step)))
    return Funnel(steps=steps, missing=missing)


def _checked(step: RowStep) -> RowStep:
    if step.left < 0 or any(loss.count < 0 for loss in step.losses):
        raise ProjectsError(f"The step “{step.title}” lost more than it had.")
    return replace(step, losses=[loss for loss in step.losses if loss.count > 0])


def _after(before: RowStep | None, now: CountedStep) -> CountedStep:
    """Let a step start with everything that the step before has left."""
    if before is None or before.unit is not now.step.unit:
        return now
    waiting = before.left - now.step.start
    if waiting < 0:
        return replace(now, too_many=-waiting)
    if waiting == 0:
        return now
    loss = StepLoss(id=NOT_YET, reason="Not looked at yet", count=waiting)
    return replace(now, step=replace(now.step, start=before.left, losses=[*now.step.losses, loss]))


def items(
    scope: RowScope, participants: Sequence[StepParticipant], wanted: Wanted, page: PageRequest
) -> Page[LostItem]:
    """The items behind one loss."""
    part = next((one for one in participants if one.module == wanted.module), None)
    if part is None or wanted.loss_id == NOT_YET:
        raise LossNotFoundError("Nobody can list these items.")
    found = part.lost_items(
        scope, wanted.step_id, wanted.loss_id, after=page.cursor, limit=page.limit + 1
    )
    shown = list(found[: page.limit])
    return Page(items=shown, next_cursor=shown[-1].id if len(found) > page.limit else None)
