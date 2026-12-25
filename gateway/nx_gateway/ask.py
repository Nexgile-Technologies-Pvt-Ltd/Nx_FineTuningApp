"""A question from the engine to one model, for a test of the app itself.

It takes the way that a request of an agent takes to this model, so it measures the same
thing: the same address, key, checks of the engine, and the same reading of the confidence.
It has no agent, and it is not in the decision log. The engine counts what it costs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from nx_gateway.attempt import CHAT, REFUSES_CONFIDENCE, Attempt, Message, Reply, asked_way
from nx_gateway.errors import GatewayError, model_error
from nx_gateway.ids import new_id
from nx_gateway.log import Entry
from nx_gateway.runtime import Runtime
from nx_gateway.settings import Target
from nx_gateway.signals import Answer
from nx_gateway.timing import Stopwatch


@dataclass(frozen=True, slots=True, kw_only=True)
class Told:
    text: str
    refused: bool
    finish_reason: str | None
    confidence: float | None
    """None: this model does not say it."""
    input_tokens: int | None
    cached_input_tokens: int | None
    output_tokens: int | None
    usage_estimated: bool
    total_ms: float


async def ask(runtime: Runtime, target_id: str, payload: Mapping[str, Any]) -> Told:
    """Raises a ``GatewayError`` when the model may not answer, or gives no answer."""
    target = next((t for t in runtime.settings.targets if t.id == target_id), None)
    if target is None or target.base_url is None or target.refusal is not None:
        reason = target.refusal.reason if target is not None and target.refusal else None
        raise model_error(
            target.refusal.code if target is not None and target.refusal else "router.no_model",
            reason or "The gateway does not know this model.",
            "Look at the model on the screen “Models” of the router.",
            status=409,
        )
    question = {name: value for name, value in payload.items() if name != "stream"}
    way = asked_way(target, streamed=False, has_tools=bool(question.get("tools")))
    seconds = runtime.settings.timeouts.total_seconds
    try:
        with runtime.answering(target):
            async with asyncio.timeout(seconds):
                if way in runtime.no_confidence:
                    return await _once(runtime, target, question, asks_confidence=False)
                try:
                    return await _once(runtime, target, question, asks_confidence=True)
                except GatewayError as error:
                    if error.code not in REFUSES_CONFIDENCE:
                        raise
                told = await _once(runtime, target, question, asks_confidence=False)
                runtime.no_confidence.add(way)
                return told
    except TimeoutError:
        raise model_error(
            "router.time_limit",
            f"The model “{target.name}” gave no whole answer within {seconds:g} seconds.",
            "Ask for a shorter answer, or raise the time limit in the policy.",
            status=504,
        ) from None


async def _once(
    runtime: Runtime, target: Target, question: dict[str, Any], *, asks_confidence: bool
) -> Told:
    entry = Entry(id=new_id(), at=datetime.now(UTC), operation=CHAT)
    watch, answer = Stopwatch(), Answer()
    attempt = Attempt(
        settings=runtime.settings,
        target=target,
        key=runtime.service_key(target),
        client=runtime.client_for(target),
        payload=question,
        entry=entry,
        reply=Reply(_nobody, entry.id, watch, runtime.masker),
        watch=watch,
        looks=True,
        asks_confidence=asks_confidence,
        holds=True,
        answer=answer,
    )
    await attempt.run()
    return Told(
        text=answer.text,
        refused=answer.refused,
        finish_reason=answer.finish_reason,
        confidence=answer.confidence,
        input_tokens=entry.input_tokens,
        cached_input_tokens=entry.cached_input_tokens,
        output_tokens=entry.output_tokens,
        usage_estimated=entry.usage_estimated,
        total_ms=watch.elapsed_ms(),
    )


async def _nobody(message: Message) -> None:
    raise AssertionError("Nobody waits for the parts of this answer.")
