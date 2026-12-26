"""The door is the only way to a model server, and it keeps the admin routes closed (SRV-3)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from functools import cache
from pathlib import Path
from typing import Any

import httpx
import pytest
from nx_engine.modules.serving.door import Door, Entrance, Upstream
from nx_engine.modules.serving.llama_cpp import free_port, prepare
from nx_engine.modules.serving.turns import Turns

STAND_IN = Path(__file__).with_name("stand_in_server.py")
SERVER_KEY = "made-up-key-of-the-server"

type StartServer = Callable[..., Upstream]


@pytest.fixture
def start_server(tmp_path: Path) -> Iterator[StartServer]:
    running = []

    def start(slots: int = 2, **adapters: str) -> Upstream:
        (tmp_path / "base.gguf").write_text("a made-up model")
        for name, text in adapters.items():
            (tmp_path / f"{name}.gguf").write_text(f"made up, says: {text}")
        scaled = ",".join(f"{name}.gguf:0.0" for name in adapters)
        for _ in range(5):  # Another test can take the same free port.
            port = free_port()
            process = subprocess.Popen(
                [
                    *(sys.executable, str(STAND_IN), "--host", "127.0.0.1", "--port", str(port)),
                    *("-m", "base.gguf", "-np", str(slots), "--lora-scaled", scaled),
                ],
                cwd=tmp_path,
                env=os.environ | {"LLAMA_API_KEY": SERVER_KEY},
                stdout=subprocess.PIPE,
            )
            running.append(process)
            assert process.stdout is not None
            if process.stdout.readline().strip() == b"ready":
                url = f"http://127.0.0.1:{port}"
                return Upstream(url, SERVER_KEY, slots, prepare(tuple(adapters)))
        raise AssertionError("The stand-in for a model server does not start.")

    yield start
    for process in running:
        process.kill()
        process.wait()


@pytest.fixture
def door() -> Iterator[Door]:
    made = Door(lambda: httpx.AsyncClient(trust_env=False), hold_seconds=5)
    yield made
    made.stop()


class Caller:
    def __init__(self, door: Door, entrance: Entrance) -> None:
        self.http = httpx.Client(trust_env=False, timeout=20)
        self.url = door.open(entrance)
        self.headers = {"Authorization": f"Bearer {entrance.key}"}

    def ask(self, text: str = "Hello", **more: Any) -> httpx.Response:
        body = {"model": "x", "messages": [{"role": "user", "content": text}], **more}
        return self.http.post(f"{self.url}/chat/completions", json=body, headers=self.headers)

    def said(self, text: str = "Hello") -> str:
        answer = self.ask(text)
        assert answer.status_code == 200, answer.text
        content: str = answer.json()["choices"][0]["message"]["content"]
        return content


@cache
def turns(server: Upstream) -> Turns[Upstream]:
    """One queue for each server, however many addresses lead there."""
    return Turns(server)


def entrance(server: Upstream | None, adapter: str | None = None, id: str = "one") -> Entrance:
    return Entrance(
        id=id, model_name="v3", turns=turns(server) if server else None, adapter=adapter
    )


def test_each_address_leads_to_its_own_adapter(door: Door, start_server: StartServer) -> None:
    server = start_server(first="I am the first", second="I am the second")
    base = Caller(door, entrance(server))
    first = Caller(door, entrance(server, "first", "two"))
    second = Caller(door, entrance(server, "second", "three"))
    assert [c.said() for c in (base, first, second, base)] == [
        "the base",
        "I am the first",
        "I am the second",
        "the base",
    ]
    # Every adapter is named each time. What is left out would keep its state from before.
    assert first.ask().json()["lora"] == [{"id": 0, "scale": 1.0}, {"id": 1, "scale": 0.0}]


def test_loading_an_adapter_from_outside_is_refused(door: Door, start_server: StartServer) -> None:
    server = start_server(first="I am the first")
    caller = Caller(door, entrance(server))
    root = caller.url.removesuffix("/v1")
    for path in (
        "/v1/load_lora_adapter",
        "/v1/unload_lora_adapter",
        "/v1/lora-adapters",
        "/v1/../lora-adapters",
        "/v1/%2e%2e/lora-adapters",
        "/v1//lora-adapters",
        "/lora-adapters",
        "/props",
        "/slots",
        "/v1/chat/completions/../../../lora-adapters",
    ):
        for method in ("GET", "POST"):
            answer = caller.http.request(method, root + path, headers=caller.headers, json=[])
            assert answer.status_code in (401, 404, 405), (method, path, answer.text)
    for field in ("lora", "lora_request", "id_slot"):
        answer = caller.ask("Hello", **{field: [{"id": 0, "scale": 1.0}]})
        assert answer.status_code == 403
        assert "Only the app itself chooses adapters" in answer.json()["error"]["message"]
    assert caller.said() == "the base"


def test_the_server_itself_asks_for_a_key_that_nobody_gets(
    door: Door, start_server: StartServer
) -> None:
    server = start_server(first="I am the first")
    caller = Caller(door, entrance(server))
    for headers in ({}, caller.headers):
        for path in ("/lora-adapters", "/v1/chat/completions"):
            answer = caller.http.post(server.base_url + path, json=[], headers=headers)
            assert answer.status_code == 401
    answer = caller.ask()
    assert SERVER_KEY not in answer.text + str(answer.headers)


@pytest.mark.parametrize(
    ("headers", "status"),
    [
        ({}, 401),
        ({"Authorization": "Bearer wrong"}, 401),
        ({"Authorization": "Bearer schlüssel".encode()}, 401),
        ({"Authorization": "KEY", "Host": "evil.example"}, 403),
    ],
)
def test_a_key_is_needed(
    door: Door, start_server: StartServer, headers: Mapping[str, Any], status: int
) -> None:
    one = entrance(start_server())
    caller = Caller(door, one)
    caller.headers = {k: f"Bearer {one.key}" if v == "KEY" else v for k, v in headers.items()}
    assert caller.ask().status_code == status
    assert one.key not in repr(one)


def test_an_unknown_address_looks_like_a_wrong_key(door: Door, start_server: StartServer) -> None:
    caller = Caller(door, entrance(start_server()))
    caller.url = caller.url.replace("/e/one/", "/e/two/")
    assert caller.ask().status_code == 401


def test_it_names_the_model(door: Door, start_server: StartServer) -> None:
    caller = Caller(door, entrance(start_server()))
    models = caller.http.get(f"{caller.url}/models", headers=caller.headers).json()
    assert [m["id"] for m in models["data"]] == ["v3"]
    assert caller.ask().json()["model"] == "v3"


def test_tokens_can_be_counted(door: Door, start_server: StartServer) -> None:
    """The `llm` module asks for this before each question."""
    caller = Caller(door, entrance(start_server()))
    answer = caller.http.post(
        f"{caller.url}/../tokenize", json={"content": "Hello"}, headers=caller.headers
    )
    assert answer.json() == {"tokens": [5]}  # The stand-in counts letters.


def test_words_arrive_one_by_one(door: Door, start_server: StartServer) -> None:
    caller = Caller(door, entrance(start_server(first="one two three"), "first"))
    body = {"messages": [{"role": "user", "content": "on and on"}], "stream": True}
    started = time.monotonic()
    with caller.http.stream(
        "POST", f"{caller.url}/chat/completions", json=body, headers=caller.headers
    ) as answer:
        assert answer.headers["content-type"] == "text/event-stream"
        next(answer.iter_lines())
        assert time.monotonic() - started < 5  # All of it takes 30 seconds.


def test_the_model_stops_when_the_caller_hangs_up(
    door: Door, start_server: StartServer, tmp_path: Path
) -> None:
    server = start_server(slots=1, first="one two three")
    one = entrance(server, "first")
    caller = Caller(door, one)
    body = {"messages": [{"role": "user", "content": "on and on"}], "stream": True}
    with caller.http.stream(
        "POST", f"{caller.url}/chat/completions", json=body, headers=caller.headers
    ) as answer:
        lines = answer.iter_lines()
        assert "one" in next(lines), answer.status_code
        assert one.open_requests == 1
    assert caller.said("Hello") == "one two three"
    assert (tmp_path / "hung-up.txt").exists()
    until = time.monotonic() + 5
    while one.open_requests + server.running and time.monotonic() < until:
        time.sleep(0.01)  # The caller has the last word before the door has counted it.
    assert one.open_requests == server.running == 0


def test_requests_wait_while_a_server_is_replaced(door: Door, start_server: StartServer) -> None:
    old, new = start_server(), start_server(first="I am new")
    one = entrance(old)
    caller = Caller(door, one)
    answers: list[str] = []
    threads = [threading.Thread(target=lambda: answers.append(caller.said())) for _ in range(5)]
    door.lead_to(one, None, None)
    for thread in threads:
        thread.start()
    time.sleep(0.3)
    assert answers == []
    door.lead_to(one, turns(new), "first")
    for thread in threads:
        thread.join(10)
    assert answers == ["I am new"] * 5


def test_a_server_that_does_not_come_back(start_server: StartServer) -> None:
    door = Door(lambda: httpx.AsyncClient(trust_env=False), hold_seconds=0.3)
    caller = Caller(door, entrance(None))
    answer = caller.ask()
    assert (answer.status_code, answer.headers["retry-after"]) == (503, "10")
    assert answer.json()["error"]["code"] == "serving.loading"
    door.stop()


def test_a_request_that_ends_the_server_is_not_asked_again(
    door: Door, start_server: StartServer
) -> None:
    """Its successor would fall over as well. Requests that came later go there."""
    one = entrance(start_server())
    caller = Caller(door, one)
    answer = caller.ask("fall over")
    assert answer.status_code == 502
    assert answer.json()["error"]["code"] == "serving.server_failed"
    threading.Timer(
        0.3, lambda: door.lead_to(one, turns(start_server(new="I am new")), "new")
    ).start()
    assert caller.said() == "I am new"


def test_a_closed_address_says_why(door: Door, start_server: StartServer) -> None:
    one = entrance(start_server())
    caller = Caller(door, one)
    door.close(one, "Stopped, because nobody used it for 30 minutes.")
    answer = caller.ask()
    assert answer.status_code == 503
    assert "30 minutes" in answer.json()["error"]["message"]


@pytest.mark.parametrize("content", [b"{", b"[1]", b"\xff"])
def test_nonsense_is_refused(door: Door, start_server: StartServer, content: bytes) -> None:
    caller = Caller(door, entrance(start_server()))
    answer = caller.http.post(
        f"{caller.url}/chat/completions", content=content, headers=caller.headers
    )
    assert answer.status_code == 400
    assert json.loads(answer.text)["error"]["type"] == "invalid_request_error"


def test_a_flood_for_one_adapter_does_not_stop_the_others(
    door: Door, start_server: StartServer
) -> None:
    server = start_server(slots=2, first="one", second="two")
    busy = Caller(door, entrance(server, "first", "busy"))
    quiet = Caller(door, entrance(server, "second", "quiet"))
    stop = threading.Event()

    def flood() -> None:
        while not stop.is_set():
            busy.said("think 0.05")

    threads = [threading.Thread(target=flood) for _ in range(8)]
    for thread in threads:
        thread.start()
    try:
        time.sleep(0.2)
        for _ in range(5):
            started = time.monotonic()
            assert quiet.said() == "two"
            assert time.monotonic() - started < 1
    finally:
        stop.set()
        for thread in threads:
            thread.join()
