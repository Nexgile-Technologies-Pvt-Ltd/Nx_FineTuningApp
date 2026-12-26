"""Real gateways of others in front of ours, with the setups that the guide shows.

These tests run only when ``NX_OTHER_GATEWAYS`` names the folder into which
``gateway/setups/try_them.py`` has put them. This script also starts the tests, without a network.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from openai import APIStatusError, AsyncOpenAI

if sys.platform == "win32":
    pytest.skip("try_them.py needs Linux", allow_module_level=True)

from .conftest import OTHER_KEY, Gateway, free_port, until
from .standin import ANSWER, StandIn
from .test_behind import FRONT_KEY, front

__all__ = ["front"]

FOLDER = os.environ.get("NX_OTHER_GATEWAYS", "")
TASK = "Claims triage"
SETUPS = Path(__file__).parents[2] / "setups"

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(not FOLDER, reason="NX_OTHER_GATEWAYS is not set"),
    pytest.mark.timeout(180),
]


@dataclass
class Other:
    """A running gateway of someone else, and what an agent needs to use it."""

    url: str
    key: str
    headers: dict[str, str] = field(default_factory=dict)
    model: str = "auto"

    def client(self, **headers: str) -> AsyncOpenAI:
        return AsyncOpenAI(
            base_url=self.url,
            api_key=self.key,
            max_retries=0,
            default_headers=self.headers | headers,
        )


@asynccontextmanager
async def program(
    *command: str, folder: Path, ready: str, environment: dict[str, str]
) -> AsyncIterator[None]:
    """Runs it without anything from our own environment."""
    with (folder / "output.txt").open("wb") as output:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=folder,
            env={"PATH": os.environ["PATH"], "HOME": str(folder)} | environment,
            stdout=output,
            stderr=output,
            start_new_session=True,
        )
    try:
        async with asyncio.timeout(60), httpx2.AsyncClient(trust_env=False) as http:
            while True:
                assert process.returncode is None, (folder / "output.txt").read_text()[-3000:]
                try:
                    await http.get(ready)
                    break
                except httpx2.TransportError:
                    await asyncio.sleep(0.1)
        yield
    finally:
        if process.returncode is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(process.wait(), 10)
            except TimeoutError:
                os.killpg(process.pid, signal.SIGKILL)
                await process.wait()


@asynccontextmanager
async def litellm(
    ours: str, folder: Path, *, for_one_agent: str = "", cache: bool = False, **router: Any
) -> AsyncIterator[Other]:
    config = yaml.safe_load((SETUPS / "litellm/config.yaml").read_text())
    config["router_settings"] |= router
    if cache:
        config["litellm_settings"] |= {"cache": True, "cache_params": {"type": "local"}}
    if for_one_agent:
        model = f"openai/{TASK}" if for_one_agent == "model" else "openai/auto"
        entry = {"model": model, "api_base": f"{ours}/agents/service/v1", "api_key": OTHER_KEY}
        config["model_list"][0]["litellm_params"] = entry
        del config["litellm_settings"]["callbacks"]
    # Keys of its own need a database. A short function gives the same facts about a key.
    config["general_settings"] = {"custom_auth": "keys_of_the_test.check"}
    (folder / "config.yaml").write_text(yaml.safe_dump(config))
    (folder / "nx_headers.py").write_text((SETUPS / "litellm/nx_headers.py").read_text())
    (folder / "keys_of_the_test.py").write_text(
        "from litellm.proxy._types import UserAPIKeyAuth\n"
        "async def check(request, api_key):\n"
        "    alias = {'sample-key': 'service', 'other-sample-key': 'claims'}[api_key]\n"
        "    return UserAPIKeyAuth(api_key=api_key, key_alias=alias)\n"
    )
    port = free_port()
    async with program(
        f"{FOLDER}/litellm/bin/litellm",
        *("--config", "config.yaml", "--host", "127.0.0.1", "--port", str(port)),
        folder=folder,
        ready=f"http://127.0.0.1:{port}/health/liveliness",
        environment={
            "NX_ADDRESS": f"{ours}/agents/front/v1",
            "NX_KEY": FRONT_KEY,
            "LITELLM_LOCAL_MODEL_COST_MAP": "true",
            "LITELLM_MASTER_KEY": "sk-sample-master-key-for-tests-only-0123456789",
        },
    ):
        yield Other(f"http://127.0.0.1:{port}/v1", "sample-key", model="nx")


@asynccontextmanager
async def kong(ours: str, folder: Path, **service: Any) -> AsyncIterator[Other]:
    config = yaml.safe_load((SETUPS / "kong/kong.yaml").read_text())
    config["services"][0] |= {"url": f"{ours}/agents/front/v1"} | service
    (folder / "kong.yaml").write_text(yaml.safe_dump(config))
    port = free_port()
    kong = "/usr/local/openresty/bin"
    async with program(
        *(f"{kong}/resty", "/usr/local/bin/kong", "start", "--v"),
        folder=folder,
        ready=f"http://127.0.0.1:{port}/",
        environment={
            "PATH": f"{kong}:{os.environ['PATH']}",
            "KONG_PREFIX": str(folder / "kong"),
            "KONG_NGINX_DAEMON": "off",
            "KONG_NGINX_MAIN_USER": "root root",
            "KONG_NGINX_WORKER_PROCESSES": "1",
            "KONG_DATABASE": "off",
            "KONG_DECLARATIVE_CONFIG": str(folder / "kong.yaml"),
            "KONG_PROXY_LISTEN": f"127.0.0.1:{port}",
            "KONG_ADMIN_LISTEN": "off",
            "KONG_ADMIN_GUI_LISTEN": "off",
            "KONG_STATUS_LISTEN": "off",
            "KONG_ANONYMOUS_REPORTS": "off",
            "KONG_UNTRUSTED_LUA_SANDBOX_REQUIRES": "resty.openssl.hmac,resty.string",
            "NX_KEY": FRONT_KEY,
        },
    ):
        yield Other(f"http://127.0.0.1:{port}/nx/v1", "sample-key-of-the-service-agent")


@asynccontextmanager
async def portkey(ours: str, folder: Path, **values: Any) -> AsyncIterator[Other]:
    config = json.loads((SETUPS / "portkey/config.json").read_text())
    config |= {"api_key": OTHER_KEY, "custom_host": f"{ours}/agents/service/v1"} | values
    port = free_port()
    async with program(
        *("node", f"{FOLDER}/portkey/node_modules/@portkey-ai/gateway/build/start-server.js"),
        *(f"--port={port}", "--headless"),
        folder=folder,
        ready=f"http://127.0.0.1:{port}/",
        environment={},
    ):
        yield Other(
            f"http://127.0.0.1:{port}/v1", "not-used", {"x-portkey-config": json.dumps(config)}
        )


OTHERS: Any = {"litellm": litellm, "kong": kong, "portkey": portkey}


@pytest.fixture(params=list(OTHERS))
async def other(
    request: pytest.FixtureRequest, front: Gateway, tmp_path: Path
) -> AsyncIterator[Other]:
    front.document["policy"]["tasks"] = [TASK]
    front.change_target(proofs=[{"task": TASK, "evaluation_id": "run-1"}])
    async with OTHERS[request.param](f"http://127.0.0.1:{front.port}", tmp_path) as other:
        yield other


HELLO: Any = [{"role": "user", "content": "Hello"}]


TOOLS: Any = [
    {
        "type": "function",
        "function": {"name": "find_claim", "parameters": {"type": "object", "properties": {}}},
    }
]


async def test_a_request_comes_through_with_its_agent_and_task(
    front: Gateway, standin: StandIn, other: Other
) -> None:
    async with other.client() as openai:
        answer = await openai.chat.completions.create(
            model=other.model, messages=HELLO, extra_headers={"x-nx-task": TASK}
        )
    assert answer.choices[0].message.content == "".join(ANSWER)
    [entry] = await front.entries()
    assert (entry["agent_id"], entry["task"]) == ("agent-2", TASK)
    assert (entry["input_tokens"], entry["output_tokens"]) == (12, 5)
    assert [asked["messages"] for asked in standin.requests] == [HELLO]


async def test_a_stream_comes_piece_by_piece(
    front: Gateway, standin: StandIn, other: Other
) -> None:
    standin.plan.piece_seconds = 0.3
    text, times = "", []
    async with other.client() as openai:
        stream = await openai.chat.completions.create(
            model=other.model, messages=HELLO, stream=True, extra_headers={"x-nx-task": TASK}
        )
        async for chunk in stream:
            if chunk.choices and (piece := chunk.choices[0].delta.content):
                text += piece
                times.append(time.monotonic())
    assert text == "".join(ANSWER)
    # All pieces at once would mean that the gateway in front had waited for the end.
    assert times[-1] - times[0] > 0.8
    [entry] = await front.entries()
    assert (entry["agent_id"], entry["task"], entry["streamed"]) == ("agent-2", TASK, True)


@pytest.mark.parametrize("stream", [False, True])
async def test_tool_calls_come_through(
    front: Gateway, standin: StandIn, other: Other, stream: bool
) -> None:
    standin.plan.tool_call = True
    fields: Any = {"model": other.model, "messages": HELLO, "tools": TOOLS}
    headers = {"x-nx-task": TASK}
    async with other.client() as openai:
        if stream:
            async with openai.chat.completions.stream(**fields, extra_headers=headers) as events:
                async for _ in events:
                    pass
                message: Any = (await events.get_final_completion()).choices[0].message
        else:
            answer = await openai.chat.completions.create(**fields, extra_headers=headers)
            message = answer.choices[0].message
    assert [call.function.name for call in message.tool_calls] == ["find_claim"]
    assert json.loads(message.tool_calls[0].function.arguments) == {"number": "sample-1"}
    assert standin.requests[0]["tools"][0]["function"]["name"] == "find_claim"
    [entry] = await front.entries()
    assert (entry["agent_id"], entry["task"]) == ("agent-2", TASK)
    assert entry["details"]["has_tools"] is True


async def test_an_agent_cannot_speak_for_another_one(front: Gateway, other: Other) -> None:
    named = {"x-nx-agent": "claims", "x-nx-signature": "t=1,v1=" + "0" * 64}
    # What LiteLLM itself knows about a key, now sent by the agent. It refuses such a request.
    false = {"user_api_key_alias": "claims", "user_api_key_auth_metadata": {"nx_agent": "claims"}}
    async with other.client(**named) as openai:
        await openai.chat.completions.create(model=other.model, messages=HELLO)
        with suppress(APIStatusError):
            await openai.chat.completions.create(
                model=other.model, messages=HELLO, extra_body={"metadata": false}
            )
    entries = await front.entries(front.runtime.log.waiting)
    assert {entry["agent_id"] for entry in entries} == {"agent-2"}


async def test_an_agent_that_repeats_its_request_pays_once(
    front: Gateway, standin: StandIn, other: Other
) -> None:
    headers = dict.fromkeys(("idempotency-key", "x-nx-request-id"), "sample-1")
    async with other.client() as openai:
        for _ in range(2):
            answer = await openai.chat.completions.create(
                model=other.model, messages=HELLO, extra_headers=headers
            )
            assert answer.choices[0].message.content == "".join(ANSWER)
    assert len(standin.requests) == 1
    await front.entries(1)


#: Its own time limit is one second, and it may try four times.
IMPATIENT: dict[str, dict[str, Any]] = {
    "litellm": {"num_retries": 3, "timeout": 1},
    "kong": {"retries": 3, "read_timeout": 1000},
    "portkey": {"retry": {"attempts": 3, "on_status_codes": [408]}, "request_timeout": 1000},
}


@pytest.mark.parametrize("name", list(OTHERS))
async def test_a_gateway_that_repeats_by_itself_pays_once(
    front: Gateway, standin: StandIn, tmp_path: Path, name: str
) -> None:
    standin.plan.wait_seconds = 1.6
    starts = OTHERS[name](f"http://127.0.0.1:{front.port}", tmp_path, **IMPATIENT[name])
    async with starts as other, other.client() as openai:
        asking = openai.chat.completions.create(
            model=other.model, messages=HELLO, extra_headers={"x-nx-request-id": "sample-1"}
        )
        if name == "kong":
            # It never sends a POST request again that has reached us.
            with pytest.raises(APIStatusError) as refused:
                await asking
            assert refused.value.status_code == 504
            await until(lambda: standin.open == 0)
        else:
            assert (await asking).choices[0].message.content == "".join(ANSWER)
    assert len(standin.requests) == 1
    [entry] = await front.entries(1)
    assert entry["result"] == "answered"


@pytest.mark.parametrize("task_in", ["model", "nothing"])
async def test_a_gateway_that_removes_our_headers(
    front: Gateway, standin: StandIn, tmp_path: Path, task_in: str
) -> None:
    """LiteLLM without our callback drops them. Then it holds one entry for each agent."""
    front.document["policy"]["tasks"] = [TASK]
    front.change_target(proofs=[{"task": TASK, "evaluation_id": "run-1"}])
    address = f"http://127.0.0.1:{front.port}"
    async with litellm(address, tmp_path, for_one_agent=task_in) as other, other.client() as openai:
        await openai.chat.completions.create(
            model=other.model, messages=HELLO, extra_headers={"x-nx-task": "Something else"}
        )
    [entry] = await front.entries()
    assert (entry["agent_id"], entry["key_id"]) == ("agent-2", "key-2")
    assert entry["task"] == (TASK if task_in == "model" else None)
    assert entry["decision"]["unknown_task"] is False


async def test_what_its_cache_answers_never_reaches_us(
    front: Gateway, standin: StandIn, tmp_path: Path
) -> None:
    """So these requests are missing in our numbers, and one agent gets what another one was
    told. The guide says so, and the setups that we show have no cache."""
    address = f"http://127.0.0.1:{front.port}"
    async with litellm(address, tmp_path, cache=True) as other, other.client() as openai:
        another_agent = openai.with_options(api_key="other-sample-key")
        for client in (openai, openai, another_agent):
            answer = await client.chat.completions.create(model=other.model, messages=HELLO)
            assert answer.choices[0].message.content == "".join(ANSWER)
    assert len(standin.requests) == 1
    await front.entries(1)
