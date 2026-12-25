"""Behind a gateway that the customer already has."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest

from nx_gateway import repeats
from nx_gateway.behind import MOST_SECONDS_APART, sign

from .conftest import KEY, Gateway, digest, request, until
from .standin import ANSWER, StandIn

pytestmark = pytest.mark.anyio

FRONT_KEY = "nx-sample-key-of-another-gateway"
FRONT = "/agents/front/v1/chat/completions"
TASK = "Prüfung der Schäden"
MARKER = "MARKER9X"


@pytest.fixture
def front(gateway: Gateway) -> Gateway:
    """The same gateway, with a third agent that passes on requests of the others."""
    gateway.document["agents"].append(
        {
            "id": "agent-front",
            "slug": "front",
            "name": "Sample: Gateway in front",
            "project_id": "project-1",
            "target_id": "target-1",
            "speaks_for": "all",
        }
    )
    key = {"id": "key-front", "agent_id": "agent-front", "digest": digest(FRONT_KEY)}
    gateway.document["keys"].append(key)
    gateway.document["policy"] = {
        "version_id": "policy-1",
        "number": 1,
        "tasks": [TASK],
    }
    gateway.change_target(proofs=[{"task": TASK, "evaluation_id": "run-1"}])
    return gateway


def signed(
    agent: str, task: str = "", *, key: str = FRONT_KEY, late: int = 0
) -> dict[bytes, bytes]:
    headers = {
        "authorization": f"Bearer {FRONT_KEY}",
        "x-nx-agent": agent,
        "x-nx-signature": sign(key, int(time.time()) - late, agent, task),
    }
    if task:
        headers["x-nx-task"] = task
    return {name.encode(): value.encode() for name, value in headers.items()}


async def pass_on(front: Gateway, headers: dict[bytes, bytes], **fields: Any) -> httpx2.Response:
    return await front.http.post(FRONT, json=request(**fields), headers=headers)


async def test_the_log_knows_the_agent_and_the_task(front: Gateway) -> None:
    answer = await pass_on(front, signed("service", TASK))
    assert answer.status_code == 200, answer.text
    (entry,) = await front.entries(1)
    assert (entry["agent_id"], entry["project_id"]) == ("agent-2", "project-2")
    assert (entry["task"], entry["key_id"]) == (TASK, "key-front")
    assert entry["details"]["passed_on_by"] == "Sample: Gateway in front"


async def test_without_a_name_it_speaks_for_itself(front: Gateway) -> None:
    """Such as a check of its own whether we are there, or a gateway that drops our headers."""
    answer = await pass_on(front, {b"authorization": f"Bearer {FRONT_KEY}".encode()})
    assert answer.status_code == 200
    (entry,) = await front.entries(1)
    assert entry["agent_id"] == "agent-front"


@pytest.mark.parametrize(
    ("wrong", "code"),
    [
        (lambda: {b"x-nx-signature": b""}, "router.signature_missing"),
        (lambda: {b"x-nx-signature": b"t=1,v1=abc"}, "router.signature_missing"),
        # An agent changes what the gateway has signed for it.
        (lambda: {b"x-nx-agent": b"claims"}, "router.signature_refused"),
        (lambda: {b"x-nx-task": b"Another task"}, "router.signature_refused"),
        (lambda: {b"x-nx-task": b""}, "router.signature_refused"),
        (lambda: signed("service", TASK, key=KEY), "router.signature_refused"),
        (lambda: signed("service", TASK, late=MOST_SECONDS_APART + 5), "router.signature_too_old"),
        (lambda: signed("service", TASK, late=-MOST_SECONDS_APART - 5), "router.signature_too_old"),
        (lambda: signed("nobody"), "router.agent_unknown"),
    ],
)
async def test_a_name_without_a_right_signature_is_refused(
    front: Gateway, standin: StandIn, wrong: Callable[[], dict[bytes, bytes]], code: str
) -> None:
    headers = signed("service", TASK) | wrong()
    if code == "router.agent_unknown":
        headers.pop(b"x-nx-task")
    answer = await pass_on(front, headers)
    assert answer.json()["error"]["code"] == code
    assert answer.status_code in (401, 403)
    assert standin.requests == []
    # The log shows it with the gateway in front, so that a person can find the mistake.
    (entry,) = await front.entries(1)
    assert (entry["agent_id"], entry["error_code"]) == ("agent-front", code)
    assert entry["result"] == "refused"


async def test_a_plain_agent_cannot_name_another_one(front: Gateway) -> None:
    headers = signed("service") | {b"authorization": f"Bearer {KEY}".encode()}
    answer = await front.http.post(front.path, json=request(), headers=headers)
    assert answer.status_code == 403
    assert answer.json()["error"]["code"] == "router.agent_is_no_gateway"


async def test_a_gateway_can_be_for_one_project_only(front: Gateway) -> None:
    front.document["agents"][-1]["speaks_for"] = "project"
    front.apply()
    assert (await pass_on(front, signed("claims"))).status_code == 200
    answer = await pass_on(front, signed("service"))
    assert answer.json()["error"]["code"] == "router.agent_unknown"


# The gateway in front sends a request again


def with_id(name: str = "request-1", agent: str = "claims") -> dict[bytes, bytes]:
    return signed(agent) | {b"idempotency-key": name.encode()}


@asynccontextmanager
async def slow(standin: StandIn) -> AsyncIterator[None]:
    standin.plan.piece_seconds = 0.05
    standin.plan.wait_seconds = 0.2
    yield
    standin.plan.piece_seconds = standin.plan.wait_seconds = 0


@pytest.mark.parametrize("stream", [False, True])
async def test_a_second_request_gets_the_same_answer(
    front: Gateway, standin: StandIn, stream: bool
) -> None:
    async with slow(standin):
        first = asyncio.create_task(pass_on(front, with_id(), stream=stream))
        await until(lambda: standin.open == 1)
        during = asyncio.create_task(pass_on(front, with_id(), stream=stream))
        answers = [await first, await during]
    answers.append(await pass_on(front, with_id(), stream=stream))
    assert [a.status_code for a in answers] == [200] * 3
    assert len({a.content for a in answers}) == 1
    assert len({a.headers["x-nx-request-id"] for a in answers}) == 1
    assert [a.headers.get("x-nx-repeated") for a in answers] == [None, "true", "true"]
    # The model worked once, and the log has one entry with its cost.
    assert len(standin.requests) == 1
    (entry,) = await front.entries(1)
    assert entry["output_tokens"] == 5


async def test_the_model_goes_on_when_the_other_gateway_comes_back(
    front: Gateway, standin: StandIn
) -> None:
    """Its time limit was shorter than the answer took."""
    async with slow(standin):
        with pytest.raises(httpx2.ReadTimeout):
            await front.http.post(FRONT, json=request(), headers=with_id(), timeout=0.05)
        answer = await pass_on(front, with_id())
    assert answer.json()["choices"][0]["message"]["content"] == "".join(ANSWER)
    assert (len(standin.requests), standin.hung_up) == (1, 0)
    (entry,) = await front.entries(1)
    assert entry["result"] == "answered"


async def test_the_model_stops_when_nobody_comes_back(
    front: Gateway, standin: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repeats, "WAIT_SECONDS", 0.3)
    standin.plan.wait_seconds = 30
    with pytest.raises(httpx2.ReadTimeout):
        await front.http.post(FRONT, json=request(), headers=with_id(), timeout=0.1)
    assert standin.hung_up == 0
    await until(lambda: standin.hung_up == 1)
    (entry,) = await front.entries(1)
    assert entry["result"] == "cancelled"
    # The next one with this ID asks again.
    standin.plan.wait_seconds = 0
    assert (await pass_on(front, with_id())).status_code == 200


async def test_an_error_is_not_kept(front: Gateway, standin: StandIn) -> None:
    front.change(fallback={"repeats": 0})
    standin.plan.status = 500
    assert (await pass_on(front, with_id())).status_code == 502
    standin.plan.status = 200
    answer = await pass_on(front, with_id())
    assert (answer.status_code, answer.headers.get("x-nx-repeated")) == (200, None)
    await front.entries(2)


async def test_only_the_same_request_gets_the_same_answer(front: Gateway, standin: StandIn) -> None:
    other_text = [{"role": "user", "content": "Something else"}]
    await pass_on(front, with_id())
    for headers, fields in (
        (with_id("request-2"), {}),
        (with_id(agent="service"), {}),
        (with_id(), {"messages": other_text}),
        (signed("claims"), {}),
        (signed("claims"), {}),
    ):
        answer = await pass_on(front, headers, **fields)
        assert answer.headers.get("x-nx-repeated") is None
    assert len(standin.requests) == 6


async def test_an_agent_with_its_own_key_can_send_an_id_for_us(
    front: Gateway, standin: StandIn
) -> None:
    """The way for a gateway that cannot sign: it holds the key of each agent."""

    async def ask(name: str) -> str | None:
        headers = {name: "request-1"}
        answer = await front.http.post(front.path, json=request(), headers=headers)
        assert answer.status_code == 200
        repeated: str | None = answer.headers.get("x-nx-repeated")
        return repeated

    assert [await ask("x-nx-request-id") for _ in range(2)] == [None, "true"]
    assert len(standin.requests) == 1
    # This one may be there for another reason.
    assert [await ask("idempotency-key") for _ in range(2)] == [None, None]


async def test_answers_are_forgotten(
    front: Gateway, standin: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(repeats, "KEEP_SECONDS", 0.2)
    kept = front.runtime.repeats._answers
    await pass_on(front, with_id())
    assert len(kept) == 1
    await until(lambda: not kept)
    # Too much for the memory: the oldest one goes.
    monkeypatch.setattr(repeats, "KEEP_SECONDS", 60)
    one = next(iter([a.size for a in kept.values()]), 0)
    assert one == 0
    await pass_on(front, with_id("request-2"))
    size = next(iter(kept.values())).size
    monkeypatch.setattr(repeats, "MOST_BYTES", size * 2)
    await pass_on(front, with_id("request-3"))
    await pass_on(front, with_id("request-4"))
    assert len(kept) == 2
    await pass_on(front, with_id("request-2"))
    assert len(standin.requests) == 5


async def test_the_log_holds_no_text_of_a_shared_answer(front: Gateway) -> None:
    messages = [{"role": "user", "content": MARKER}]
    for _ in range(2):
        assert (await pass_on(front, with_id(MARKER), messages=messages)).status_code == 200
    assert MARKER not in json.dumps(await front.entries(1))
    assert ANSWER[-1] not in json.dumps(await front.entries(1))
