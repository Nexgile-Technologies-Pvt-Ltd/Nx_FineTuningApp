"""What a distillation will cost: the answers of the teacher and the training in one sum.

The teacher's part is a range. Nobody knows yet how long its answers are, so the upper end takes
the longest allowed answer for every prompt. The budget is checked with the upper end, because
the ledger holds the same amount before each call.

A teacher on a GPU that is paid by the hour has no range. Its price for an hour is known, and
how many hours it needs is not, because that depends on the server. The budget stops it.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from nx_engine.contracts.catalogue import ModelEntry, ModelKind
from nx_engine.contracts.compute import Compute, ComputeError, Estimate, Method, Workload
from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.distill import Distillation, DistilSpec
from nx_engine.contracts.evaluation import AnswerSettings, TestSet
from nx_engine.contracts.llm import ModelRoute, Place
from nx_engine.contracts.pricing import (
    GpuUsage,
    Money,
    PathKind,
    Pricing,
    PurchasePath,
    TokenUsage,
    gpu_cost,
    token_cost,
)

from .experts import ExpertSummary
from .ordinary import Labelled
from .sets import Sizes
from .teacher import REASONING_ROOM

SHORT_ANSWER = 8
"""The lower end counts with answers of one eighth of the longest one (proposed)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TeacherEstimate:
    prompts: int
    answers: int
    input_tokens: int
    low_output_tokens: int
    high_output_tokens: int
    low: Money | None
    high: Money | None
    """None means that nobody knows the price, or how long a teacher by the hour needs."""

    basis: str
    hourly: Money | None = None
    """What an hour of its GPUs costs. None for a price for each token, and for a free GPU."""

    def covers(self, money: Money) -> int:
        """How many of the prompts this amount pays for, whatever the answers turn out to be."""
        if self.high is None or self.high.total_picos == 0 or self.high <= money:
            return self.prompts if self.high is not None else 0
        return max(0, money.total_picos * self.prompts // self.high.total_picos)


def together(parts: Sequence[TeacherEstimate], currency: str) -> TeacherEstimate:
    """The teachers of one run as one. `currency` is the one of the budget: a teacher with a price
    in another one decides, because then the budget cannot be kept."""
    if len(parts) == 1:
        return parts[0]
    low, high = _sum([one.low for one in parts]), _sum([one.high for one in parts])
    hours = [one.hourly for one in parts if one.hourly is not None and one.hourly.total_picos]
    prices = [one.high for one in parts if one.high is not None and one.high.total_picos]
    if other := next((it for it in [*hours, *prices] if it.currency != currency), None):
        low, high = (None, None) if hours else (other, other)
        hours = [other] if hours else []
    return TeacherEstimate(
        prompts=sum(one.prompts for one in parts),
        answers=sum(one.answers for one in parts),
        input_tokens=sum(one.input_tokens for one in parts),
        low_output_tokens=sum(one.low_output_tokens for one in parts),
        high_output_tokens=sum(one.high_output_tokens for one in parts),
        low=low,
        high=high,
        basis=" ".join(dict.fromkeys(one.basis for one in parts)),
        hourly=max(hours, key=lambda it: it.total_picos, default=None)
        or next((one.hourly for one in parts if one.hourly is not None), None),
    )


def _sum(parts: Sequence[Money | None]) -> Money | None:
    """None when one of them is not known, and when they are in different currencies."""
    known = [part for part in parts if part is not None]
    paid = [part for part in known if part.total_picos]
    if len(known) < len(parts) or len({part.currency for part in paid}) > 1:
        return None
    return sum(paid[1:], start=paid[0]) if paid else next(iter(known), None)


HOSTED_REASONING = 4096
"""Tokens that `llm` allows a hosted model for reasoning steps when nobody asks for them."""


def teacher_estimate(
    choice: Distillation,
    sizes: Sizes,
    teacher: ModelEntry,
    route: ModelRoute,
    pricing: Pricing,
    now: datetime,
) -> TeacherEstimate:
    if choice.is_on_policy:
        return _it_only_scores(sizes)
    answers = sizes.count * choice.answers_per_prompt
    shown = sizes.tokens + (sizes.passage_tokens if choice.show_passages else 0)
    tokens_in = shown * choice.answers_per_prompt
    low_out = math.ceil(answers * choice.longest_answer / SHORT_ANSWER)
    # A teacher is paid for its reasoning steps too, whether somebody keeps them or not.
    steps = REASONING_ROOM if choice.keep_reasoning else 0
    if teacher.kind is ModelKind.HOSTED:
        steps = max(steps, HOSTED_REASONING)
    high_out = answers * (choice.longest_answer + steps)
    price = _price(teacher.id, route, answers, tokens_in, low_out, high_out, pricing, now)
    return TeacherEstimate(
        prompts=sizes.count,
        answers=answers,
        input_tokens=tokens_in,
        low_output_tokens=low_out,
        high_output_tokens=high_out,
        low=price.low,
        high=price.high,
        basis=price.basis,
        hourly=price.hourly,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class TeacherTest:
    """What the teacher's answers to the test set cost, before it writes anything."""

    cases: int
    low: Money | None
    high: Money | None
    basis: str
    by_the_hour: bool = False


def teacher_test(
    test_set: TestSet,
    teacher: ModelEntry,
    sizes: Sizes,
    route: ModelRoute,
    pricing: Pricing,
    now: datetime,
) -> TeacherTest:
    """`evaluation` tells no module how long its questions are. So the estimate takes them to be
    as long as the prompts, which ask for the same task."""
    cases, longest = test_set.open_cases, AnswerSettings().max_output_tokens
    tokens_in = math.ceil(cases * sizes.tokens / max(sizes.count, 1))
    steps = HOSTED_REASONING if teacher.kind is ModelKind.HOSTED else 0
    low_out, high_out = math.ceil(cases * longest / SHORT_ANSWER), cases * (longest + steps)
    price = _price(teacher.id, route, cases, tokens_in, low_out, high_out, pricing, now)
    return TeacherTest(
        cases=cases,
        low=price.low,
        high=price.high,
        basis=price.basis,
        by_the_hour=price.hourly is not None,
    )


def tests_together(parts: Sequence[TeacherTest]) -> TeacherTest:
    """Every teacher answers the whole test set."""
    if len(parts) == 1:
        return parts[0]
    return TeacherTest(
        cases=sum(one.cases for one in parts),
        low=_sum([one.low for one in parts]),
        high=_sum([one.high for one in parts]),
        basis=" ".join(dict.fromkeys(one.basis for one in parts)),
        by_the_hour=any(one.by_the_hour for one in parts),
    )


def _it_only_scores(sizes: Sizes) -> TeacherEstimate:
    """In on-policy distillation the teacher works in the same program as the training."""
    free = Money.zero("USD")
    return TeacherEstimate(
        prompts=sizes.count,
        answers=0,
        input_tokens=0,
        low_output_tokens=0,
        high_output_tokens=0,
        low=free,
        high=free,
        basis="The teacher scores the answers during the training, so its time is part of the "
        "training.",
    )


@dataclass(frozen=True, slots=True)
class _Price:
    basis: str
    low: Money | None = None
    high: Money | None = None
    hourly: Money | None = None


def _price(
    model_id: str,
    route: ModelRoute,
    answers: int,
    tokens_in: int,
    low_out: int,
    high_out: int,
    pricing: Pricing,
    now: datetime,
) -> _Price:
    if route.place is Place.NOWHERE or route.price_path is None:
        return _Price("Nothing can run this teacher yet.")
    if PurchasePath.parse(route.price_path).kind is PathKind.OWN_GPU:
        return _price_of_an_hour(route, route.price_path, pricing, now)
    answer = pricing.price(model_id, route.price_path, now)
    if answer.price is None:
        return _Price(f"{answer.reason} {answer.next_step}".strip())
    price = answer.price

    def cost(tokens_out: int) -> Money:
        if not answers:
            return Money.zero(price.currency)
        use = TokenUsage(input_tokens=tokens_in, output_tokens=tokens_out, requests=answers)
        return token_cost(price, use).amount

    basis = f"The price in the price book, read on {price.read_on.isoformat()}."
    if answer.needs_check:
        basis += CHECK
    return _Price(basis, cost(low_out), cost(high_out))


CHECK = " Check this price, because it was read long ago."


def _price_of_an_hour(route: ModelRoute, path: str, pricing: Pricing, now: datetime) -> _Price:
    here = path == THIS_COMPUTER
    answer = pricing.gpu_price(route.gpu, path, now) if route.gpu else None
    if answer is None or answer.price is None:
        if here:
            free = Money.zero("USD")
            basis = "It runs on this computer, and a GPU here costs nothing extra."
            return _Price(basis, free, free)
        if answer is None:
            return _Price("Nobody has said which GPU this teacher runs on.")
        return _Price(f"{answer.reason} {answer.next_step}".strip())
    hour = gpu_cost(answer.price, GpuUsage(route.gpu_count, 3600)).amount
    gpus = f"{route.gpu_count} × {route.gpu}" if route.gpu_count > 1 else f"{route.gpu}"
    basis = (
        f"{hour.show()} for an hour of {gpus}, read on {answer.price.read_on.isoformat()} in the "
        "price book. Nobody knows yet how many hours it needs."
    )
    if answer.needs_check:
        basis += CHECK
    return _Price(basis, hourly=hour)


def training_estimate(
    spec: DistilSpec,
    student: ModelEntry,
    sizes: Sizes,
    experts: ExpertSummary | None,
    compute: Compute,
    target_id: str,
    *,
    teacher: ModelEntry,
) -> Estimate | None:
    """Memory, time and cost of the training on the answers. None when `compute` cannot say. A
    teacher that scores the answers is on the same GPU."""
    choice = spec.distillation
    answer = choice.longest_answer + (REASONING_ROOM if choice.keep_reasoning else 0)
    rows = sizes.count * choice.answers_per_prompt
    tokens = (sizes.tokens + sizes.count * answer) * choice.answers_per_prompt
    longest = sizes.longest_tokens + answer
    if experts is not None and choice.experts is not None:
        rows += experts.count * choice.experts.weight
        tokens += experts.tokens * choice.experts.weight
        longest = max(longest, experts.longest_tokens)
    together = {}
    if choice.on_policy is not None:
        if (size := teacher.shape()) is None:
            return None
        together = {"teacher": size, "teacher_bits": choice.on_policy.teacher_bits}
    return _training(spec, student, rows, tokens, longest, compute, target_id, **together)


def ordinary_estimate(
    spec: DistilSpec, student: ModelEntry, labelled: Labelled, compute: Compute, target_id: str
) -> Estimate | None:
    """The same for the ordinary fine-tune, on the answers of people."""
    return _training(
        spec,
        student,
        labelled.rows,
        labelled.tokens,
        labelled.longest_tokens,
        compute,
        target_id,
    )


def _training(
    spec: DistilSpec,
    student: ModelEntry,
    rows: int,
    tokens: int,
    longest: int,
    compute: Compute,
    target_id: str,
    **together: Any,
) -> Estimate | None:
    shape = student.shape()
    if shape is None:
        return None
    settings = spec.run.stages[0].settings
    longest = min(settings.max_length, longest)
    average = min(longest, tokens // max(rows, 1))
    methods = {16: Method.LORA, 8: Method.QLORA_8BIT, 4: Method.QLORA_4BIT}
    try:
        return compute.estimate(
            Workload(
                model=shape,
                method=methods[spec.run.precision.weights_bits],
                weight_bits=spec.run.precision.weights_bits,
                adapter_rank=spec.run.adapter.rank,
                batch_size=settings.batch_size,
                gradient_accumulation=settings.gradient_accumulation,
                rows=rows,
                epochs=settings.epochs,
                average_tokens=average,
                longest_tokens=longest,
                gradient_checkpointing=settings.gradient_checkpointing,
                checkpoints_kept=spec.run.checkpoints.keep,
                **together,
            ),
            target_id,
        )
    except ComputeError:
        return None
