"""The address for scripts, called over a real connection."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import timedelta
from typing import Any, cast

import httpx
import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.api import Access, AccessState, Api
from nx_engine.contracts.security import AuditEntry, AuditFilter, AuditResult, Security
from nx_engine.core import db, host, registry
from nx_engine.core.types import utc_now
from nx_engine.modules.api import door, limits
from nx_engine.modules.api.service import ApiService

GREETINGS = "/api/v1/hello/greetings"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def turn(client: TestClient, on: bool, port: int) -> Access:
    answer = client.put("/api/v1/api/access", json={"on": on, "port": port})
    assert answer.status_code == 200, answer.text
    until = time.monotonic() + 60
    while (now := Access.model_validate(answer.json())).state is AccessState.STARTING:
        # The call waits three seconds for it. A computer that runs many tests can need more.
        assert time.monotonic() < until, "the address did not open"
        time.sleep(0.05)
        answer = client.get("/api/v1/api/access")
    return now


def make_key(name: str = "Night upload", seconds: float = 3600) -> str:
    return registry.get(Api).make_key(name, utc_now() + timedelta(seconds=seconds)).key


def entries(action: str) -> list[AuditEntry]:
    found = registry.get(Security).audit.search(AuditFilter()).entries
    return [entry for entry in found if entry.action == action]


def eventually(what: Callable[[], bool], seconds: float = 10) -> None:
    until = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < until, "it did not happen in time"
        time.sleep(0.02)


@pytest.fixture
def port(client: TestClient) -> int:
    port = free_port()
    assert turn(client, True, port).state is AccessState.RUNNING
    return port


@pytest.fixture
def script(port: int) -> Iterator[httpx.Client]:
    """A script with a key that works."""
    headers = {"Authorization": f"Bearer {make_key()}"}
    # A busy computer needs more than the usual five seconds for the first answer.
    with httpx.Client(base_url=f"http://127.0.0.1:{port}", headers=headers, timeout=60) as script:
        yield script


def code_of(answer: httpx.Response) -> tuple[int, str]:
    assert answer.headers["content-type"] == "application/problem+json"
    assert answer.json()["next_step"]
    return answer.status_code, answer.json()["code"]


# --- on and off ---


def test_it_is_off_until_a_person_turns_it_on(client: TestClient) -> None:
    before = client.get("/api/v1/api/access").json()
    assert (before["on"], before["state"]) == (False, "off")
    port = free_port()
    turn(client, True, port)
    assert httpx.get(f"http://127.0.0.1:{port}{GREETINGS}").status_code == 401
    turn(client, False, port)
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"http://127.0.0.1:{port}{GREETINGS}")
    assert [dict(entry.details) for entry in entries("api.access_changed")] == [
        {"on": False, "port": port},
        {"on": True, "port": port},
    ]


def test_it_stays_on_when_the_workspace_opens_again(
    client: TestClient, script: httpx.Client
) -> None:
    here = host.workspace().folder
    host.current().close()
    with pytest.raises(httpx.ConnectError):
        script.get(GREETINGS)
    host.current().open(here)
    assert script.get(GREETINGS).status_code == 200


def test_another_program_uses_the_port(client: TestClient) -> None:
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        taken = turn(client, True, port)
        assert taken.state is AccessState.PORT_TAKEN
        assert str(port) in taken.reason
        assert taken.next_step
    eventually(
        lambda: client.get("/api/v1/api/access").json()["state"] == "running"
    )  # nobody had to do anything


def test_a_port_that_programs_may_not_use_is_refused(client: TestClient) -> None:
    for port in (0, 80, 65536):
        body = {"on": True, "port": port}
        assert client.put("/api/v1/api/access", json=body).status_code == 422


# --- the key ---


def test_without_a_key_that_works_every_call_is_refused(port: int) -> None:
    address = f"http://127.0.0.1:{port}"
    ended = make_key("Short", seconds=0.05)
    time.sleep(0.06)
    back = registry.get(Api).make_key("Back", utc_now() + timedelta(days=1))
    registry.get(Api).take_back_key(back.info.id)
    engine_token = host.current().app.state.settings.token  # type: ignore[union-attr]
    for sent, code in {
        "": "api.key_missing",
        "Basic bmV4": "api.key_missing",
        "Bearer": "api.key_missing",
        "Bearer nxapi-wrong": "api.key_wrong",
        f"Bearer {engine_token}": "api.key_wrong",
        f"Bearer {ended}": "api.key_ended",
        f"Bearer {back.key}": "api.key_ended",
    }.items():
        headers = {"Authorization": sent} if sent else {}
        for method, path in (
            ("GET", GREETINGS),
            ("POST", GREETINGS),
            ("GET", "/api/v1/openapi.json"),
            ("GET", "/api/v1/core/health"),
            ("GET", "/nowhere"),
        ):
            answer = httpx.request(method, address + path, headers=headers)
            assert code_of(answer) == (401, code), (sent, method, path)
            assert answer.headers["www-authenticate"] == "Bearer"


def test_a_key_stops_working_at_once(client: TestClient, port: int) -> None:
    made = registry.get(Api).make_key("Night upload", utc_now() + timedelta(days=1))
    address, headers = (
        f"http://127.0.0.1:{port}{GREETINGS}",
        {"Authorization": f"Bearer {made.key}"},
    )
    assert httpx.get(address, headers=headers).status_code == 200
    seen = client.get("/api/v1/api/keys").json()[0]
    assert seen["last_used_at"] is not None
    assert client.delete(f"/api/v1/api/keys/{made.info.id}").status_code == 200
    assert code_of(httpx.get(address, headers=headers)) == (401, "api.key_ended")


def test_an_answer_that_goes_on_ends_with_its_key(port: int, monkeypatch: Any) -> None:
    monkeypatch.setattr("nx_engine.core.event_stream.KEEP_ALIVE", 0.05)
    made = registry.get(Api).make_key("Watcher", utc_now() + timedelta(days=1))
    headers = {"Authorization": f"Bearer {made.key}"}
    address = f"http://127.0.0.1:{port}/api/v1/core/events"
    with httpx.stream("GET", address, headers=headers, params={"topic": "x"}, timeout=10) as stream:
        assert stream.status_code == 200
        lines = stream.iter_lines()
        next(lines)
        registry.get(Api).take_back_key(made.info.id)
        for _ in lines:
            pass


# --- the same app ---


def test_a_script_does_what_a_screen_does(client: TestClient, script: httpx.Client) -> None:
    made = script.post(GREETINGS, json={"name": "Ada"})
    assert made.status_code == 201
    assert client.get(GREETINGS).json()["items"] == [made.json()]
    for method, path, body in (
        ("POST", GREETINGS, {"name": " "}),
        ("POST", GREETINGS, {}),
        ("GET", f"{GREETINGS}/not-an-id", None),
        ("PATCH", GREETINGS, None),
        ("GET", "/api/v1/nowhere", None),
    ):
        mine = script.request(method, path, json=body)
        screens = client.request(method, path, json=body)
        assert (mine.status_code, mine.json()) == (screens.status_code, screens.json()), path


def test_what_is_only_for_the_app_itself_is_closed(
    client: TestClient, script: httpx.Client
) -> None:
    closed = {"/access": "PUT", "/keys": "POST"}
    for path, method in closed.items():
        body = {"on": True, "port": 17861, "name": "Mine", "ends_at": utc_now().isoformat()}
        answer = script.request(method, f"/api/v1/api{path}", json=body)
        assert code_of(answer) == (403, "api.route_internal")
    shown = script.get("/api/v1/openapi.json").json()
    whole = client.get("/api/v1/openapi.json").json()
    assert not [path for path in closed if f"/api/v1/api{path}" in shown["paths"]]
    assert set(shown["paths"]) < set(whole["paths"])
    assert client.get("/api/v1/api/reference").json() == shown


def test_a_script_opens_another_workspace(client: TestClient, script: httpx.Client) -> None:
    """Its own address closes then, and that must not wait for its own call."""
    other = host.current().create("Second").id
    began = time.monotonic()
    with suppress(httpx.HTTPError):  # The address can close before the answer is out.
        script.post(f"/api/v1/core/workspaces/{other}/open", timeout=30)
    assert time.monotonic() - began < 8
    eventually(lambda: host.workspace().id == other)
    # Each workspace has its own switch. On a team server they share one database, and the switch in it.
    if db.current().engine.dialect.name == "sqlite":
        with pytest.raises(httpx.HTTPError):
            script.get(GREETINGS)
    else:
        eventually(lambda: client.get("/api/v1/api/access").json()["state"] == "running")
        assert script.get(GREETINGS).status_code == 200


# --- web pages ---


def test_a_web_page_is_refused_even_with_a_key(script: httpx.Client) -> None:
    for headers in (
        {"Origin": "https://example.com"},
        {"Origin": "null"},
        {"Origin": str(script.base_url)},
        {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"},
        {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate"},
    ):
        for method in ("GET", "POST", "OPTIONS"):
            answer = script.request(method, GREETINGS, headers=headers)
            assert code_of(answer) == (403, "api.web_page_refused")
            assert not [name for name in answer.headers if name.startswith("access-control")]
    assert script.get(GREETINGS).json()["items"] == []
    entry = entries("api.call_refused")[0]
    assert entry.result is AuditResult.REFUSED
    assert dict(entry.details)["web_page"] == "https://example.com"
    assert entry.actor.name == "Unknown program on this computer"


def test_a_name_that_points_at_this_computer_is_refused(script: httpx.Client, port: int) -> None:
    for name in ("attacker.example", f"attacker.example:{port}", f"localhost:{port}", "127.0.0.1"):
        answer = script.get(GREETINGS, headers={"Host": name})
        assert code_of(answer) == (403, "api.wrong_address")


# --- too fast ---


def test_a_script_that_is_too_fast_waits(script: httpx.Client, monkeypatch: Any) -> None:
    seconds = 0.0
    monkeypatch.setattr(door, "Bucket", lambda: limits.Bucket(0.5, 3, now=lambda: seconds))
    answers = [script.get(GREETINGS) for _ in range(4)]
    assert [answer.status_code for answer in answers] == [200, 200, 200, 429]
    assert code_of(answers[-1]) == (429, "api.too_fast")
    wait = int(answers[-1].headers["retry-after"])
    assert wait == 2
    assert f"{wait} s" in answers[-1].json()["next_step"]
    seconds += wait
    assert script.get(GREETINGS).status_code == 200


def test_an_upload_that_is_refused_gets_its_answer(script: httpx.Client, monkeypatch: Any) -> None:
    monkeypatch.setattr(door, "Bucket", lambda: limits.Bucket(0.5, 1, now=lambda: 0.0))
    assert script.get(GREETINGS).status_code == 200
    large = b"x" * 30_000_000
    assert code_of(script.post(GREETINGS, content=large)) == (429, "api.too_fast")


def test_too_many_calls_at_the_same_time(script: httpx.Client, port: int, monkeypatch: Any) -> None:
    monkeypatch.setattr(door, "MOST_OPEN", 2)
    began, over = threading.Semaphore(0), threading.Event()

    def watch() -> None:
        headers = dict(script.headers)
        address = f"http://127.0.0.1:{port}/api/v1/core/events"
        with httpx.stream("GET", address, headers=headers, params={"topic": "x"}) as stream:
            parts = stream.iter_raw()  # the connection closes with it
            next(parts)
            began.release()
            over.wait(20)

    watchers = [threading.Thread(target=watch) for _ in range(2)]
    for one in watchers:
        one.start()
    for _ in watchers:
        assert began.acquire(timeout=10)
    assert code_of(script.get(GREETINGS)) == (429, "api.too_fast")
    over.set()
    for one in watchers:
        one.join(10)
    eventually(lambda: script.get(GREETINGS).status_code == 200)


def test_strangers_do_not_slow_down_a_script(script: httpx.Client, port: int) -> None:
    address = f"http://127.0.0.1:{port}{GREETINGS}"
    there = cast(ApiService, registry.get(Api))._door
    assert there
    there._strangers = limits.Bucket(0.01, 5)
    with httpx.Client(headers={"Authorization": "Bearer nxapi-wrong"}) as stranger:
        codes = [stranger.get(address).status_code for _ in range(8)]
    assert codes == [401] * 5 + [429] * 3
    assert script.get(GREETINGS).status_code == 200
    assert len(entries("api.call_refused")) == 1


def test_the_app_learns_which_key_a_call_came_with(
    script: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    there = cast(ApiService, registry.get(Api))._door
    assert there
    inner, seen = there._app, list[str]()

    async def app(scope: Any, receive: Any, send: Any) -> None:
        seen.extend(value.decode() for name, value in scope["headers"] if name == b"x-nx-key-id")
        await inner(scope, receive, send)

    monkeypatch.setattr(there, "_app", app)
    # Nobody can speak for another key.
    assert script.get(GREETINGS, headers={"x-nx-key-id": "of-somebody-else"}).status_code == 200
    [key] = registry.get(Api).list_keys()
    assert seen == [key.id]
