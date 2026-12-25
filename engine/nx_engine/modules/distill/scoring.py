"""How an on-policy training goes: how often the student agrees with its teacher, whether it falls
into repeats, and how much of the GPU time each of the two takes (DST-8, DST-9).

The trainer measures all of it. Nothing is stored here a second time.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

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
from .several import teachers_of, working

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


class DistilScoringTeacher(Answer):
    """One of several teachers. They score one after the other, each in its own stage."""

    name: str
    categories: list[str]
    for_the_rest: bool
    questions: int
    """That it scores the answers to, before any are left out."""
    dataset_version_id: str | None
    """The dataset version with these questions."""
    first_step: int | None
    """None before its stage has started."""
    last_step: int | None
    same: float | None
    """At its last step."""
    seconds: int | None
    """Working time of this teacher."""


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
    teachers: list[DistilScoringTeacher]
    """Empty when there is only one."""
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
    # Every stage counts its steps from 1.
    lengths: dict[int, int] = {}
    for event in events:
        if isinstance(event, StepEvent):
            lengths[event.stage] = event.total_steps
    before = {stage: sum(lengths[it] for it in lengths if it < stage) for stage in lengths}
    steps = _latest([event for event in events if isinstance(event, StepEvent)], before)
    checks = _latest([event for event in events if isinstance(event, ValidationEvent)], before)
    ends = [event for event in events if isinstance(event, StageEndEvent)]
    last = max(steps) if steps else None
    return DistilScoring(
        training_run_id=run.id,
        training_state=run.state,
        reason=run.reason,
        next_step=run.next_step,
        step=last or 0,
        total_steps=_all_steps(row, lengths),
        steps=[_point(step, steps[step]) for step in _some(sorted(steps))],
        checks=[_point(step, checks[step]) for step in _some(sorted(checks))],
        result_step=ends[-1].result_step + before.get(ends[-1].stage, 0) if ends else None,
        stopped_in_loops=any(end.code == LOOPS for end in ends)
        or (record is not None and record.code == LOOPS),
        time=time_of(events, record),
        teachers=_each_teacher(row, steps) if row.teachers else [],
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


def _all_steps(row: RunRow, lengths: Mapping[int, int]) -> int | None:
    """None while a later stage has not said how many steps it has."""
    stages = [one for one in teachers_of(row) if one.dataset_version_id is not None]
    return sum(lengths.values()) if lengths and len(lengths) >= len(stages) else None


def _each_teacher(row: RunRow, steps: Mapping[int, StepEvent]) -> list[DistilScoringTeacher]:
    found = []
    scored = [one.id for one in working(row) if one.dataset_version_id is not None]
    earlier = 0.0
    for one in working(row):
        stage = scored.index(one.id) if one.id in scored else None
        mine = [step for step in sorted(steps) if steps[step].stage == stage]
        so_far = _teacher_seconds(steps[mine[-1]]) if mine else None
        found.append(
            DistilScoringTeacher(
                name=one.name,
                categories=list(one.categories),
                for_the_rest=one.for_the_rest,
                questions=one.prompts,
                dataset_version_id=one.dataset_version_id,
                first_step=mine[0] if mine else None,
                last_step=mine[-1] if mine else None,
                same=_point(mine[-1], steps[mine[-1]]).same if mine else None,
                seconds=None if so_far is None else round(so_far - earlier),
            )
        )
        earlier = so_far or earlier
    return found


def _point(step: int, event: StepEvent | ValidationEvent) -> DistilScoringPoint:
    return DistilScoringPoint(
        step=step,
        same=getattr(event, "same_token_share", None),
        repeats=getattr(event, "repeats", None),
    )


def _latest[E: (StepEvent, ValidationEvent)](
    events: Sequence[E], before: Mapping[int, int]
) -> dict[int, E]:
    """Each step of the run with its event. After a crash some steps come twice, and the later one
    counts."""
    return {before.get(event.stage, 0) + event.step: event for event in events}


def _some(steps: Sequence[int]) -> list[int]:
    """At most `MOST_POINTS`, evenly spread, and always the last one."""
    every = -(-len(steps) // MOST_POINTS) or 1
    return list(steps[::-1][::every][::-1])
