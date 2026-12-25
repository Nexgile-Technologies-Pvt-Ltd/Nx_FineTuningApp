"""The rules behind a net saving that need no storage: splitting, spreading and adding up."""

from __future__ import annotations

import random
from collections import Counter
from datetime import UTC, date, datetime

import pytest

from nx_engine.contracts.cost import (
    Activity,
    CostError,
    CostSource,
    GpuLineUse,
    GpuTime,
    SavingState,
    SourceKind,
)
from nx_engine.contracts.pricing import GpuUsage
from nx_engine.modules.cost.finance.month import Month
from nx_engine.modules.cost.gpu_time import entries_of, split
from nx_engine.modules.cost.savings.facts import DayFacts, GpuUse, LineFacts, Made, Use
from nx_engine.modules.cost.savings.service import add_up
from nx_engine.modules.cost.savings.statement import CENT, part_of, work_out

from .savings_world import baseline

START = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)


def gpu_time(
    lines: tuple[GpuLineUse, ...] = (), *, seconds: int = 1000, busy: int | None = 400
) -> GpuTime:
    return GpuTime(
        key="server-1:8",
        started_at=START,
        seconds=seconds,
        busy_seconds=busy,
        gpu="sample-gpu",
        path="own_gpu:local",
        lines=lines,
        source=CostSource(SourceKind.JOB, "server-1"),
    )


# --- GPU time ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("whole", "weights", "parts"),
    [
        (10, [1, 1, 1], [4, 3, 3]),
        (10, [0, 0], [5, 5]),
        (7, [3, 1], [5, 2]),
        (0, [1, 2], [0, 0]),
        (1, [1, 100], [0, 1]),
        (100, [0, 1], [0, 100]),
    ],
)
def test_split(whole: int, weights: list[int], parts: list[int]) -> None:
    assert split(whole, weights) == parts


def test_the_parts_always_add_up_to_the_time_of_the_server() -> None:
    dice = random.Random(71)
    for _ in range(300):
        seconds = dice.randint(1, 3600)
        busy = dice.choice([None, 0, seconds, dice.randint(0, seconds)])
        lines = tuple(
            GpuLineUse(f"line-{n}", dice.choice([0, dice.randint(0, 10**9)]))
            for n in range(dice.randint(0, 5))
        )
        entries = entries_of(gpu_time(lines, seconds=seconds, busy=busy))
        by_kind: Counter[bool | None] = Counter()
        for entry in entries:
            assert isinstance(entry.usage, GpuUsage)
            by_kind[entry.idle] += entry.usage.seconds
        expected = {None: seconds} if busy is None else {False: busy, True: seconds - busy}
        assert +by_kind == +Counter(expected)
        assert len({entry.key for entry in entries}) == len(entries)


def test_a_server_without_a_line_belongs_to_no_line() -> None:
    worked, waited = entries_of(gpu_time())
    assert (worked.scope.line_id, worked.idle, waited.idle) == (None, False, True)
    assert worked.note == ""


def test_the_note_of_a_shared_server_says_the_rule() -> None:
    lines = (GpuLineUse("a", 1), GpuLineUse("b", 0))
    assert {(it.idle, it.note.split("them ")[1]) for it in entries_of(gpu_time(lines))} == {
        (False, "by their tokens."),
        (True, "in equal parts."),
    }


@pytest.mark.parametrize(
    "wrong",
    [
        gpu_time(seconds=0, busy=0),
        gpu_time(seconds=3601),
        gpu_time(busy=1001),
        gpu_time(busy=-1),
        gpu_time((GpuLineUse("a", 1), GpuLineUse("a", 2))),
        gpu_time((GpuLineUse("a", -1),)),
    ],
)
def test_gpu_time_that_cannot_be_is_refused(wrong: GpuTime) -> None:
    with pytest.raises(CostError) as refused:
        entries_of(wrong)
    assert refused.value.code == "cost.gpu_time_invalid"


# --- Spreading ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("total", [0, 1, 11, 100, 999_999_999_999, -7])
@pytest.mark.parametrize("months", [1, 3, 12, 60])
def test_the_parts_of_all_months_are_the_whole_cost(total: int, months: int) -> None:
    parts = [part_of(total, number, months) for number in range(1, months + 1)]
    assert sum(parts) == total
    assert max(parts) - min(parts) <= 1


# --- Adding up ---------------------------------------------------------------------------------------


def some_facts(dice: random.Random, line_id: str) -> LineFacts:
    """Anything that can happen, from a cent to a million."""
    size = 10 ** dice.randint(0, 14)

    def amount(low: int = 0) -> Counter[str]:
        return Counter({"USD": dice.randint(low, size)})

    def use() -> Use:
        tokens_in = dice.randint(0, 10**8)
        return Use(
            requests=dice.randint(0, 50),
            input_tokens=tokens_in,
            cached_tokens=dice.randint(0, tokens_in),
            output_tokens=dice.randint(0, 10**7),
        )

    days = {}
    for number in range(1, 32):
        failed, instead = use(), use()
        failed.paid, instead.paid = amount(), amount()
        day = date(2026, 12, number)
        days[day] = DayFacts(
            day=day,
            answered=use(),
            failed=failed,
            instead=instead,
            cached_unknown=dice.choice([0, 0, 3]),
            token_costs=failed.paid + amount(),
            worked=GpuUse(seconds=1, paid=amount()),
            waited=GpuUse(seconds=1, paid=amount(-size)),
            unmeasured=GpuUse(seconds=1, paid=amount()),
        )
    made = [
        Made(activity, Month(2026, month), amount(-size))
        for month in range(1, 13)
        for activity in (Activity.TRAINING, Activity.GENERATION, Activity.EVALUATION)
    ]
    return LineFacts(
        line_id=line_id,
        month=Month(2026, 12),
        now=datetime(2027, 1, 1, tzinfo=UTC),
        baselines=(
            baseline(
                line_id,
                datetime(2026, 12, dice.randint(1, 31), tzinfo=UTC),
                rates=("2.00", dice.choice(["0.50", None, "2.00"]), "10.00"),
                cached_share=dice.choice(["0", "0.4", "0.333333", "1"]),
            ),
        ),
        days=days,
        made=made,
        spread_months=dice.randint(1, 24),
    )


def test_gross_minus_the_deductions_is_the_net_saving_exactly() -> None:
    dice = random.Random(3)
    savings = []
    for number in range(300):
        facts = some_facts(dice, f"line-{number}")
        found = work_out(facts)
        saving = found.saving
        assert saving.state is SavingState.REPORTED
        assert saving.old_cost and saving.answers_cost and saving.gross and saving.net
        known = [it.amount for it in saving.deductions if it.amount is not None]
        assert saving.gross == saving.old_cost - saving.answers_cost
        assert saving.net.total_picos == saving.gross.total_picos - sum(
            it.total_picos for it in known
        )
        # and it is the real one, up to half a cent for each rounded line of the statement
        exact = sum(it.net for it in found.days) - sum(it.part for it in found.made)
        assert abs(saving.net.total_picos - exact) <= (len(known) + 2) * CENT // 2
        savings.append(saving)
    [total] = add_up(savings)
    assert total.net.total_picos == total.gross.total_picos - sum(
        amount.total_picos for _, amount in total.deductions if amount
    )
    assert total.lines == 300


def test_the_net_saving_does_not_depend_on_what_was_measured() -> None:
    """The same costs and answers, once told apart and once not."""
    dice = random.Random(8)
    for number in range(50):
        facts = some_facts(dice, f"line-{number}")
        told_apart = work_out(facts)
        for day in facts.days.values():
            day.cached_unknown = 1
            for gpus in (day.worked, day.waited):
                day.unmeasured.paid.update(gpus.paid)
                gpus.paid.clear()
        lumped = work_out(facts)
        assert sum(it.net for it in told_apart.days) == sum(it.net for it in lumped.days)
