"""The teacher and the training in one sum, and what the budget says to it.

The money for the training is set aside first, because the training comes last. What is left is
the hard limit for the teacher.
"""

from __future__ import annotations

from collections.abc import Iterable
from functools import reduce

from pydantic import BaseModel, ConfigDict

from nx_engine.contracts.compute import LOCAL_TARGET_ID, Estimate
from nx_engine.contracts.distill import Distillation
from nx_engine.contracts.pricing import Money
from nx_engine.core.types import BigInt

from .estimate import TeacherEstimate, TeacherTest
from .sets import Sizes


class Answer(BaseModel):
    """Part of an answer of the API."""

    model_config = ConfigDict(frozen=True)


class DistilProblem(Answer):
    """Why it cannot start, and what to do."""

    code: str
    detail: str
    next_step: str


class CostRange(Answer):
    """None means that nobody knows it, or that it is paid by the hour and nobody knows how many
    hours it takes. `basis` says which."""

    low_micros: BigInt | None
    high_micros: BigInt | None
    currency: str | None
    basis: str


class TeacherPart(Answer):
    prompts: int
    answers: int
    input_tokens: BigInt
    low_output_tokens: BigInt
    high_output_tokens: BigInt
    cost: CostRange
    by_the_hour: bool = False
    """Its GPU has a price for an hour. The budget then says when it stops."""


class TeacherTestPart(Answer):
    """The teacher answers the test set first. `evaluation` pays for it, and not the budget."""

    cases: int
    cost: CostRange
    by_the_hour: bool = False


class TrainingPart(Answer):
    rows: int
    fit: str | None
    headline: str | None
    memory_bytes: BigInt | None
    memory_limit_bytes: BigInt | None
    low_seconds: int | None
    high_seconds: int | None
    time_basis: str
    cost: CostRange


class BudgetPart(Answer):
    amount_micros: BigInt
    currency: str
    covers_all: bool | None
    """None when a price is unknown."""
    covers_prompts: int | None
    """How many prompts it pays for in every case, after the training was paid."""
    needed: str | None
    """What would cover all of them, as text for the field, such as "31.20"."""


class DistilEstimate(Answer):
    """One estimate for the whole run."""

    test: TeacherTestPart | None = None
    """None for a repair, whose teacher did the test before, and for runs from before this was
    estimated."""
    teacher: TeacherPart
    training: TrainingPart
    ordinary: TrainingPart | None = None
    """The second training, for the comparison. None when there is none."""
    total: CostRange
    budget: BudgetPart


def estimate_of(
    choice: Distillation,
    sizes: Sizes,
    costs: TeacherEstimate,
    training: Estimate | None,
    expert_rows: int = 0,
    ordinary: Estimate | None = None,
    ordinary_rows: int | None = None,
    test: TeacherTest | None = None,
) -> DistilEstimate:
    """`ordinary_rows` is set when there is an ordinary fine-tune beside the student. The sum has
    the test of the teacher in it. The budget has not: it pays for answers and trainings."""
    budget = choice.budget.money
    train_low, train_high, basis = _training_money(training, budget.currency)
    lows, highs = [costs.low, train_low], [costs.high, train_high]
    second = None
    if ordinary_rows is not None:
        more_low, more_high, more_basis = _training_money(ordinary, budget.currency)
        second = _training_part(ordinary, ordinary_rows, range_of(more_low, more_high, more_basis))
        lows.append(more_low)
        highs.append(more_high)
    left = _left_for_the_teacher(budget, _paid_parts(highs[1:], budget.currency))
    if test is not None:
        lows.append(test.low)
        highs.append(test.high)
    known = [part for part in highs if part is not None]
    one_currency = len({part.currency for part in known if part.total_picos}) <= 1
    total_low = total_high = None
    if len(known) == len(highs) and one_currency:
        total_high, total_low = reduce(_add, highs), reduce(_add, lows)
    comparable = costs.high is not None and (
        costs.high.currency == budget.currency or costs.high.total_picos == 0
    )
    covers = None
    if comparable and costs.high is not None:
        covers = costs.prompts if costs.high.total_picos == 0 else costs.covers(left)
    needed = None
    if covers is not None and covers < costs.prompts and costs.high is not None:
        needed = _next_hundredth(costs.high + (budget - left))
    return DistilEstimate(
        test=None
        if test is None
        else TeacherTestPart(
            cases=test.cases,
            cost=range_of(test.low, test.high, test.basis),
            by_the_hour=test.by_the_hour,
        ),
        teacher=TeacherPart(
            prompts=costs.prompts,
            answers=costs.answers,
            input_tokens=costs.input_tokens,
            low_output_tokens=costs.low_output_tokens,
            high_output_tokens=costs.high_output_tokens,
            cost=range_of(costs.low, costs.high, costs.basis),
            by_the_hour=costs.hourly is not None,
        ),
        training=_training_part(
            training,
            sizes.count * choice.answers_per_prompt + expert_rows,
            range_of(train_low, train_high, basis),
        ),
        ordinary=second,
        total=range_of(
            total_low,
            total_high,
            _about_the_total(
                known=total_high is not None,
                hourly=costs.hourly is not None,
                two=second is not None,
                scores=choice.is_on_policy,
            ),
        ),
        budget=BudgetPart(
            amount_micros=budget.micros,
            currency=budget.currency,
            covers_all=None if covers is None else covers >= costs.prompts,
            covers_prompts=covers,
            needed=needed,
        ),
    )


TESTS_ON_TOP = "The tests of the student come on top."


def _about_the_total(*, known: bool, hourly: bool, two: bool, scores: bool) -> str:
    if known and scores:
        return f"The teacher works during the training of the student. {TESTS_ON_TOP}"
    if known and two:
        return f"Teacher and both trainings together. {TESTS_ON_TOP}"
    if known:
        return f"Teacher and training together. {TESTS_ON_TOP}"
    if hourly:
        return "The teacher is paid by the hour, so the sum is not known before."
    return "One of the parts has no known price."


def _training_part(training: Estimate | None, rows: int, cost: CostRange) -> TrainingPart:
    return TrainingPart(
        rows=rows,
        fit=training.fit.value if training else None,
        headline=training.headline if training else None,
        memory_bytes=training.memory_bytes if training else None,
        memory_limit_bytes=training.memory_limit_bytes if training else None,
        low_seconds=training.time.low_seconds if training else None,
        high_seconds=training.time.high_seconds if training else None,
        time_basis=training.time.basis if training else "unknown",
        cost=cost,
    )


def _paid_parts(parts: Iterable[Money | None], currency: str) -> Money | None:
    """What the trainings cost together, as far as that is known. None when it is not."""
    known = [part for part in parts if part is not None and part.total_picos]
    if any(part.currency != currency for part in known):
        return known[0]
    return sum(known, start=Money.zero(currency))


def _training_money(
    training: Estimate | None, currency: str
) -> tuple[Money | None, Money | None, str]:
    """What the training costs. A GPU in this computer without a price costs nothing."""
    if training is None:
        return None, None, "Nobody knows it yet."
    cost = training.cost
    if cost.high_micros is not None and cost.currency is not None:
        low = Money(cost.low_micros or 0, cost.currency)
        return low, Money(cost.high_micros, cost.currency), cost.basis
    if training.target_id == LOCAL_TARGET_ID:
        free = Money.zero(currency)
        return free, free, "It runs on this computer, and a GPU here costs nothing extra."
    return None, None, cost.basis


def _left_for_the_teacher(budget: Money, training: Money | None) -> Money:
    """The training comes last, so its money is set aside first."""
    if training is None or training.currency != budget.currency:
        return budget
    return budget - training if training <= budget else Money.zero(budget.currency)


def _add(first: Money | None, second: Money | None) -> Money | None:
    """The currency of a part that costs nothing does not matter."""
    if first is None or second is None:
        return None
    if first.total_picos == 0:
        return second
    return first if second.total_picos == 0 else first + second


def range_of(low: Money | None, high: Money | None, basis: str) -> CostRange:
    known = low is not None and high is not None
    return CostRange(
        low_micros=low.rounded().micros if low is not None and known else None,
        high_micros=high.rounded().micros if high is not None and known else None,
        currency=high.currency if high is not None and known else None,
        basis=basis,
    )


def budget_problem(
    choice: Distillation, costs: TeacherEstimate, estimate: DistilEstimate, *, accept_part: bool
) -> DistilProblem | None:
    budget = choice.budget.money
    if costs.hourly is not None:
        return _problem_by_the_hour(budget, costs.hourly, estimate)
    if costs.high is None:
        return DistilProblem(
            code="distill.price_unknown",
            detail=f"The price of this teacher is unknown, so the app cannot keep the budget. "
            f"{costs.basis}",
            next_step="Enter the price under Costs, in the price book.",
        )
    if costs.high.total_picos and costs.high.currency != budget.currency:
        return _other_currency(budget, costs.high)
    part = estimate.budget
    if part.covers_all and costs.high.total_picos == 0:
        return _problem_of_the_training(budget, estimate)
    if part.covers_all or part.covers_prompts is None:
        return None
    lowest = _add(costs.low, _training_high(estimate))
    if lowest is not None and lowest.currency == budget.currency and lowest <= budget:
        if accept_part:
            return None
        ways = (
            f"Choose a sample of {prompts_in_words(part.covers_prompts)}, or a budget of {part.needed} "
            f"{budget.currency}, or a shorter longest answer. "
            if part.covers_prompts
            else f"Choose a budget of {part.needed} {budget.currency}, or a shorter longest "
            "answer. "
        )
        return DistilProblem(
            code="distill.budget_covers_part",
            detail=f"If every answer is as long as you allow, {budget.show()} covers "
            f"{part.covers_prompts:,} of {prompts_in_words(costs.prompts)} and the training.",
            next_step=ways + "You can also start now. The run then stops and asks when the money "
            "is used up.",
        )
    return DistilProblem(
        code="distill.budget_too_small",
        detail=f"{budget.show()} is not enough for {prompts_in_words(costs.prompts)}, even when the "
        "answers are short.",
        next_step=(
            f"Choose a sample of {prompts_in_words(part.covers_prompts)}, or a budget of {part.needed} "
            f"{budget.currency}."
            if part.covers_prompts
            else f"Choose a budget of {part.needed} {budget.currency}."
        ),
    )


def _other_currency(budget: Money, price: Money) -> DistilProblem:
    return DistilProblem(
        code="distill.budget_currency",
        detail=f"The budget is in {budget.currency}, and the price of the teacher is in "
        f"{price.currency}.",
        next_step=f"Enter the budget in {price.currency}.",
    )


def _problem_by_the_hour(
    budget: Money, hourly: Money, estimate: DistilEstimate
) -> DistilProblem | None:
    """Nobody can say whether the budget covers everything. It has to cover something."""
    if hourly.total_picos and hourly.currency != budget.currency:
        return _other_currency(budget, hourly)
    if hourly.total_picos == 0 or left_for_the_teacher(budget, estimate).total_picos:
        return None
    return DistilProblem(
        code="distill.budget_too_small",
        detail=f"The training can cost all of {budget.show()}, so nothing is left for the teacher.",
        next_step="Choose a higher budget.",
    )


def _problem_of_the_training(budget: Money, estimate: DistilEstimate) -> DistilProblem | None:
    """The teacher costs nothing apart, and the training alone can cost more than the budget."""
    most = _training_high(estimate)
    if most is None or most.currency != budget.currency or most <= budget:
        return None
    needed = _next_hundredth(most)
    return DistilProblem(
        code="distill.budget_too_small",
        detail=f"The training can cost {most.show()}, and the budget is {budget.show()}.",
        next_step=f"Choose a budget of {needed} {budget.currency}, fewer prompts or fewer passes.",
    )


def _next_hundredth(money: Money) -> str:
    """Up to the next hundredth, so that the field takes it as it is."""
    cents = -(-money.total_picos // (10**10))
    return f"{cents // 100}.{cents % 100:02d}"


def left_for_the_teacher(budget: Money, estimate: DistilEstimate) -> Money:
    """What the teacher can use before the run stops and asks."""
    return _left_for_the_teacher(budget, _training_high(estimate))


def _training_high(estimate: DistilEstimate) -> Money | None:
    """Both trainings."""
    parts = [estimate.training, *([estimate.ordinary] if estimate.ordinary else [])]
    return _paid_parts(
        (
            Money(part.cost.high_micros, part.cost.currency)
            for part in parts
            if part.cost.high_micros is not None and part.cost.currency is not None
        ),
        estimate.budget.currency,
    )


def prompts_in_words(count: int) -> str:
    return "1 prompt" if count == 1 else f"{count:,} prompts"


def teacher_limit(choice: Distillation, estimate: DistilEstimate) -> Money | None:
    """What the teacher may cost at most. None when it costs nothing, and needs no limit."""
    cost = estimate.teacher.cost
    if cost.high_micros == 0:
        return None
    return left_for_the_teacher(choice.budget.money, estimate)
