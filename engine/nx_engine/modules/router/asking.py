"""Asks one model a question for a test of the app, on the way that a real request takes.

The question goes through the gateway, so the checks of the licence and the address count,
and the answer comes with the same confidence value that a rule for hard cases uses. The
budgets are asked before, and the ledger gets what it cost.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from nx_gateway import settings as gateway
from nx_gateway.decide import price_at, rates_for

from nx_engine.contracts.cost import (
    Activity,
    CostEntry,
    CostScope,
    CostSource,
    SourceKind,
)
from nx_engine.contracts.pricing import Money, TokenUsage
from nx_engine.modules.router.elsewhere import paths_of
from nx_engine.modules.router.ledger import what_and_how
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.targets import Resolved, Targets

type Ask = Callable[[str, Mapping[str, Any]], dict[str, Any]]
"""``GatewayLink.ask``."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AskedFor:
    """The job that asks, for the ledger and the budgets."""

    job_id: str
    project_id: str | None
    line_id: str | None
    activity: Activity = Activity.EVALUATION


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelAnswer:
    text: str
    confidence: float | None
    """None: this model does not say it."""
    finish_reason: str | None
    input_tokens: int | None
    output_tokens: int | None
    total_ms: float


class Asking:
    def __init__(self, parts: Parts, targets: Targets, ask: Ask) -> None:
        self._parts = parts
        self._targets = targets
        self._ask = ask

    def ask(
        self,
        model: Resolved,
        messages: Sequence[Mapping[str, str]],
        *,
        key: str,
        asked_for: AskedFor,
        max_tokens: int,
    ) -> ModelAnswer:
        """``key`` belongs to this one question, so that it is paid once. Raises
        BudgetRefusedError, ModelGaveNoAnswerError and NoGatewayError."""
        target, cost, started_at = model.target, self._parts.cost, self._parts.clock()
        scope = CostScope(
            activity=asked_for.activity,
            project_id=asked_for.project_id,
            line_id=asked_for.line_id,
            job_id=asked_for.job_id,
        )
        most = self._most(target, messages, max_tokens)
        held = cost.reserve(scope, most, key=key, model=target.model_id)
        held.decision.require()
        assert held.id is not None
        try:
            told = self._ask(target.id, {"messages": list(messages), "max_tokens": max_tokens})
        except BaseException:
            cost.release(held.id)
            raise
        if told["input_tokens"] is None or told["output_tokens"] is None:
            cost.release(held.id)
        else:
            own_row = self._targets.row(target.id)
            elsewhere = paths_of(self._parts, [target.id]).get(target.id)
            item, path = what_and_how(target.id, target.version_id, own_row, elsewhere)
            usage = TokenUsage(told["input_tokens"], told["output_tokens"])
            entry = CostEntry(
                key=key,
                occurred_at=started_at,
                scope=scope,
                source=CostSource(SourceKind.JOB, asked_for.job_id),
                item=item,
                path=path,
                usage=usage,
                usage_estimated=told["usage_estimated"],
            )
            cost.settle(held.id, entry)
        names = ("text", "confidence", "finish_reason", "input_tokens", "output_tokens")
        return ModelAnswer(**{name: told[name] for name in names}, total_ms=told["total_ms"])

    def _most(
        self, target: gateway.Target, messages: Sequence[Mapping[str, str]], max_tokens: int
    ) -> Money | None:
        """What one question can cost at most. A token has at least one byte. None: the price
        is not known, and then a budget refuses it."""
        if target.adds_no_cost:
            return Money.zero("USD")
        if (price := price_at(target, self._parts.clock())) is None:
            return None
        given = sum(len(message["content"].encode()) + 16 for message in messages)
        rates = rates_for(price, given)
        picos = given * rates.input_micros + max_tokens * rates.output_micros
        return Money.from_picos(picos, price.currency)


def messages_of(prompt: str | None, case: Mapping[str, Any]) -> tuple[dict[str, str], ...]:
    """What the model gets in a test run of `evaluation`: the instruction, the conversation
    before, and the question."""
    messages = [{"role": "system", "content": prompt}] if prompt else []
    for turn in case.get("history") or ():
        messages.append({"role": str(turn["role"]), "content": str(turn["content"])})
    messages.append({"role": "user", "content": str(case["question"])})
    return tuple(messages)
