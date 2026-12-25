"""What a whole run will cost, counted up from the few calls of its preview."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from nx_engine.contracts.datasets import DatasetsError
from nx_engine.contracts.llm import (
    CallRefusedError,
    GenerateRequest,
    GenerateResult,
    Llm,
    ResultStatus,
)
from nx_engine.modules.datasets.runs import Task

PREVIEW = 5


class PreviewRefusedError(DatasetsError):
    """A budget, a rule for outgoing data or the licence gate stopped the preview."""

    code = "datasets.preview_refused"
    status = 403


@dataclass(frozen=True, slots=True, kw_only=True)
class Estimate:
    """All but `steps` are None when no call of the preview worked."""

    # Passages or rows in the whole run.
    steps: int
    rows: int | None
    input_tokens: int | None
    output_tokens: int | None
    # Also None when nobody knows the price of the model.
    cost_micros: int | None
    currency: str | None
    # As if the calls came one after another. More at a time make it faster.
    seconds: int | None


def spread[T](steps: Sequence[T]) -> list[T]:
    """A few steps for the preview, from all over the run, because the first are often alike."""
    count = min(PREVIEW, len(steps))
    return [steps[index * len(steps) // count] for index in range(count)]


def ask_now(llm: Llm, task: Task, requests: Sequence[GenerateRequest]) -> list[GenerateResult]:
    """The answers in the order of the requests. They are not saved."""
    answers: dict[int, GenerateResult] = {}
    for index, answer in llm.generate_many(requests, task.purpose):
        if isinstance(answer, CallRefusedError):
            raise PreviewRefusedError(answer.detail, next_step=answer.next_step)
        answers[index] = answer
    return [answers[index] for index in range(len(requests))]


def count_up(answers: Sequence[GenerateResult], *, rows: int, steps: int) -> Estimate:
    """`rows` came out of the preview, and the run has `steps` steps."""
    good = [a for a in answers if a.status is ResultStatus.COMPLETE]
    if not good:
        return Estimate(
            steps=steps,
            rows=None,
            input_tokens=None,
            output_tokens=None,
            cost_micros=None,
            currency=None,
            seconds=None,
        )

    def scale(total: float) -> int:
        return round(total / len(good) * steps)

    costs = [a.cost_micros for a in good]
    return Estimate(
        steps=steps,
        rows=scale(rows),
        input_tokens=scale(sum(a.usage.input_tokens for a in good)),
        output_tokens=scale(sum(a.usage.output_tokens for a in good)),
        cost_micros=None if None in costs else scale(sum(c for c in costs if c is not None)),
        currency=good[0].currency,
        # An answer from the cache takes no time and says nothing about the others.
        seconds=None
        if any(a.from_cache for a in good)
        else scale(sum(a.duration_ms for a in good) / 1000),
    )
