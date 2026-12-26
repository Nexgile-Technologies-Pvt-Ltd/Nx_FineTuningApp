"""The guide for a new model line (WS-6): which step comes next, and where it has to stop.

Nothing here is stored but the few things that only the user knows. How far a step is comes from
the module that owns it, at the moment of the question. So the guide can be left at any time, and
goes on where the work is.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum

from nx_engine.contracts.fit import FitVerdict, StartDecision, Verdict
from nx_engine.contracts.projects import ModelLine, Stage, StageState

from .pipeline import Answer, StageReport


class GuideStepId(StrEnum):
    """The steps in their order. Eight of them are the stages of the line."""

    TASK = "task"
    FIT = "fit"
    CONNECT = "connect"
    CURATE = "curate"
    BUILD_DATASET = "build_dataset"
    TRAIN = "train"
    EVALUATE = "evaluate"
    APPROVE = "approve"
    SERVE = "serve"
    MONITOR = "monitor"


class GuideState(StrEnum):
    TO_DO = "to_do"
    RUNNING = "running"
    NEEDS_ATTENTION = "needs_attention"
    FAILED = "failed"
    DONE = "done"
    DO_AGAIN = "do_again"
    """It was done, and then something before it has changed."""
    NOT_NEEDED = "not_needed"
    """The user has something that makes this step needless, or has skipped it."""
    NOT_HERE = "not_here"
    """The module behind this step is not in this version of the app."""
    STOPPED = "stopped"
    """The guide does not go past this step. `reason` says why."""
    LATER = "later"
    """An earlier step has stopped the guide."""


class GuideStart(StrEnum):
    """What the user has at the start."""

    DOCUMENTS = "documents"
    EXAMPLES = "examples"
    """Questions with right answers, in a file or in a dataset."""


class GuideStop(StrEnum):
    DO_NOT_FINE_TUNE = "do_not_fine_tune"
    CANNOT_TRAIN = "cannot_train"


TITLES = {GuideStepId.TASK: "Describe the task", GuideStepId.FIT: "Fit check"}

_FROM_STAGE = {
    StageState.NOT_STARTED: GuideState.TO_DO,
    StageState.WAITING: GuideState.TO_DO,
    StageState.RUNNING: GuideState.RUNNING,
    StageState.NEEDS_ATTENTION: GuideState.NEEDS_ATTENTION,
    StageState.FAILED: GuideState.FAILED,
    StageState.DONE: GuideState.DONE,
    StageState.OUT_OF_DATE: GuideState.DO_AGAIN,
    StageState.NOT_AVAILABLE: GuideState.NOT_HERE,
}
_NOT_BEGUN = (StageState.NOT_STARTED, StageState.WAITING, StageState.NOT_AVAILABLE)
_FINISHED = (GuideState.DONE, GuideState.NOT_NEEDED)
_FROM_DOCUMENTS = (Stage.CONNECT, Stage.CURATE)
_NOT_FOR_PRACTICE = (Stage.APPROVE, Stage.SERVE, Stage.MONITOR)
"""A practice version is not for real questions, so nobody has to release it."""
_HAS_A_RESULT = (StageState.NEEDS_ATTENTION, StageState.FAILED, StageState.OUT_OF_DATE)


@dataclass(frozen=True, slots=True, kw_only=True)
class Computer:
    """Can a model be trained with what the user has? None: nobody knows."""

    can_train: bool | None
    reason: str = ""
    next_step: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Facts:
    """Everything that the guide looks at."""

    line: ModelLine
    stages: Sequence[StageReport]
    """With what the user said already in it, see `pipeline.report`."""
    said: Mapping[Stage, datetime] = field(default_factory=dict)
    """The steps that are done, or were skipped, because the user says so."""
    has_fit_check: bool = True
    verdict: FitVerdict | None = None
    decision: StartDecision | None = None
    """May a training start? From the fit check."""
    computer: Computer
    starts_from: GuideStart | None = None
    is_sample: bool = False
    """The line of the practice project."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GuideStep:
    id: GuideStepId
    title: str
    state: GuideState
    reason: str
    """Why it is in this state, in one sentence."""
    next_step: str | None = None
    missing: Sequence[str] = ()
    """What the fit check still needs for an answer."""
    screen_path: str | None = None
    changed_at: datetime | None = None
    asks_user: bool = False
    """The user says here that this step is done, or skips it."""
    can_skip: bool = False
    """With `asks_user`: the step is skipped, and not done."""
    said_at: datetime | None = None
    """When the user said so."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Guide:
    starts_from: GuideStart
    steps: Sequence[GuideStep]
    current: GuideStepId | None
    """The step to do now. None when every step is done."""
    stop: GuideStop | None
    """Set when the guide goes no further than the step in `current`."""
    computer: Computer


def work_out(facts: Facts) -> Guide:
    starts_from = facts.starts_from or suggested_start(facts.stages)
    trained = any(
        one.status.stage is Stage.TRAIN
        and one.status.state in (StageState.DONE, StageState.RUNNING, StageState.OUT_OF_DATE)
        for one in facts.stages
    )
    steps = [
        _task(facts.line),
        _fit(facts, trained),
        *(_of_stage(one, facts, starts_from, trained) for one in facts.stages),
    ]
    current = _current(steps, facts, trained)
    stop = _STOPS.get(current.id) if current and current.state is GuideState.STOPPED else None
    if stop and current:
        steps = _after_the_stop(steps, current)
    return Guide(
        starts_from=starts_from,
        steps=steps,
        current=current.id if current else None,
        stop=stop,
        computer=facts.computer,
    )


_STOPS = {
    GuideStepId.FIT: GuideStop.DO_NOT_FINE_TUNE,
    GuideStepId.TRAIN: GuideStop.CANNOT_TRAIN,
}


def suggested_start(stages: Sequence[StageReport]) -> GuideStart:
    """Someone whose line has a dataset already needs no documents."""
    begun = {one.status.stage for one in stages if one.reported not in _NOT_BEGUN}
    has_only_a_dataset = Stage.BUILD_DATASET in begun and begun.isdisjoint(_FROM_DOCUMENTS)
    return GuideStart.EXAMPLES if has_only_a_dataset else GuideStart.DOCUMENTS


def _task(line: ModelLine) -> GuideStep:
    return GuideStep(
        id=GuideStepId.TASK,
        title=TITLES[GuideStepId.TASK],
        state=GuideState.DONE,
        reason=f"The task is described, and {line.owner_name} answers for it.",
        screen_path=f"/projects/lines/{line.id}",
        changed_at=line.created_at,
    )


def _fit(facts: Facts, trained: bool) -> GuideStep:
    step = GuideStep(
        id=GuideStepId.FIT,
        title=TITLES[GuideStepId.FIT],
        state=GuideState.TO_DO,
        reason="Nobody has checked yet whether tuning is worth it for this task.",
        next_step="Answer the questions, then press “Decide”.",
        screen_path=f"/fit?project={facts.line.project_id}&line={facts.line.id}",
    )
    if not facts.has_fit_check:
        return replace(
            step,
            state=GuideState.NOT_HERE,
            reason="The part “Fit check” is not in this version of the app yet.",
            next_step=None,
            screen_path=None,
        )
    verdict, decision = facts.verdict, facts.decision
    if verdict is None or decision is None:
        return step
    step = replace(step, changed_at=verdict.decided_at, next_step=decision.next_step or None)
    if decision.allowed:
        # Someone who has overruled the answer goes on whatever the newest facts say.
        is_overruled = decision.override_id is not None
        if verdict.changed_since and not trained and not is_overruled:
            return replace(
                step,
                state=GuideState.DO_AGAIN,
                reason=" ".join(("The answer is out of date.", *verdict.changed_since)),
                next_step="Check again, so that the answer uses the newest facts.",
            )
        return replace(step, state=GuideState.DONE, reason=decision.reason, next_step=None)
    if trained:
        # The model is there. Whether it still pays is a question for its owner, not for the guide.
        return replace(step, state=GuideState.NEEDS_ATTENTION, reason=decision.reason)
    if verdict.verdict is Verdict.NOT_YET or not verdict.is_no:
        return replace(
            step,
            state=GuideState.NEEDS_ATTENTION,
            reason=decision.reason,
            missing=tuple(verdict.missing),
        )
    return replace(step, state=GuideState.STOPPED, reason=decision.reason)


def _of_stage(
    report: StageReport, facts: Facts, starts_from: GuideStart, trained: bool
) -> GuideStep:
    status = report.status
    is_practised = _is_practised(report, facts, trained)
    asks_user = report.answer is not Answer.MODULE or is_practised
    said_at = facts.said.get(status.stage) if asks_user else None
    step = GuideStep(
        id=GuideStepId(status.stage.value),
        title=report.title,
        state=_FROM_STAGE[status.state],
        reason=status.reason,
        next_step=status.next_step,
        screen_path=status.screen_path,
        changed_at=status.changed_at,
        asks_user=asks_user,
        can_skip=report.answer is Answer.ABSENT or is_practised,
        said_at=said_at,
    )
    if is_practised:
        if said_at is None:
            return step
        return replace(
            step,
            state=GuideState.NOT_NEEDED,
            reason="You have skipped this step. A practice version is not for real questions.",
            next_step=None,
        )
    if status.stage in _FROM_DOCUMENTS and starts_from is GuideStart.EXAMPLES:
        if report.reported in _NOT_BEGUN and said_at is None:
            return replace(
                step,
                state=GuideState.NOT_NEEDED,
                reason="You have questions with answers already, so this step is not needed.",
                next_step=None,
                asks_user=False,
            )
        return step
    if report.answer is Answer.ABSENT and said_at is not None:
        return replace(
            step,
            state=GuideState.NOT_NEEDED,
            reason="You have skipped this step, because this version of the app does not have it.",
        )
    if report.answer is Answer.NOBODY and said_at is None:
        return replace(
            step,
            state=GuideState.TO_DO,
            reason="The app cannot see how far this step is. Say it here when it is done.",
        )
    if status.stage is Stage.TRAIN and not trained and facts.computer.can_train is False:
        return replace(
            step,
            state=GuideState.STOPPED,
            reason=facts.computer.reason,
            next_step=facts.computer.next_step,
            asks_user=False,
        )
    return step


def _is_practised(report: StageReport, facts: Facts, trained: bool) -> bool:
    """Whether the practice line may leave this step as it is. Its version was made to learn from.
    It would need a paid model to compare with, and a release by a person who answers for it."""
    if not facts.is_sample or not trained or report.answer is not Answer.MODULE:
        return False
    state = report.status.state
    if report.status.stage is Stage.EVALUATE:
        return state in _HAS_A_RESULT
    return report.status.stage in _NOT_FOR_PRACTICE and state not in (
        StageState.RUNNING,
        StageState.DONE,
    )


def _current(steps: Sequence[GuideStep], facts: Facts, trained: bool) -> GuideStep | None:
    data = next(one for one in steps if one.id is GuideStepId.BUILD_DATASET)
    for step in steps:
        if step.state in _FINISHED:
            continue
        # "Not yet" mostly means that examples are missing, and new examples make each answer out of
        # date. So the work on them goes on, and the check comes again once, before the training.
        # After a training it holds nobody up.
        may_wait = (GuideState.NEEDS_ATTENTION, GuideState.DO_AGAIN)
        waits = step.id is GuideStepId.FIT and step.state in may_wait
        if not (waits and (trained or data.state not in _FINISHED)):
            return step
    return None


def _after_the_stop(steps: Sequence[GuideStep], stopped: GuideStep) -> list[GuideStep]:
    at = steps.index(stopped)
    return [
        replace(
            one,
            state=GuideState.LATER,
            reason=f"The guide has stopped at “{stopped.title}”.",
            next_step=None,
            asks_user=False,
        )
        if place > at and one.state in (GuideState.TO_DO, GuideState.NOT_HERE, GuideState.STOPPED)
        else one
        for place, one in enumerate(steps)
    ]
