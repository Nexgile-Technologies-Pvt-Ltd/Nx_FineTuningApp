"""What the teacher itself cost: tokens, GPU hours and hosting (DST-8).

Every number comes from the ledger, so it is the same as on the screen "Costs". Only the share of
the teacher in an on-policy training is calculated here, because the ledger has one entry for the
whole training: its amount is divided like the working time, which the trainer measures.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace

from nx_engine.contracts.catalogue import CatalogueError
from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    Cost,
    CostFilter,
    GroupBy,
    TotalRow,
)
from nx_engine.contracts.llm import Llm, Place
from nx_engine.contracts.pricing import Money, PathKind, PurchasePath
from nx_engine.contracts.training import Training, TrainingError
from nx_engine.core import registry
from nx_engine.core.types import BigInt

from .models import RunRow
from .money import Answer
from .scoring import time_of
from .several import TeacherOfRun, teachers_of, working

SCORES = (
    "The teacher runs in the same program as the training of the student, on the same GPU. Its part "
    "is the time in which it read the answers of the student. While the student writes or learns, "
    "the teacher waits in the memory of the GPU."
)
JUDGES = "The time of its test includes a judge that runs on the same kind of GPU."


class DistilAmount(Answer):
    micros: BigInt
    currency: str


class DistilSpent(Answer):
    """The entries of the ledger for one part of the teacher's work."""

    input_tokens: BigInt
    output_tokens: BigInt
    gpu_seconds: BigInt
    amounts: list[DistilAmount]
    """One for each currency. Empty when all of it was free, or when nothing has a price yet."""
    entries: int
    open_entries: int
    """Entries without a price. The amounts leave them out."""
    estimated_entries: int


class DistilTeacherCost(Answer):
    answers: DistilSpent
    """Writing the training data."""
    scoring: DistilSpent | None
    """Its share of the training, for on-policy distillation. None for written answers."""
    test: DistilSpent
    """Answering the test set, before anything else."""
    total: list[DistilAmount]
    open_entries: int
    hosting: str
    """Who runs the teacher, and what of that is in the numbers."""


def teacher_cost(row: RunRow) -> DistilTeacherCost:
    cost = registry.get(Cost)
    answers = cost.totals(
        GroupBy.NOTHING, CostFilter(job_id=row.id, activity=Activity.GENERATION)
    ).total
    tests = []
    if row.repairs_run_id is None:  # The first run paid it.
        found = (_its_test(cost, one.id, one.test_id) for one in teachers_of(row))
        tests = [one for one in found if one is not None]
    test = _together(tests) if tests else None
    scoring = _share_of_the_training(cost, row) if row.is_on_policy else None
    parts = [part for part in (answers, scoring, test) if part is not None]
    return DistilTeacherCost(
        answers=_spent(answers),
        scoring=_spent(scoring) if row.is_on_policy else None,
        test=_spent(test),
        total=_amounts(_add_up(parts)),
        open_entries=sum(part.open_entries for part in parts),
        hosting=SCORES
        if row.is_on_policy
        else " ".join(dict.fromkeys(_hosting(one) for one in working(row))),
    )


def test_of(cost: Cost, teacher_id: str, test_id: str | None) -> DistilSpent:
    """What the test of one teacher cost."""
    return _spent(_its_test(cost, teacher_id, test_id))


def _its_test(cost: Cost, teacher_id: str, test_id: str | None) -> TotalRow | None:
    if test_id is None:
        return None
    rows = cost.totals(GroupBy.MODEL, CostFilter(job_id=test_id)).rows
    return _of_the_teacher(rows, teacher_id)


def _share_of_the_training(cost: Cost, row: RunRow) -> TotalRow | None:
    if row.training_run_id is None:
        return None
    training = registry.get(Training)
    try:
        time = time_of(training.events(row.training_run_id), training.record(row.training_run_id))
    except TrainingError:  # Somebody deleted it.
        return None
    if time is None:
        return None
    all_of_it = cost.totals(GroupBy.NOTHING, CostFilter(job_id=row.training_run_id)).total
    working = time.teacher_seconds + time.student_seconds
    return replace(
        all_of_it,
        amounts=tuple(
            Money(amount.micros * time.teacher_seconds // max(working, 1), amount.currency)
            for amount in all_of_it.amounts
        ),
        gpu_seconds=time.teacher_seconds * time.gpus,
    )


def _of_the_teacher(rows: Sequence[TotalRow], teacher_id: str) -> TotalRow | None:
    """The judges of the test set are in the same job, and do not count here. GPU hours belong to
    a GPU and not to a model, so they do: a judge on the same GPU is in them."""
    its = [one for one in rows if one.key == teacher_id or one.gpu_seconds]
    if not its:
        return None
    return replace(
        _together(its),
        key=teacher_id,
        input_tokens=sum(one.input_tokens for one in its if one.key == teacher_id),
        output_tokens=sum(one.output_tokens for one in its if one.key == teacher_id),
    )


def _together(rows: Sequence[TotalRow]) -> TotalRow:
    return TotalRow(
        key=None,
        amounts=tuple(_add_up(rows)),
        entries=sum(one.entries for one in rows),
        open_entries=sum(one.open_entries for one in rows),
        estimated_entries=sum(one.estimated_entries for one in rows),
        input_tokens=sum(one.input_tokens for one in rows),
        output_tokens=sum(one.output_tokens for one in rows),
        gpu_seconds=sum(one.gpu_seconds for one in rows),
    )


def _spent(row: TotalRow | None) -> DistilSpent:
    if row is None:
        row = TotalRow(key=None, amounts=(), entries=0, open_entries=0, estimated_entries=0)
    return DistilSpent(
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        gpu_seconds=row.gpu_seconds,
        amounts=_amounts(row.amounts),
        entries=row.entries,
        open_entries=row.open_entries,
        estimated_entries=row.estimated_entries,
    )


def _add_up(parts: Iterable[TotalRow]) -> list[Money]:
    """Amounts in different currencies stay apart."""
    sums: dict[str, Money] = {}
    for part in parts:
        for amount in part.amounts:
            there = sums.get(amount.currency)
            sums[amount.currency] = amount if there is None else there + amount
    return [sums[currency] for currency in sorted(sums)]


def _amounts(amounts: Iterable[Money]) -> list[DistilAmount]:
    return [
        DistilAmount(micros=amount.rounded().micros, currency=amount.currency) for amount in amounts
    ]


def _hosting(teacher: TeacherOfRun) -> str:
    gone = f"Nothing runs {teacher.name} any more."
    try:
        route = registry.get(Llm).find_route(teacher.id)
    except CatalogueError:  # The model was removed. What it cost stays.
        return gone
    if route.place is Place.NOWHERE or route.price_path is None:
        return gone
    if route.price_path == THIS_COMPUTER:
        return (
            f"{teacher.name} runs on this computer. Its GPU hours count here, and they are "
            f"free unless the price book has a price for this GPU. {JUDGES}"
        )
    if PurchasePath.parse(route.price_path).kind is PathKind.OWN_GPU:
        return (
            f"{teacher.name} runs on a GPU server that is paid by the hour. Only the time in "
            f"which it answered counts here. Hours in which it waited come on top. {JUDGES}"
        )
    return f"A provider runs {teacher.name}. The price of its tokens includes the hosting."
