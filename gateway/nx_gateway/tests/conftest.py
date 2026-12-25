from __future__ import annotations

import asyncio
import hashlib
import json
import socket
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx2
import pytest
from openai import AsyncOpenAI
from pydantic import SecretStr

from nx_gateway.listener import Listener, State, make_server, open_socket
from nx_gateway.public import PublicApp
from nx_gateway.runtime import Runtime
from nx_gateway.settings import Bundle, Settings

from .standin import StandIn

KEY = "nx-sample-key-for-tests-only"
OTHER_KEY = "nx-another-sample-key-for-tests"
SERVICE_KEY = "sample-service-key-for-tests"


@pytest.fixture
def anyio_backend() -> str:
    """The gateway runs on asyncio. Tests ask for it with ``pytest.mark.anyio``."""
    return "asyncio"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def until(condition: Callable[[], bool], seconds: float = 5) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)


class Models:
    """Starts stand-in model servers on free ports."""

    def __init__(self) -> None:
        self._running: list[asyncio.Task[None]] = []

    async def start(self, name: str = "sample-model") -> tuple[StandIn, str]:
        model = StandIn(name)
        sock = open_socket("127.0.0.1", 0)
        server = make_server(model, graceful_seconds=1)
        task = asyncio.create_task(server.serve(sockets=[sock]))
        await until(lambda: server.started)
        self._running.append(task)
        return model, f"http://127.0.0.1:{sock.getsockname()[1]}/v1"

    async def stop(self) -> None:
        for task in self._running:
            task.cancel()
        await asyncio.gather(*self._running, return_exceptions=True)


@pytest.fixture
async def models() -> AsyncIterator[Models]:
    models = Models()
    yield models
    await models.stop()


class Gateway:
    """A gateway in this process, with one agent in front of one stand-in model."""

    def __init__(self, base_url: str) -> None:
        self.port = free_port()
        self.runtime = Runtime()
        self.listener = Listener(PublicApp(self.runtime))
        self.document: dict[str, Any] = {
            "schema": "nx.gateway/v1",
            "revision": 1,
            "listen": {"port": self.port},
            "targets": [target("target-1", base_url)],
            "agents": [
                {
                    "id": "agent-1",
                    "slug": "claims",
                    "name": "Sample: Claims agent",
                    "project_id": "project-1",
                    "target_id": "target-1",
                },
                {
                    "id": "agent-2",
                    "slug": "service",
                    "name": "Sample: Service agent",
                    "project_id": "project-2",
                    "target_id": "target-1",
                },
            ],
            "keys": [
                {"id": "key-1", "agent_id": "agent-1", "digest": digest(KEY)},
                {"id": "key-2", "agent_id": "agent-2", "digest": digest(OTHER_KEY)},
            ],
        }
        self.http = httpx2.AsyncClient(
            base_url=f"http://127.0.0.1:{self.port}",
            headers={"authorization": f"Bearer {KEY}"},
            trust_env=False,
            timeout=20,
        )
        self.openai = AsyncOpenAI(
            base_url=f"http://127.0.0.1:{self.port}/agents/claims/v1", api_key=KEY, max_retries=0
        )
        self.path = "/agents/claims/v1/chat/completions"

    def apply(self) -> None:
        settings = Settings.model_validate(self.document)
        self.runtime.apply(
            Bundle(settings=settings, secrets={"sample/service": SecretStr(SERVICE_KEY)})
        )
        self.listener.want(settings.listen)

    def change_target(self, **values: Any) -> None:
        self.document["targets"][0] |= values
        self.apply()

    def change(self, **values: Any) -> None:
        self.document |= values
        self.apply()

    async def entries(self, count: int = 1) -> list[dict[str, Any]]:
        await until(lambda: self.runtime.log.waiting >= count)
        batch = await self.runtime.log.read(after=0, limit=1000, wait_seconds=0)
        entries: list[dict[str, Any]] = json.loads(batch.encode())["entries"]
        assert len(entries) == count
        return entries

    async def ask(self, *, headers: dict[str, str] | None = None, **fields: Any) -> httpx2.Response:
        return await self.http.post(self.path, json=request(**fields), headers=headers)


def target(target_id: str, base_url: str, **values: Any) -> dict[str, Any]:
    return {
        "id": target_id,
        "name": f"Sample: {target_id}",
        "kind": "tuned",
        "base_url": base_url,
        "upstream_model": "sample-upstream-name",
        "line_id": "line-1",
        "version_id": "version-1",
    } | values


def digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def request(**fields: Any) -> dict[str, Any]:
    return {"model": "auto", "messages": [{"role": "user", "content": "Hello"}]} | fields


@pytest.fixture
async def model(models: Models) -> tuple[StandIn, str]:
    return await models.start()


@pytest.fixture
def standin(model: tuple[StandIn, str]) -> StandIn:
    return model[0]


@pytest.fixture
async def gateway(model: tuple[StandIn, str]) -> AsyncIterator[Gateway]:
    gateway = Gateway(model[1])
    gateway.apply()
    running = asyncio.create_task(gateway.listener.run())
    await until(lambda: gateway.listener.status.state is State.RUNNING)
    yield gateway
    await gateway.http.aclose()
    await gateway.openai.close()
    running.cancel()
    await gateway.listener.close(drain_seconds=0)
    await gateway.runtime.close()
