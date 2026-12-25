"""How an on-policy training goes: how often the student agrees with its teacher, whether it falls
into repeats, and how much of the GPU time each of the two takes (DST-8, DST-9).

The trainer measures all of it. Nothing is stored here a second time.
"""

from __future__ import annotations

from collections.abc import Sequence

from nx_engine.contracts.training import (
    Event,
    RunRecord,
    RunState,
    StageEndEvent,
    StepEvent,
    Training,
    TrainingError,
    ValidationEvent,
)
from nx_engine.core import registry

from .models import RunRow
from .money import Answer

MOST_POINTS = 200
"""A chart does not get better with more."""

LOOPS = "answers_repeat"
"""How the trainer calls an end because of repeats."""


class DistilScoringPoint(Answer):
    step: int
    same: float | None
    """The share of the words, from 0 to 1, at which both find the same next word the most
    likely."""
    repeats: float | None
    """The share of the answers that ended in a loop."""


class DistilGpuTime(Answer):
    """Working time of the training, in seconds. The two add up to all of it."""

    teacher_seconds: int
    student_seconds: int
    gpus: int
    """So many worked at the same time. 0 for a training on the processor."""
    is_final: bool


class DistilScoring(Answer):
    training_run_id: str
    training_state: RunState
    reason: str | None
    """Why the training waits or has ended."""
    next_step: str | None
    step: int
    total_steps: int | None
    steps: list[DistilScoringPoint]
    """While the student learns, on the prompts of each step."""
    checks: list[DistilScoringPoint]
    """On prompts that it does not learn from."""
    result_step: int | None
    """The step whose student was kept."""
    stopped_in_loops: bool
    """The trainer ended early, because the student wrote the same words again and again."""
    time: DistilGpuTime | None
    """None before the first step."""
    sample: bool


def scoring_of(row: RunRow) -> DistilScoring | None:
    """None for a run with written answers, and before its training has started."""
    if row.training_run_id is None or not row.is_on_policy:
        return None
    training = registry.get(Training)
    try:
        run = training.get_run(row.training_run_id)
        events = training.events(run.id)
        record = training.record(run.id)
    except TrainingError:  # Somebody deleted it.
        return None
    steps = _latest([event for event in events if isinstance(event, StepEvent)])
    checks = _latest([event for event in events if isinstance(event, ValidationEvent)])
    ends = [event for event in events if isinstance(event, StageEndEvent)]
    last = steps[-1] if steps else None
    return DistilScoring(
        training_run_id=run.id,
        training_state=run.state,
        reason=run.reason,
        next_step=run.next_step,
        step=last.step if last else 0,
        total_steps=last.total_steps if last else None,
        steps=[_point(event) for event in _some(steps)],
        checks=[_point(event) for event in _some(checks)],
        result_step=ends[-1].result_step if ends else None,
        stopped_in_loops=any(end.code == LOOPS for end in ends)
        or (record is not None and record.code == LOOPS),
        time=time_of(events, record),
        sample=run.sample,
    )


def time_of(events: Sequence[Event], record: RunRecord | None) -> DistilGpuTime | None:
    """From the record when the training has ended, and from its last step before."""
    if record is not None and (seconds := _teacher_seconds(record)) is not None:
        gpus = round(record.gpu_hours * 3600 / record.working_seconds) if record.gpu_hours else 0
        return _time(record.working_seconds, seconds, gpus, is_final=True)
    steps = [event for event in events if isinstance(event, StepEvent)]
    if not steps or (seconds := _teacher_seconds(steps[-1])) is None:
        return None
    return _time(steps[-1].elapsed_s, seconds, len(steps[-1].gpus), is_final=False)


def _time(working: float, teacher: float, gpus: int, *, is_final: bool) -> DistilGpuTime:
    its = min(round(teacher), round(working))
    return DistilGpuTime(
        teacher_seconds=its, student_seconds=round(working) - its, gpus=gpus, is_final=is_final
    )


# TODO(#14): dev111 adds these fields to the contract. Until then nobody writes them.


def _teacher_seconds(told: StepEvent | RunRecord) -> float | None:
    seconds: float | None = getattr(told, "teacher_seconds", None)
    return seconds


def _point(event: StepEvent | ValidationEvent) -> DistilScoringPoint:
    return DistilScoringPoint(
        step=event.step,
        same=getattr(event, "same_token_share", None),
        repeats=getattr(event, "repeats", None),
    )


def _latest[E: (StepEvent, ValidationEvent)](events: Sequence[E]) -> list[E]:
    """After a crash some steps come twice, and the later one counts."""
    found = {event.step: event for event in events}
    return [found[step] for step in sorted(found)]


def _some[E: (StepEvent, ValidationEvent)](events: Sequence[E]) -> list[E]:
    """At most `MOST_POINTS`, evenly spread, and always the last one."""
    every = -(-len(events) // MOST_POINTS) or 1
    return list(events[::-1][::every][::-1])
