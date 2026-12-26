"""The gateway as the engine sees it: a process with a control door."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx2
import pytest
from anyio.from_thread import start_blocking_portal

from nx_gateway.listener import open_socket
from nx_gateway.runtime import SettingsFile

from .conftest import KEY, SERVICE_KEY, Models, digest, free_port, request, target
from .standin import StandIn

TOKEN = "sample-control-token-for-tests-only-0123456789"
FOLDER = "Ordner mit Leerzeichen und Ümläuten"


class Process:
    def __init__(self, folder: Path, token: str = TOKEN) -> None:
        self.folder = folder
        self.process = subprocess.Popen(
            [sys.executable, "-m", "nx_gateway"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
            env=os.environ | {"PYTHONUTF8": "1"},
        )
        assert self.process.stdin is not None
        assert self.process.stdout is not None
        self.process.stdin.write(json.dumps({"token": token, "folder": str(folder)}) + "\n")
        # The engine can end at any time after the start.
        self.process.stdin.close()
        self.state = json.loads(self.process.stdout.readline())
        self.control = httpx2.Client(
            base_url=f"http://127.0.0.1:{self.state['control_port']}",
            headers={"authorization": f"Bearer {token}"},
            trust_env=False,
        )

    def status(self) -> dict[str, Any]:
        status: dict[str, Any] = self.control.get("/control/status").json()
        return status

    def until(self, state: str) -> dict[str, Any]:
        end = time.monotonic() + 10
        while (status := self.status())["state"] != state:
            assert time.monotonic() < end, status
            time.sleep(0.05)
        return status

    def close(self) -> None:
        self.control.close()
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait()
        for pipe in (self.process.stdout, self.process.stderr):
            assert pipe is not None
            pipe.close()


@pytest.fixture
def start(tmp_path: Path) -> Iterator[Callable[[], Process]]:
    running: list[Process] = []

    def begin() -> Process:
        running.append(Process(tmp_path / FOLDER))
        return running[-1]

    yield begin
    for process in running:
        process.close()


def bundle(port: int, **values: Any) -> dict[str, Any]:
    settings = {
        "schema": "nx.gateway/v1",
        "revision": 1,
        "listen": {"port": port},
        # Nothing answers there. These tests are about the process.
        "targets": [target("target-1", "http://127.0.0.1:1/v1", secret="sample/service")],
        "agents": [
            {
                "id": "agent-1",
                "slug": "claims",
                "name": "Sample",
                "project_id": "project-1",
                "target_id": "target-1",
            }
        ],
        "keys": [{"id": "key-1", "agent_id": "agent-1", "digest": digest(KEY)}],
    } | values
    return {"settings": settings, "secrets": {"sample/service": SERVICE_KEY}}


def ask(port: int) -> httpx2.Response:
    return httpx2.post(
        f"http://127.0.0.1:{port}/agents/claims/v1/chat/completions",
        json=request(),
        headers={"authorization": f"Bearer {KEY}"},
        trust_env=False,
    )


def status_from(host: str, port: int) -> int | None:
    """Ask from another program, as an agent does. None when nobody listens there. The
    tests of `security` close the network for the process in which they run."""
    code = (
        "import sys, httpx2\n"
        "try: print(httpx2.post(sys.argv[1], trust_env=False).status_code)\n"
        "except httpx2.ConnectError: print(0)"
    )
    url = f"http://{host}:{port}/agents/claims/v1/chat/completions"
    done = subprocess.run(
        [sys.executable, "-c", code, url], capture_output=True, text=True, check=True
    )
    return int(done.stdout) or None


def test_settings_entries_and_stop(start: Callable[[], Process]) -> None:
    gateway, port = start(), free_port()
    answer = gateway.control.put("/control/settings", json=bundle(port))
    assert answer.json() == {"settings_revision": 1, "saved": True}
    status = gateway.until("running")
    assert (status["port"], status["network_access"]) == (port, False)
    assert ask(port).json()["error"]["code"] == "router.model_unreachable"

    first = gateway.control.get("/control/entries").json()
    assert [e["number"] for e in first["entries"]] == [1]
    query = {"instance": first["instance"], "after": first["last"]}
    # An entry stays until the reader says that it is stored.
    assert gateway.control.get("/control/entries").json()["entries"] == first["entries"]
    assert gateway.control.get("/control/entries", params=query).json()["entries"] == []
    assert gateway.status()["waiting_entries"] == 0

    assert gateway.control.post("/control/stop", json={"drain_seconds": 1}).status_code == 200
    assert gateway.process.wait(timeout=10) == 0
    assert not (gateway.folder / "gateway.json").exists()


def test_a_reader_that_waits_does_not_hold_up_the_stop(start: Callable[[], Process]) -> None:
    gateway = start()
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(gateway.control.get, "/control/entries", params={"wait": 20})
        time.sleep(0.3)
        began = time.monotonic()
        gateway.control.post("/control/stop", json={"drain_seconds": 0})
        assert waiting.result(timeout=5).json()["entries"] == []
        assert gateway.process.wait(timeout=5) == 0
        assert time.monotonic() - began < 2


def test_it_goes_on_without_the_engine_and_after_its_own_restart(
    start: Callable[[], Process],
) -> None:
    gateway, port = start(), free_port()
    gateway.control.put("/control/settings", json=bundle(port, revision=7))
    gateway.until("running")
    # Wrong settings change nothing.
    for wrong in (b"nope", b"{}", json.dumps(bundle(port, sample_new_rule=True)).encode()):
        refused = gateway.control.put("/control/settings", content=wrong)
        assert refused.status_code == 422
        assert SERVICE_KEY not in refused.text
    assert gateway.status()["settings_revision"] == 7
    gateway.process.kill()
    gateway.process.wait()

    again = start()
    assert again.until("running")["settings_revision"] == 7
    # The key of the service was only in memory, and the caller gets a clear answer.
    assert ask(port).json()["error"]["code"] == "router.model_key_missing"
    assert again.status()["waits_for_keys"] is True
    again.control.put("/control/settings", json=bundle(port, revision=7))
    assert again.status()["waits_for_keys"] is False
    assert ask(port).json()["error"]["code"] != "router.model_key_missing"


def test_a_request_right_after_a_restart_waits_for_the_keys(
    start: Callable[[], Process], two_models: list[tuple[StandIn, str]]
) -> None:
    """Else it would go to the next model, perhaps outside the company, without a reason."""
    gateway, port = start(), free_port()
    settings = bundle(port, revision=7)
    settings["settings"]["targets"][0]["base_url"] = two_models[0][1]
    gateway.control.put("/control/settings", json=settings)
    gateway.until("running")
    gateway.process.kill()
    gateway.process.wait()

    again = start()
    again.until("running")
    with ThreadPoolExecutor(1) as pool:
        early = pool.submit(ask, port)
        time.sleep(0.5)
        assert not early.done()
        again.control.put("/control/settings", json=settings)
        # Sooner than after the five seconds that it waits at most.
        assert early.result(timeout=4).status_code == 200


def test_settings_changed_by_hand_are_not_used(start: Callable[[], Process]) -> None:
    gateway = start()
    gateway.control.put("/control/settings", json=bundle(free_port(), revision=7))
    file = gateway.folder / "settings.json"
    text = file.read_text(encoding="utf-8")
    assert SERVICE_KEY not in text
    assert KEY not in text
    assert SettingsFile(gateway.folder, TOKEN).load() is not None
    changed = text.replace("127.0.0.1:1/", "127.0.0.1:2/")
    assert changed != text
    file.write_text(changed, encoding="utf-8")
    assert SettingsFile(gateway.folder, TOKEN).load() is None
    file.write_text("{", encoding="utf-8")
    assert SettingsFile(gateway.folder, TOKEN).load() is None


def test_a_taken_port_is_shown_and_never_replaced(start: Callable[[], Process]) -> None:
    gateway = start()
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        gateway.control.put("/control/settings", json=bundle(port))
        status = gateway.until("port_taken")
        assert status["port"] == port
        assert str(port) in status["reason"]
        assert status["next_step"]
    # As soon as the other program is gone, the agents get their address back.
    gateway.until("running")
    assert ask(port).status_code == 502


def test_the_control_door_needs_the_token(start: Callable[[], Process]) -> None:
    gateway = start()
    for method, path in (
        ("GET", "/control/status"),
        ("GET", "/control/entries"),
        ("PUT", "/control/settings"),
        ("POST", "/control/stop"),
    ):
        for given in ("", f"Bearer {TOKEN}x", "Bearer é"):
            headers = {b"authorization": given.encode("latin-1")}
            assert gateway.control.request(method, path, headers=headers).status_code == 401
    assert gateway.process.poll() is None


def test_small_answers_are_not_held_back() -> None:
    """The load test found this: every whole answer came 44 ms late."""
    with open_socket("127.0.0.1", 0) as sock:
        assert sock.proto == socket.IPPROTO_TCP


@pytest.mark.skipif(sys.platform != "linux", reason="Finds the network address the Linux way")
def test_only_this_computer_until_the_user_allows_more(start: Callable[[], Process]) -> None:
    addresses = subprocess.run(["hostname", "-I"], capture_output=True, text=True).stdout.split()
    outside = next((a for a in addresses if ":" not in a), None)
    if outside is None:
        pytest.skip("This computer has no network address")
    gateway, port = start(), free_port()
    gateway.control.put("/control/settings", json=bundle(port))
    gateway.until("running")
    assert status_from(outside, port) is None
    opened = bundle(port, listen={"port": port, "network_access": True})
    gateway.control.put("/control/settings", json=opened)
    assert gateway.until("running")["network_access"]
    assert status_from(outside, port) == 401  # It answers, and asks for a key.
    gateway.control.put("/control/settings", json=bundle(port))
    assert not gateway.until("running")["network_access"]
    assert status_from(outside, port) is None
    assert ask(port).status_code == 502


@pytest.fixture
def two_models() -> Iterator[list[tuple[StandIn, str]]]:
    """In a thread, so that a test can wait for the process."""
    with start_blocking_portal() as portal:
        models = Models()
        yield [portal.call(models.start, name) for name in ("first", "second")]
        portal.call(models.stop)


def test_a_conversation_stays_with_its_model_after_a_restart(
    start: Callable[[], Process],
    two_models: list[tuple[StandIn, str]],
) -> None:
    def settings(port: int, revision: int, candidates: list[str]) -> dict[str, Any]:
        """Without a price, the first candidate is the one that is taken."""
        document = bundle(port, revision=revision)
        document["settings"]["targets"] = [
            target(f"target-{n}", url, proofs=[{"task": "triage", "evaluation_id": "run"}])
            for n, (_, url) in enumerate(two_models)
        ]
        document["settings"]["agents"][0]["target_id"] = None
        document["settings"]["policy"] = {
            "version_id": "v",
            "number": 1,
            "tasks": ["triage"],
            "rules": [{"id": "r", "name": "Rule", "candidates": candidates}],
        }
        return document

    def say(messages: list[dict[str, str]]) -> httpx2.Response:
        return httpx2.post(
            f"http://127.0.0.1:{port}/agents/claims/v1/chat/completions",
            json=request(messages=messages),
            headers={"authorization": f"Bearer {KEY}", "x-nx-task": "triage"},
            trust_env=False,
        ).raise_for_status()

    gateway, port = start(), free_port()
    gateway.control.put("/control/settings", json=settings(port, 1, ["target-0", "target-1"]))
    gateway.until("running")
    messages = [{"role": "user", "content": "Hello"}]
    messages.append(say(messages).json()["choices"][0]["message"])
    messages.append({"role": "user", "content": "And now?"})
    gateway.control.post("/control/stop", json={"drain_seconds": 1})
    gateway.process.wait(timeout=10)

    again = start()
    again.control.put("/control/settings", json=settings(port, 2, ["target-1", "target-0"]))
    again.until("running")
    say(messages)
    say([{"role": "user", "content": "Something else"}])
    [(first, _), (second, _)] = two_models
    assert (len(first.requests), len(second.requests)) == (2, 1)
