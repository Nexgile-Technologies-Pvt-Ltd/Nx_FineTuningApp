"""What a distillation will cost: the answers of the teacher and the training in one sum.

The teacher's part is a range. Nobody knows yet how long its answers are, so the upper end takes
the longest allowed answer for every prompt. The budget is checked with the upper end, because
the ledger holds the same amount before each call.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from nx_engine.contracts.catalogue import ModelEntry, ModelKind
from nx_engine.contracts.compute import Compute, ComputeError, Estimate, Method, Workload
from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.distill import Distillation, DistilSpec
from nx_engine.contracts.llm import ModelRoute, Place
from nx_engine.contracts.pricing import Money, Pricing, TokenUsage, token_cost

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
    """None means that nobody knows the price."""

    basis: str

    def covers(self, money: Money) -> int:
        """How many of the prompts this amount pays for, whatever the answers turn out to be."""
        if self.high is None or self.high.total_picos == 0 or self.high <= money:
            return self.prompts if self.high is not None else 0
        return max(0, money.total_picos * self.prompts // self.high.total_picos)


HOSTED_REASONING = 4096
"""Tokens that `llm` allows a hosted model for reasoning steps when nobody asks for them."""


def teacher_estimate(
    choice: Distillation,
    sizes: Sizes,
    kind: ModelKind,
    route: ModelRoute,
    pricing: Pricing,
    now: datetime,
) -> TeacherEstimate:
    answers = sizes.count * choice.answers_per_prompt
    shown = sizes.tokens + (sizes.passage_tokens if choice.show_passages else 0)
    tokens_in = shown * choice.answers_per_prompt
    low_out = math.ceil(answers * choice.longest_answer / SHORT_ANSWER)
    # A teacher is paid for its reasoning steps too, whether somebody keeps them or not.
    steps = REASONING_ROOM if choice.keep_reasoning else 0
    if kind is ModelKind.HOSTED:
        steps = max(steps, HOSTED_REASONING)
    high_out = answers * (choice.longest_answer + steps)
    low, high, basis = _price(
        choice.teacher.id, route, answers, tokens_in, low_out, high_out, pricing, now
    )
    return TeacherEstimate(
        prompts=sizes.count,
        answers=answers,
        input_tokens=tokens_in,
        low_output_tokens=low_out,
        high_output_tokens=high_out,
        low=low,
        high=high,
        basis=basis,
    )


def _price(
    model_id: str,
    route: ModelRoute,
    answers: int,
    tokens_in: int,
    low_out: int,
    high_out: int,
    pricing: Pricing,
    now: datetime,
) -> tuple[Money | None, Money | None, str]:
    if route.place is Place.NOWHERE or route.price_path is None:
        return None, None, "Nothing can run this teacher yet."
    if route.price_path == THIS_COMPUTER:
        free = Money.zero("USD")
        return free, free, "It runs on this computer, and a GPU here costs nothing extra."
    answer = pricing.price(model_id, route.price_path, now)
    if answer.price is None:
        return None, None, f"{answer.reason} {answer.next_step}".strip()
    price = answer.price

    def cost(tokens_out: int) -> Money:
        use = TokenUsage(input_tokens=tokens_in, output_tokens=tokens_out, requests=answers)
        return token_cost(price, use).amount

    basis = f"The price in the price book, read on {price.read_on.isoformat()}."
    if answer.needs_check:
        basis += " Check this price, because it was read long ago."
    return cost(low_out), cost(high_out), basis


def training_estimate(
    spec: DistilSpec,
    student: ModelEntry,
    sizes: Sizes,
    experts: ExpertSummary | None,
    compute: Compute,
    target_id: str,
) -> Estimate | None:
    """Memory, time and cost of the training on the answers. None when `compute` cannot say."""
    choice = spec.distillation
    answer = choice.longest_answer + (REASONING_ROOM if choice.keep_reasoning else 0)
    rows = sizes.count * choice.answers_per_prompt
    tokens = (sizes.tokens + sizes.count * answer) * choice.answers_per_prompt
    longest = sizes.longest_tokens + answer
    if experts is not None and choice.experts is not None:
        rows += experts.count * choice.experts.weight
        tokens += experts.tokens * choice.experts.weight
        longest = max(longest, experts.longest_tokens)
    return _training(spec, student, rows, tokens, longest, compute, target_id)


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
            ),
            target_id,
        )
    except ComputeError:
        return None
