"""The engine asks one model for a test of its own, on the way of a real request."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import httpx2
import pytest

from nx_gateway.ask import ask
from nx_gateway.control import Control
from nx_gateway.errors import GatewayError
from nx_gateway.runtime import SettingsFile

from .conftest import SERVICE_KEY, Gateway
from .standin import ANSWER, StandIn

pytestmark = pytest.mark.anyio

QUESTION: dict[str, Any] = {
    "messages": [{"role": "user", "content": "Sample: is this covered?"}],
    "max_tokens": 50,
}


async def test_the_answer_comes_with_its_confidence_and_is_not_in_the_log(
    gateway: Gateway, model: tuple[StandIn, str]
) -> None:
    model[0].plan.logprob = math.log(0.8)
    told = await ask(gateway.runtime, "target-1", QUESTION | {"stream": True})
    assert told.text == "".join(ANSWER)
    assert told.confidence == pytest.approx(0.8)
    assert (told.input_tokens, told.output_tokens, told.usage_estimated) == (12, 5, False)
    assert told.total_ms > 0
    (sent,) = model[0].requests
    assert (sent["max_tokens"], sent["logprobs"], "stream" in sent) == (50, True, False)
    assert gateway.runtime.log.waiting == 0
    assert not gateway.runtime.in_flight


async def test_a_service_without_confidence_is_asked_once_more_and_then_known(
    gateway: Gateway, model: tuple[StandIn, str]
) -> None:
    model[0].plan.refuses_logprobs = 400
    for asked in (2, 3):
        told = await ask(gateway.runtime, "target-1", QUESTION)
        assert (told.text, told.confidence) == ("".join(ANSWER), None)
        assert len(model[0].requests) == asked


async def test_a_model_that_may_not_answer_is_not_asked(
    gateway: Gateway, model: tuple[StandIn, str]
) -> None:
    gateway.change_target(refusal={"code": "router.licence_refused", "reason": "Sample reason."})
    with pytest.raises(GatewayError, match="Sample reason") as refused:
        await ask(gateway.runtime, "target-1", QUESTION)
    assert refused.value.code == "router.licence_refused"
    with pytest.raises(GatewayError, match="does not know this model"):
        await ask(gateway.runtime, "target-9", QUESTION)
    assert model[0].requests == []
    assert not gateway.runtime.in_flight


async def test_a_model_that_is_too_slow_ends_at_the_time_limit(
    gateway: Gateway, model: tuple[StandIn, str]
) -> None:
    gateway.change(timeouts={"total_seconds": 0.2})
    model[0].plan.wait_seconds = 5
    with pytest.raises(GatewayError, match=r"within 0\.2 seconds") as late:
        await ask(gateway.runtime, "target-1", QUESTION)
    assert late.value.code == "router.time_limit"
    assert not gateway.runtime.in_flight


async def test_only_the_engine_can_ask_this_way(
    gateway: Gateway, model: tuple[StandIn, str], tmp_path: Path
) -> None:
    file = SettingsFile(tmp_path / "settings.json", "sample-control-token")
    control = Control(gateway.runtime, gateway.listener, file, "sample-control-token")
    transport = httpx2.ASGITransport(app=control.app())
    body = {"target_id": "target-1", "payload": QUESTION}
    async with httpx2.AsyncClient(transport=transport, base_url="http://control") as client:
        assert (await client.post("/control/ask", json=body)).status_code == 401
        client.headers["authorization"] = "Bearer sample-control-token"
        assert (await client.post("/control/ask", json={"payload": []})).status_code == 400
        assert model[0].requests == []
        told = (await client.post("/control/ask", json=body)).json()
        assert told["text"] == "".join(ANSWER)

        # What a service writes about its key does not come through.
        gateway.change_target(secret="sample/service")
        model[0].plan.status = 400
        model[0].plan.error_body = f'{{"error": {{"message": "Bad {SERVICE_KEY}"}}}}'.encode()
        answer = await client.post("/control/ask", json=body)
        assert answer.status_code == 400
        assert SERVICE_KEY not in answer.text
