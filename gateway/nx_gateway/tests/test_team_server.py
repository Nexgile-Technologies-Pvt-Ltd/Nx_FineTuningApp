"""What a gateway on a team server needs: traces of the customer (NFR-14), and an end without a
lost request when a new version takes over."""

from __future__ import annotations

import asyncio
import json
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import httpx2
import pytest

from nx_gateway.control import Control
from nx_gateway.public import PublicApp
from nx_gateway.runtime import SettingsFile

from .conftest import KEY, Gateway, Models, request, target
from .standin import StandIn

pytestmark = pytest.mark.anyio

TOKEN = "sample-control-token"
TRACE, PARENT = "4bf92f3577b34da6a3ce929d0e0e4736", "00f067aa0ba902b7"

# Traces


async def test_a_request_belongs_to_the_trace_of_its_caller(
    gateway: Gateway, standin: StandIn
) -> None:
    await gateway.ask(headers={"traceparent": f"00-{TRACE}-{PARENT}-01"})
    [entry] = await gateway.entries()
    assert (entry["trace_id"], entry["parent_span_id"]) == (TRACE, PARENT)
    [asked] = entry["asked"]
    assert asked["target_id"] == "target-1" and "error_code" not in asked
    assert 0 <= asked["after_ms"] <= asked["total_ms"] + asked["after_ms"] <= entry["total_ms"]
    assert standin.headers[0]["traceparent"] == f"00-{TRACE}-{asked['span_id']}-01"
    assert len({asked["span_id"], entry["span_id"], PARENT}) == 3


@pytest.mark.parametrize(
    "sent",
    [
        None,
        "",
        "sample",
        f"00-{TRACE}-{PARENT}",
        f"ff-{TRACE}-{PARENT}-01",
        f"00-{'0' * 32}-{PARENT}-01",
        f"00-{TRACE}-{'0' * 16}-01",
        f"00-{TRACE.upper()}-{PARENT}-01",
    ],
)
async def test_without_a_readable_trace_the_request_starts_one(
    gateway: Gateway, standin: StandIn, sent: str | None
) -> None:
    await gateway.ask(headers={} if sent is None else {"traceparent": sent})
    [entry] = await gateway.entries()
    assert entry["parent_span_id"] is None
    assert entry["trace_id"] == entry["id"].replace("-", "")
    assert standin.headers[0]["traceparent"].split("-")[1] == entry["trace_id"]


async def test_each_model_that_was_asked_is_a_step_of_its_own(
    gateway: Gateway, standin: StandIn, models: Models
) -> None:
    second, address = await models.start("sample-second-model")
    first = gateway.document["targets"][0] | {"proofs": [{"task": "claims"}]}
    gateway.change(
        targets=[first, target("target-2", address, kind="frontier", version_id=None)],
        agents=[a | {"target_id": "target-2"} for a in gateway.document["agents"]],
        fallback={"first_wait_seconds": 0.01, "longest_wait_seconds": 0.02},
        policy={
            "version_id": "policy-1",
            "number": 1,
            "tasks": ["claims"],
            "rules": [{"id": "rule-1", "name": "Sample rule", "candidates": ["target-1"]}],
        },
    )
    standin.plan.status = 500
    await gateway.ask(model="claims")
    [entry] = await gateway.entries()
    *failed, answered = entry["asked"]
    assert failed and {step["target_id"] for step in failed} == {"target-1"}
    assert {step["error_code"] for step in failed} == {"router.model_failed"}
    assert answered["target_id"] == "target-2" and "error_code" not in answered
    sent = [seen["traceparent"].split("-")[2] for seen in (*standin.headers, *second.headers)]
    assert sent == [step["span_id"] for step in entry["asked"]]


# Callers that hang up as soon as they have everything


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("end_mark", [True, False])
async def test_a_caller_who_has_the_whole_answer_did_not_leave(
    gateway: Gateway, standin: StandIn, stream: bool, end_mark: bool
) -> None:
    standin.plan.end_mark = end_mark
    over = asyncio.Event()
    body = [{"type": "http.request", "body": json.dumps(request(stream=stream)).encode()}]

    async def receive() -> dict[str, Any]:
        if body:
            return body.pop()
        await over.wait()
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        data = message.get("body", b"")
        if message["type"] == "http.response.body" and (b"[DONE]" in data or not stream):
            over.set()
            # The gateway hears of it before it can do anything else.
            await asyncio.sleep(0.02)

    scope = {
        "type": "http",
        "method": "POST",
        "path": gateway.path,
        "headers": [(b"authorization", f"Bearer {KEY}".encode()), (b"host", b"127.0.0.1")],
        "client": ("127.0.0.1", 50_000),
    }
    await PublicApp(gateway.runtime)(scope, receive, send)
    [entry] = await gateway.entries()
    assert entry["result"] == "answered" and entry["output_tokens"] == 5


# A new version takes over


async def test_a_gateway_that_leaves_still_answers_and_ends_each_connection(
    gateway: Gateway, tmp_path: Path
) -> None:
    assert "connection" not in (await gateway.ask()).headers
    file = SettingsFile(tmp_path / "settings.json", TOKEN)
    control = Control(gateway.runtime, gateway.listener, file, TOKEN)
    transport = httpx2.ASGITransport(app=control.app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://control") as client:
        assert (await client.post("/control/leave")).status_code == 401
        assert "connection" not in (await gateway.ask()).headers
        client.headers["authorization"] = f"Bearer {TOKEN}"
        assert (await client.post("/control/leave")).json() == {"leaving": True}
    for stream in (False, True):
        answer = await gateway.ask(stream=stream)
        assert answer.status_code == 200 and answer.headers["connection"] == "close"
    refused = await gateway.ask(headers={"authorization": "Bearer wrong"})
    assert refused.status_code == 401 and refused.headers["connection"] == "close"
