"""The official OpenAI client works when only the address and the key change."""

from __future__ import annotations

import asyncio
from typing import Any

import openai
import pytest
from openai import OpenAI

from .conftest import KEY, OTHER_KEY, Gateway, Models, target
from .standin import ANSWER, StandIn

pytestmark = pytest.mark.anyio

HELLO: Any = [{"role": "user", "content": "Hello"}]
TOOLS: Any = [
    {
        "type": "function",
        "function": {
            "name": "find_claim",
            "description": "Sample tool",
            "parameters": {"type": "object", "properties": {"number": {"type": "string"}}},
        },
    }
]


async def test_an_answer(gateway: Gateway, standin: StandIn) -> None:
    answer = await gateway.openai.chat.completions.create(model="auto", messages=HELLO)
    assert answer.choices[0].message.content == "".join(ANSWER)
    assert answer.usage is not None
    assert answer.usage.prompt_tokens == 12
    assert standin.requests[0]["messages"] == HELLO
    assert standin.requests[0]["model"] == "sample-upstream-name"


async def test_a_stream(gateway: Gateway) -> None:
    stream = await gateway.openai.chat.completions.create(model="auto", messages=HELLO, stream=True)
    # A simple client reads choices[0] of every piece, so no piece may come without one.
    pieces = [chunk.choices[0].delta.content or "" async for chunk in stream]
    assert "".join(pieces) == "".join(ANSWER)
    assert len([p for p in pieces if p]) == len(ANSWER)


async def test_a_stream_with_the_token_count(gateway: Gateway) -> None:
    stream = await gateway.openai.chat.completions.create(
        model="auto", messages=HELLO, stream=True, stream_options={"include_usage": True}
    )
    counts = [chunk.usage async for chunk in stream if chunk.usage]
    assert [c.completion_tokens for c in counts] == [5]


async def test_the_blocking_client(gateway: Gateway) -> None:
    def ask() -> str:
        with OpenAI(base_url=str(gateway.openai.base_url), api_key=KEY) as client:
            answer = client.chat.completions.create(model="auto", messages=HELLO)
            return answer.choices[0].message.content or ""

    assert await asyncio.to_thread(ask) == "".join(ANSWER)


async def test_tool_calls(gateway: Gateway, standin: StandIn) -> None:
    standin.plan.tool_call = True
    answer = await gateway.openai.chat.completions.create(model="auto", messages=HELLO, tools=TOOLS)
    calls = answer.choices[0].message.tool_calls
    assert calls is not None
    assert calls[0].type == "function"
    assert calls[0].function.name == "find_claim"
    assert standin.requests[0]["tools"] == TOOLS


async def test_tool_calls_in_a_stream(gateway: Gateway, standin: StandIn) -> None:
    standin.plan.tool_call = True
    async with gateway.openai.chat.completions.stream(
        model="auto", messages=HELLO, tools=TOOLS
    ) as stream:
        answer = await stream.get_final_completion()
    calls = answer.choices[0].message.tool_calls
    assert calls is not None
    assert calls[0].function.arguments == '{"number": "sample-1"}'
    assert answer.choices[0].finish_reason == "tool_calls"


async def test_embeddings(gateway: Gateway) -> None:
    # The client asks for base64 by itself, and a service may answer with numbers.
    answer = await gateway.openai.embeddings.create(model="auto", input=["one", "three"])
    assert [row.embedding for row in answer.data] == [[0.5, 3.0], [0.5, 5.0]]


async def test_the_list_of_models(gateway: Gateway) -> None:
    assert [m.id async for m in gateway.openai.models.list()] == ["auto"]
    assert (await gateway.openai.models.retrieve("auto")).id == "auto"
    with pytest.raises(openai.NotFoundError):
        await gateway.openai.models.retrieve("nope")


async def test_a_wrong_key(gateway: Gateway) -> None:
    for key in ("nope", OTHER_KEY):
        with pytest.raises(openai.AuthenticationError) as caught:
            await gateway.openai.with_options(api_key=key).chat.completions.create(
                model="auto", messages=HELLO
            )
        assert caught.value.code == "router.key_refused"
        assert key not in str(caught.value)


async def test_the_model_changes_and_the_agent_does_not(
    gateway: Gateway, standin: StandIn, models: Models
) -> None:
    ask = gateway.openai.chat.completions.create
    assert (await ask(model="auto", messages=HELLO)).model == "sample-model"
    new, base_url = await models.start("sample-new-model")
    gateway.document["targets"].append(target("target-2", base_url))
    gateway.document["agents"][0]["target_id"] = "target-2"
    gateway.apply()
    assert (await ask(model="auto", messages=HELLO)).model == "sample-new-model"
    assert (len(standin.requests), len(new.requests)) == (1, 1)


async def test_the_model_stops_in_the_middle(gateway: Gateway, standin: StandIn) -> None:
    standin.plan.break_after = 3
    stream = await gateway.openai.chat.completions.create(model="auto", messages=HELLO, stream=True)
    pieces = []

    async def read() -> None:
        async for chunk in stream:
            pieces.append(chunk.choices[0].delta.content)

    with pytest.raises(openai.APIError) as caught:
        await read()
    assert "".join(filter(None, pieces)) == "Sample answer "
    assert "stopped before its answer was complete" in str(caught.value)
