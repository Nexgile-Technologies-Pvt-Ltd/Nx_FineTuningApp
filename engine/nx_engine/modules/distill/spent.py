"""What the teacher itself cost: tokens, GPU hours and hosting (DST-8).

Every number comes from the ledger, so it is the same as on the screen "Costs". Nothing is
calculated a second time here.
"""

from __future__ import annotations

from collections.abc import Iterable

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
from nx_engine.core import registry
from nx_engine.core.types import BigInt

from .models import RunRow
from .money import Answer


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
    test = None
    if row.teacher_test_id is not None:
        # The judges of the test set are in the same job. Only the teacher counts here.
        rows = cost.totals(GroupBy.MODEL, CostFilter(job_id=row.teacher_test_id)).rows
        test = next((one for one in rows if one.key == row.teacher_id), None)
    parts = [part for part in (answers, test) if part is not None]
    return DistilTeacherCost(
        answers=_spent(answers),
        test=_spent(test),
        total=_amounts(_add_up(parts)),
        open_entries=sum(part.open_entries for part in parts),
        hosting=_hosting(row),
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


def _hosting(row: RunRow) -> str:
    route = registry.get(Llm).find_route(row.teacher_id)
    if route.place is Place.NOWHERE or route.price_path is None:
        return f"Nothing runs {row.teacher_name} any more."
    if route.price_path == THIS_COMPUTER:
        return (
            f"{row.teacher_name} runs on this computer. Its GPU hours count here, and they are "
            "free unless the price book has a price for this GPU."
        )
    if PurchasePath.parse(route.price_path).kind is PathKind.OWN_GPU:
        return (
            f"{row.teacher_name} runs on a GPU server that is paid by the hour. Only the time in "
            "which it answered counts here. Hours in which it waited come on top."
        )
    return f"A provider runs {row.teacher_name}. The price of its tokens includes the hosting."
