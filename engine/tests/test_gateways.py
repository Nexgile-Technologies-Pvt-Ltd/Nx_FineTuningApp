"""The gateway of a team server in a pod of its own, and the door of the engine to all of them (E02.5).

Two gateways on one computer cannot hold the same public port. So the tests with several of them use only the inner
half of a gateway, at addresses such as 127.1.2.3. `server/tests/test_upgrade.py` runs whole ones in a cluster.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import psutil
import pytest
import uvicorn
from fastapi.testclient import TestClient
from nx_engine import agent_requests
from nx_engine.core import availability, gateway_pod, gateways, outside, pipes, server
from nx_engine.core.api import create_app
from nx_engine.core.modules import enabled_modules
from nx_engine.core.server_settings import trust_more
from nx_engine.core.settings import GatewaySettings, Settings, TelemetrySettings
from nx_engine.testing import write_certificate
from nx_gateway.control import Control
from nx_gateway.log import Entry
from nx_gateway.runtime import Runtime

pytestmark = pytest.mark.skipif(
    sys.platform != "linux", reason="the server runs on Linux, and only there 127.0.0.2 is free"
)

KEY_TEXT = "a made-up key for the gateways of the tests"
KEY = pipes.Key(KEY_TEXT)
AGENT_KEY = "nx-sample-key-for-tests-only"
TRACEPARENT = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
NET = f"127.{os.getpid() % 250 + 1}.{os.getpid() // 250 % 250}"
"""The ports of the pods are fixed. So each process that runs tests has addresses of its own."""
ONE, TWO, ENGINE, HOSTED = (f"{NET}.{number}" for number in (2, 3, 4, 9))


def eventually[T](look: Callable[[], T], *, seconds: float = 20) -> T:
    end = time.monotonic() + seconds
    while not (found := look()):
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.05)
    return found


def settings(base_url: str = f"http://{HOSTED}:9/v1", revision: int = 1) -> dict[str, Any]:
    digest = hashlib.sha256(AGENT_KEY.encode()).hexdigest()
    target = {"id": "target-1", "name": "Made up", "kind": "open", "base_url": base_url}
    agent = {"id": "agent-1", "slug": "claims", "name": "Made up", "project_id": "project-1"}
    return {
        "settings": {
            "schema": "nx.gateway/v1",
            "revision": revision,
            "targets": [target | {"upstream_model": "sample", "is_free": True}],
            "agents": [agent | {"target_id": "target-1"}],
            "keys": [{"id": "key-1", "agent_id": "agent-1", "digest": digest}],
        },
        "secrets": {"sample": "made-up-service-key"},
    }


# --- The connection --------------------------------------------------------------------------------------------------


def test_only_a_pod_with_the_same_key_gets_in() -> None:
    assert pipes.Key("a made-up secret").token == pipes.Key("a made-up secret").token
    heard = []

    async def answer(wants: str, _: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        heard.append(wants)
        writer.write(b"hello")

    async def ask(context: ssl.SSLContext) -> bytes:
        reader, _ = await pipes.connect(ONE, port, context, "greet me")
        return await reader.read()

    async def both() -> None:
        async with await pipes.listen(ONE, port, KEY.context(listens=True), answer):
            assert await ask(KEY.context(listens=False)) == b"hello"
            with pytest.raises(ssl.SSLError):
                await ask(pipes.Key("another key of 32 characters or more").context(listens=False))
            # Somebody who trusts the certificate and has none of their own.
            stranger = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            stranger.load_verify_locations(cadata=KEY._certificate)
            with contextlib.suppress(ssl.SSLError, ConnectionError):
                assert await ask(stranger) == b""

    port = free_port()
    asyncio.run(both())
    assert heard == ["greet me"]


def free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return int(one.getsockname()[1])


# --- Several gateways ------------------------------------------------------------------------------------------------


class Inner:
    """The inner half of a gateway: its settings, its log and its control door, without the public port."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.ports: list[str] = []
        self._loop = asyncio.new_event_loop()
        self._over = asyncio.Event()
        self._up = threading.Event()
        self._thread = threading.Thread(target=self._loop.run_until_complete, args=(self._run(),))
        self._thread.start()
        assert self._up.wait(10)

    async def _run(self) -> None:
        self.runtime = Runtime(KEY.token)
        listener = SimpleNamespace(want=lambda _: None, describe=self._describe)
        file = SimpleNamespace(save=lambda _: None)
        control = Control(self.runtime, listener, file, KEY.token)  # type: ignore[arg-type]
        port = free_port()
        config = uvicorn.Config(control.app(), port=port, log_config=None, lifespan="off")
        server = uvicorn.Server(config)
        serving = asyncio.create_task(server.serve())

        async def take(
            wants: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            if wants == "control":
                await pipes.join((reader, writer), await asyncio.open_connection("127.0.0.1", port))
            else:
                self.ports.append(wants)
                writer.write(b"ok\n")
                await writer.drain()

        context = KEY.context(listens=True)
        async with await pipes.listen(self.address, gateways.CONTROL_PORT, context, take):
            while not server.started:
                await asyncio.sleep(0.01)
            self._up.set()
            await self._over.wait()
        server.should_exit = True
        await serving
        await self.runtime.close()

    def _describe(self) -> dict[str, Any]:
        state = "running" if self.runtime.settings.agents else "starting"
        return {"state": state, "reason": "", "next_step": None, "network_access": True}

    def answered(self, *names: str) -> None:
        """Some requests were answered, and are in the log now."""
        for name in names:
            entry = Entry(
                id=name,
                at=datetime.now(UTC),
                operation="chat",
                agent_id="agent-1",
                key_id="key-1",
                project_id="project-1",
            )
            self._loop.call_soon_threadsafe(self.runtime.log.add, entry)
        eventually(lambda: self.runtime.log.waiting >= len(names))

    def stop(self) -> None:
        self._loop.call_soon_threadsafe(self._over.set)
        self._thread.join(10)


class Pods:
    """The pods that the name in the cluster leads to."""

    def __init__(self) -> None:
        self.now: list[Inner] = []

    def add(self, address: str) -> Inner:
        self.now.append(Inner(address))
        return self.now[-1]

    def remove(self, pod: Inner) -> None:
        self.now.remove(pod)
        pod.stop()


@pytest.fixture
def pods(monkeypatch: pytest.MonkeyPatch) -> Iterator[Pods]:
    there = Pods()
    monkeypatch.setattr(gateways, "addresses_of", lambda _: [pod.address for pod in there.now])
    yield there
    for pod in there.now:
        pod.stop()


@pytest.fixture
def door() -> Iterator[httpx.Client]:
    """What `router` sees."""
    engine = gateways.Gateways(KEY, "localhost", public_port=17860, address=ENGINE)
    engine.start()
    headers = {"Authorization": f"Bearer {engine.door.token}"}
    with httpx.Client(base_url=engine.door.address, headers=headers, timeout=20) as client:
        yield client
    engine.stop()


def test_every_gateway_gets_the_settings_also_one_that_starts_later(
    pods: Pods, door: httpx.Client
) -> None:
    assert door.put("/control/settings", json=settings()).status_code == 503  # Nobody is there.
    one = pods.add(ONE)
    eventually(lambda: one.runtime.settings.revision == 1)
    two = pods.add(TWO)
    eventually(lambda: two.runtime.settings.revision == 1)
    assert door.put("/control/settings", json=settings(revision=2)).json()["settings_revision"] == 2
    for pod in (one, two):
        assert pod.runtime.settings.revision == 2
        assert pod.runtime.settings.listen.network_access
        assert pod.runtime._secrets["sample"].get_secret_value() == "made-up-service-key"
    assert door.get("/control/status").json()["state"] == "running"
    wrong = settings(revision=3)
    wrong["settings"]["agents"][0]["target_id"] = "nobody"
    refused = door.put("/control/settings", json=wrong)
    assert refused.status_code == 422
    assert "unknown target nobody" in refused.json()["detail"]
    assert door.get("/control/status", headers={"Authorization": "Bearer x"}).status_code == 401


def test_the_engine_declares_each_connection_to_its_gateways(
    pods: Pods, door: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise `security` stops them on a real server. Here all of them stay on this computer, so it would not."""
    declared: set[str] = set()

    def permit(host: str) -> contextlib.AbstractContextManager[None]:
        declared.add(host)
        return contextlib.nullcontext()

    monkeypatch.setattr(outside, "_permit", permit)
    pods.add(ONE)
    eventually(lambda: declared == {"localhost", ONE})


def test_the_entries_of_two_gateways_arrive_once_each(pods: Pods, door: httpx.Client) -> None:
    old, new = pods.add(ONE), pods.add(TWO)
    old.answered("a1", "a2", "a3")
    new.answered("b1", "b2")
    stored: list[str] = []
    position: dict[str, Any] = {"instance": "", "after": 0}
    for _ in range(8):
        batch = door.get("/control/entries", params={**position, "limit": 2, "wait": 0.1}).json()
        stored += [entry["id"] for entry in batch["entries"]]
        # `router` would take every other number for entries that are lost.
        assert [entry["number"] for entry in batch["entries"]] in ([], [1], [1, 2])
        if batch["entries"]:
            position = {"instance": batch["instance"], "after": batch["last"]}
    assert sorted(stored) == ["a1", "a2", "a3", "b1", "b2"]
    assert door.get("/control/status").json()["waiting_entries"] == 0
    # The old one goes, and the engine is told about the new one only.
    pods.remove(old)
    threading.Timer(0.3, new.answered, ["b3"]).start()
    batch = door.get("/control/entries", params={**position, "wait": 10}).json()
    assert [entry["id"] for entry in batch["entries"]] == ["b3"]
    assert (batch["entries"][0]["number"], batch["last"]) == (1, 1)
    # An engine that has just started knows only its last position, and the gateway has not lost anything.
    engine = gateways.Gateways(KEY, "localhost", public_port=17860, address=ENGINE)
    batch = engine.entries({"instance": "", "after": "0"})
    assert [(entry["id"], entry["number"]) for entry in batch["entries"]] == [("b3", 1)]


def test_any_other_question_goes_to_the_gateway_that_has_the_requests(
    pods: Pods, door: httpx.Client
) -> None:
    assert door.post("/control/ask", content=b"nothing").status_code == 503  # Nobody is there.
    pods.add(ONE)
    new = pods.add(TWO)
    new.runtime.settings = SimpleNamespace(agents=["agent-1"], revision=1)  # type: ignore[assignment]
    # The answer of the gateway itself, which found no question in it.
    asked = door.post("/control/ask", content=b"nothing")
    assert (asked.status_code, asked.json()["code"]) == (400, "gateway.query_not_valid")


def test_what_the_engine_has_is_not_read_again(pods: Pods, door: httpx.Client) -> None:
    """A gateway that starts again to hand over its log finds old entries in it, and between them some are missing."""

    def read(position: dict[str, Any]) -> tuple[list[tuple[str, int]], dict[str, Any]]:
        batch = door.get("/control/entries", params=position).json()
        entries = [(entry["id"], entry["number"]) for entry in batch["entries"]]
        return entries, {"instance": batch["instance"], "after": batch["last"]}

    old = pods.add(ONE)
    old.answered("a1", "a2")
    entries, position = read({"instance": "", "after": 0})
    assert entries == [("a1", 1), ("a2", 2)]
    # It does not hear that they are stored, because it starts again right now. Another one goes on.
    pods.now = []
    door.get("/control/entries", params=position)
    pods.add(TWO).answered("b1")
    entries, position = read(position)
    assert entries == [("b1", 1)]
    pods.now.append(old)
    old.answered("a3")
    assert read(position)[0] == [("a3", 1)]


def test_a_real_gap_in_the_entries_keeps_its_size(pods: Pods) -> None:
    pod = pods.add(ONE)
    pod.runtime.log._max_waiting = 2
    pod.answered("a1", "a2")
    pod.answered("a3", "a4")
    eventually(lambda: pod.runtime.log.lost == 2)
    engine = gateways.Gateways(KEY, "localhost", public_port=17860, address=ENGINE)
    batch = engine.entries({"instance": "", "after": "0"})
    assert [(entry["id"], entry["number"]) for entry in batch["entries"]] == [("a3", 3), ("a4", 4)]


def test_a_model_server_of_the_engine_is_reached_through_its_second_door(
    pods: Pods, door: httpx.Client
) -> None:
    async def model(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"answer to " + await reader.readline())
        await writer.drain()
        writer.close()

    async def ask(port: int) -> bytes:
        context = KEY.context(listens=False)
        reader, writer = await pipes.connect(ENGINE, gateways.MODEL_PORT, context, f"model {port}")
        writer.write(b"a question\n")
        try:
            return await reader.read()
        finally:
            await pipes.close(writer)

    async def whole() -> None:
        async with await asyncio.start_server(model, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            pod = await asyncio.to_thread(pods.add, ONE)
            body = settings(f"http://127.0.0.1:{port}/v1")
            await asyncio.to_thread(
                eventually, lambda: door.put("/control/settings", json=body).is_success
            )
            assert pod.ports[-1] == f"ports {port}"
            assert await ask(port) == b"answer to a question\n"
            # No other program of the engine can be reached this way.
            assert await ask(door.base_url.port or 0) == b""

    asyncio.run(whole())


# --- The pod ---------------------------------------------------------------------------------------------------------


class Model:
    """A stand-in for a hosted model. It says one word after the other."""

    def __init__(self, certificate: ssl.SSLContext | None = None) -> None:
        self._certificate = certificate
        self.pause = 0.0
        self.traces: list[str] = []
        self.port = free_port()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        self._loop.run_until_complete(
            asyncio.start_server(self._answer, HOSTED, self.port, ssl=self._certificate)
        )
        self._loop.run_forever()

    async def _answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode()
        self.traces += re.findall(r"(?im)^traceparent: (.*)\r$", head)
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
        )
        for number in range(10):
            reason = "stop" if number == 9 else None
            choice = {"index": 0, "delta": {"content": f"{number} "}, "finish_reason": reason}
            writer.write(f"data: {json.dumps({'id': 'x', 'choices': [choice]})}\n\n".encode())
            await writer.drain()
            await asyncio.sleep(self.pause)
        writer.write(b"data: [DONE]\n\n")
        await writer.drain()
        writer.close()


@pytest.fixture
def company(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ssl.SSLContext:
    """A certificate for the hosted model. This computer and the programs that it starts trust it."""
    of_the_company, private = write_certificate(tmp_path / "company", [HOSTED])
    monkeypatch.setenv("SSL_CERT_FILE", "")  # So that it is back to what it was afterwards.
    trust_more(of_the_company, tmp_path / "trusted")
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(of_the_company, private)
    return context


@pytest.fixture
def pod(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """A whole gateway pod on this computer, and its end."""
    monkeypatch.setattr(gateways, "addresses_of", lambda _: [ONE])
    with _running_pod(tmp_path) as made:
        yield made


@contextlib.contextmanager
def _running_pod(folder: Path, certificate: Path | None = None) -> Iterator[SimpleNamespace]:
    made = gateway_pod.GatewayPod(
        gateway_pod.PodSettings(
            *(KEY, folder, ENGINE),
            drain_seconds=20,
            quiet_seconds=0.5,
            address=ONE,
            certificate=certificate,
        )
    )
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_until_complete, args=(made.run(),))
    thread.start()

    def stop() -> None:
        loop.call_soon_threadsafe(made.stop)

    yield SimpleNamespace(made=made, stop=stop, thread=thread)
    stop()
    thread.join(30)
    assert not thread.is_alive()


def is_ready(scheme: str = "http") -> bool:
    try:
        # Kubernetes looks at no certificate either.
        address = f"{scheme}://{ONE}:{gateway_pod.HEALTH_PORT}/ready"
        return httpx.get(address, verify=False, trust_env=False).is_success
    except httpx.HTTPError:
        return False


def ask(port: int, said: list[str], key: str = AGENT_KEY, **more: str) -> None:
    """Ask as an agent does, and note each word."""
    body = {"model": "auto", "stream": True, "messages": [{"role": "user", "content": "Hello"}]}
    address = f"http://127.0.0.1:{port}/agents/claims/v1/chat/completions"
    headers = {"Authorization": f"Bearer {key}", **more}
    with httpx.stream("POST", address, json=body, headers=headers, timeout=20) as answer:
        said.append(str(answer.status_code))
        said += [line for line in answer.iter_lines() if line]


def test_a_pod_that_stops_ends_its_answers_and_hands_over_its_log(pod: SimpleNamespace) -> None:
    model, port = Model(), free_port()
    engine = gateways.Gateways(KEY, "localhost", public_port=port, address=ENGINE)
    eventually(lambda: pod.made._control)
    assert not is_ready()  # It has no settings yet.
    engine.start()
    try:
        body = settings(f"http://{HOSTED}:{model.port}/v1")
        eventually(lambda: _taken(engine, body))
        eventually(is_ready)
        model.pause = 0.3  # The answer takes three seconds.
        said: list[str] = []
        asking = threading.Thread(target=ask, args=(port, said))
        asking.start()
        eventually(lambda: len(said) > 2)
        pod.stop()
        eventually(lambda: not is_ready())
        late: list[str] = []
        ask(port, late)  # Not every node knows it yet, so requests still come.
        asking.join(20)
        assert (said[0], said[-1], len(said)) == ("200", "data: [DONE]", 12)
        assert (late[0], late[-1]) == ("200", "data: [DONE]")
        # The engine was away until now. Nothing is lost.
        entries: list[dict[str, Any]] = []
        position = {"instance": "", "after": "0"}
        end = time.monotonic() + 20
        while pod.thread.is_alive():  # It goes only when the engine has everything.
            assert time.monotonic() < end
            if batch := _entries(engine, position):
                entries += batch["entries"]
                position = {"instance": batch["instance"], "after": str(batch["last"])}
        assert [entry["result"] for entry in entries] == ["answered", "answered"]
    finally:
        engine.stop()


def test_the_pod_is_ready_without_settings_when_this_version_has_no_router(
    pod: SimpleNamespace,
) -> None:
    engine = gateways.Gateways(KEY, "localhost", public_port=17860, address=ENGINE, is_used=False)
    engine.start()
    eventually(is_ready)
    engine.stop()
    engine = gateways.Gateways(KEY, "localhost", public_port=free_port(), address=ENGINE)
    engine.start()
    # A later version has one, and from then on the pod needs its settings.
    eventually(lambda: _taken(engine, settings()))
    assert not pod.made._is_idle
    eventually(is_ready)
    engine.stop()


def test_a_gateway_that_crashes_comes_back_with_its_settings_and_keys(pod: SimpleNamespace) -> None:
    port = free_port()
    engine = gateways.Gateways(KEY, "localhost", public_port=port, address=ENGINE)
    engine.start()
    try:
        eventually(lambda: _taken(engine, settings()))
        eventually(is_ready)
        [before] = engine._pods.values()
        started = before.holds
        psutil.Process(pod.made._process.pid).kill()
        eventually(lambda: before.holds != started)
        eventually(is_ready)
        assert before.holds
        assert started
        assert before.holds[1] == started[1]  # The same settings, for another start.
    finally:
        engine.stop()


def _taken(engine: gateways.Gateways, body: dict[str, Any]) -> bool:
    try:
        return bool(engine.use(body)["saved"])
    except gateways.NoGatewayError:
        return False


def _entries(engine: gateways.Gateways, position: dict[str, str]) -> dict[str, Any] | None:
    try:
        found = engine.entries({**position, "wait": "0"})
    except gateways.NoGatewayError:
        return None
    return found if found["entries"] else None


def test_agents_call_the_pod_with_https(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateways, "addresses_of", lambda _: [ONE])
    public, _ = write_certificate(tmp_path / "tls")
    port = free_port()
    engine = gateways.Gateways(KEY, "localhost", public_port=port, address=ENGINE)
    with _running_pod(tmp_path / "pod", public.parent):
        engine.start()
        try:
            eventually(lambda: _taken(engine, settings()))
            eventually(lambda: is_ready("https"))
            assert not is_ready("http")
            trusting = ssl.create_default_context(cafile=str(public))
            path = f"127.0.0.1:{port}/agents/claims/v1/models"
            assert httpx.get(f"https://{path}", verify=trusting).status_code == 401  # No key.
            with pytest.raises(httpx.TransportError):
                httpx.get(f"http://{path}")
        finally:
            engine.stop()


def test_the_settings_of_the_pod_are_named_when_they_are_missing(tmp_path: Path) -> None:
    environment = {"NX_SECRETS_DIR": str(tmp_path), "NX_GATEWAY_ENGINE": "engine"}
    with pytest.raises(Exception, match="`gateway-key` is missing, or it is too short"):
        gateway_pod.read(environment)
    (tmp_path / "gateway-key").write_text("k" * 32 + "\n")
    assert gateway_pod.read(environment).drain_seconds == 300
    with pytest.raises(Exception, match="NX_GATEWAY_ENGINE is missing"):
        gateway_pod.read({"NX_SECRETS_DIR": str(tmp_path)})
    encrypted = {**environment, "NX_TLS_DIR": str(tmp_path / "tls")}
    with pytest.raises(Exception, match=r"tls\.crt of NX_TLS_DIR does not exist"):
        gateway_pod.read(encrypted)
    write_certificate(tmp_path / "tls")
    assert gateway_pod.read(encrypted).certificate == tmp_path / "tls"


# --- With the engine -------------------------------------------------------------------------------------------------


def test_an_agent_gets_answers_from_the_pod_while_the_engine_is_away(
    company: ssl.SSLContext,
    pod: SimpleNamespace,
    server_settings: Settings,
    collector: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The engine listens on all addresses, and another test may use the port on one of them.
    monkeypatch.setattr(gateways, "MODEL_PORT", free_port())
    monkeypatch.setattr(availability, "_source", agent_requests.counted)
    model, port = Model(company), free_port()
    assert server_settings.server
    there = GatewaySettings(ONE, KEY_TEXT, port, "https://agents.example.com")
    telemetry = TelemetrySettings(traces_to=collector.address)
    settings = replace(
        server_settings,
        enable_modules=frozenset({"router", "serving"}),
        disable_modules=frozenset(),
        server=replace(server_settings.server, gateways=there, telemetry=telemetry),
    )
    server.migrate(settings, list(enabled_modules(settings.enable_modules, frozenset())))
    headers = {"Authorization": f"Bearer {settings.token}"}

    def engine() -> TestClient:
        return TestClient(create_app(settings), "http://nx.example.com", headers=headers)

    def call(client: TestClient, path: str, **body: Any) -> Any:
        answer = client.request("POST" if body else "GET", f"/api/v1{path}", json=body or None)
        assert answer.is_success, answer.text
        return answer.json()

    with engine() as client:
        eventually(lambda: client.get("/health/ready").is_success)
        allowed = {
            "purpose": "model_call",
            "host": HOSTED,
            "port": model.port,
            "internal": True,
        }
        call(client, "/security/allowed-addresses", **allowed)
        about = {"name": "Claims", "business_unit": "Made up", "owner_name": "Zoë"}
        project = call(client, "/projects", **about)
        served = {
            "base_url": f"https://{HOSTED}:{model.port}/v1",
            "upstream_model": "made-up",
        }
        kind = {"name": "Made up", "kind": "open", "model_id": "granite-4.2-8b"}
        target = call(client, "/router/targets", **kind, **served)["target"]
        its = {"name": "Claims", "project_id": project["id"], "model": target["id"]}
        found = call(client, "/router/agents", **its)
        assert found["model_problem"] is None
        assert found["agent"]["address"] == "https://agents.example.com/agents/claims/v1"
        key = call(client, f"/router/agents/{found['agent']['id']}/keys", name="Made up")["key"]
        eventually(is_ready)
        said: list[str] = []
        ask(port, said, key, traceparent=TRACEPARENT)
        assert (said[0], said[-1]) == ("200", "data: [DONE]")
    ask(port, said, key)
    assert (said[12], said[-1], len(said)) == ("200", "data: [DONE]", 24)
    with engine() as client:
        eventually(lambda: client.get("/health/ready").is_success)
        eventually(lambda: len(call(client, "/router/log")["items"]) == 2)
        found = call(client, "/core/server/availability")
        assert (found["router"]["answered"], found["router"]["availability"]) == ("2", 1.0)
        assert [it["target_id"] for it in found["models"]] == [target["id"]]
    # The first request is followed from its caller to the model, and the second one has a trace of its own.
    spans = [span for service, span in collector.spans if service == "nx-gateway"]
    [way] = [span for span in spans if span.parent_span_id.hex() == TRACEPARENT[36:52]]
    [asked] = [span for span in spans if span.parent_span_id == way.span_id]
    trace = TRACEPARENT[3:35]
    assert way.trace_id.hex() == asked.trace_id.hex() == trace
    assert model.traces[0] == f"00-{trace}-{asked.span_id.hex()}-01"
    assert way.start_time_unix_nano <= asked.start_time_unix_nano
    assert asked.end_time_unix_nano <= way.end_time_unix_nano
    assert len({span.trace_id for span in spans}) == 2
