"""One line for each candidate, to look at them side by side."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence

from nx_engine.contracts.training import (
    Event,
    GpuUse,
    PhaseEvent,
    PhaseName,
    RowsEvent,
    RunRecord,
    RunState,
    StageEndEvent,
    StepEvent,
    ValidationEvent,
    WarningEvent,
)

from .plan import Answer, PlanProblem


class CandidateResult(Answer):
    """What came out of one run. None means that it is not known, or not known yet."""

    run_id: str
    phase: PhaseName | None
    """What the worker is doing, or did last."""
    steps: int
    total_steps: int | None
    train_loss: float | None
    """The last one."""
    validation_loss: float | None
    """Of the checkpoint that is kept, in the last stage."""
    best_step: int | None
    margin: float | None
    train_rows: int | None
    cut_rows: int | None
    """Rows longer than the limit, for the tokenizer of this model."""
    dropped_rows: int | None
    tokens: int
    gpus: list[GpuUse]
    """At the last step. Empty when the system does not say it."""
    working_seconds: float | None
    time_left_seconds: float | None
    gpu_hours: float | None
    warnings: int


def result_of(run_id: str, events: Sequence[Event], record: RunRecord | None) -> CandidateResult:
    steps = [event for event in events if isinstance(event, StepEvent)]
    rows = [event for event in events if isinstance(event, RowsEvent)]
    last_stage = steps[-1].stage if steps else 0
    best = kept_check(events, last_stage)
    last = steps[-1] if steps else None
    phases = [event.phase for event in events if isinstance(event, PhaseEvent)]
    return CandidateResult(
        run_id=run_id,
        phase=phases[-1] if phases else None,
        steps=last.step if last else 0,
        total_steps=last.total_steps if last else rows[-1].total_steps if rows else None,
        train_loss=last.loss if last else None,
        validation_loss=best.loss if best else None,
        best_step=best.step if best else None,
        margin=last.margin if last else None,
        train_rows=rows[-1].train_rows if rows else None,
        cut_rows=rows[-1].cut_rows if rows else None,
        dropped_rows=rows[-1].dropped_rows if rows else None,
        tokens=last.tokens if last else 0,
        gpus=list(last.gpus) if last else [],
        working_seconds=events[-1].elapsed_s if events else None,
        time_left_seconds=last.time_left_s if last else None,
        gpu_hours=record.gpu_hours if record else None,
        warnings=sum(isinstance(event, WarningEvent) for event in events),
    )


def kept_check(events: Sequence[Event], stage: int) -> ValidationEvent | None:
    """The check of the checkpoint that is the result of a stage, or is it so far.

    The worker says which one that is. It is the one with the lowest loss, unless that
    checkpoint is damaged. `stagesOf` in the app has the same rule for the chart.
    """
    checks = [e for e in events if isinstance(e, ValidationEvent) and e.stage == stage]
    ends = [e for e in events if isinstance(e, StageEndEvent) and e.stage == stage]
    if ends:
        return next((c for c in reversed(checks) if c.step == ends[-1].best_step), None)
    return next((check for check in reversed(checks) if check.best), None)


def common_cause(
    states: Sequence[tuple[RunState, str | None, str | None, str | None]],
) -> PlanProblem | None:
    """When every candidate failed for the same reason, the one thing to repair.
    Each entry is the state, the code, the reason and the next step of a run."""
    if len(states) < 2 or any(state is not RunState.FAILED for state, *_ in states):
        return None
    code, count = Counter(code for _, code, *_ in states).most_common(1)[0]
    if code is None or count < len(states):
        return None
    _, _, reason, next_step = states[0]
    return PlanProblem(
        code=code,
        detail=f"All {count} candidates failed for the same reason. {reason or ''}".strip(),
        next_step=next_step or "Repair this first, then start all of them again.",
    )
