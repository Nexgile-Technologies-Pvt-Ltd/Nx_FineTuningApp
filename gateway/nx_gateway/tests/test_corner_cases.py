from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from .conftest import KEY, OTHER_KEY, SERVICE_KEY, Gateway, request, until
from .standin import StandIn

pytestmark = pytest.mark.anyio

# The caller hangs up


@pytest.mark.parametrize("stream", [True, False])
async def test_the_model_stops_when_the_caller_hangs_up(
    gateway: Gateway, standin: StandIn, stream: bool
) -> None:
    if stream:
        standin.plan.hang_after = 2
    else:
        standin.plan.wait_seconds = 3600
    asking = asyncio.create_task(gateway.ask(stream=stream))
    await until(lambda: standin.open == 1)
    assert gateway.runtime.in_flight == {"target-1": 1}
    await asyncio.sleep(0.05)
    asking.cancel()
    await until(lambda: standin.hung_up == 1, seconds=2)
    entry = (await gateway.entries())[0]
    assert entry["result"] == "cancelled"
    assert gateway.runtime.in_flight == {}


# The model sends errors, or stops


@pytest.mark.parametrize(
    ("status", "seen", "code"),
    [
        (400, 400, "too_long"),
        (422, 422, "too_long"),
        (401, 502, "router.model_key_refused"),
        (403, 502, "router.model_key_refused"),
        (404, 502, "router.model_not_found"),
        (429, 429, "router.model_busy"),
        (500, 502, "router.model_failed"),
        (503, 503, "router.model_failed"),
        (302, 502, "router.model_failed"),
    ],
)
async def test_an_error_of_the_model(
    gateway: Gateway, standin: StandIn, status: int, seen: int, code: str
) -> None:
    gateway.change(fallback={"repeats": 0})
    standin.plan.status = status
    standin.plan.headers = {"retry-after": "7", "location": "http://127.0.0.1:1/elsewhere"}
    for stream in (False, True):
        answer = await gateway.ask(stream=stream)
        assert answer.status_code == seen
        assert answer.json()["error"]["code"] == code
        assert "location" not in answer.headers
        if seen in (429, 503):
            assert answer.headers["retry-after"] == "7"
    assert len(standin.requests) == 2


async def test_an_error_page_becomes_a_clear_error(gateway: Gateway, standin: StandIn) -> None:
    standin.plan.status, standin.plan.error_body = 400, b"<html>Sample error page</html>"
    answer = await gateway.ask()
    assert answer.status_code == 400
    assert answer.json()["error"]["code"] == "router.model_refused_request"


async def test_no_model_at_the_address(gateway: Gateway) -> None:
    gateway.change_target(base_url="http://127.0.0.1:1/v1")
    answer = await gateway.ask()
    assert answer.status_code == 502
    error = answer.json()["error"]
    assert error["code"] == "router.model_unreachable"
    assert error["next_step"]
    assert (await gateway.entries())[0]["error_code"] == "router.model_unreachable"


async def test_the_model_does_not_start_to_answer(gateway: Gateway, standin: StandIn) -> None:
    gateway.change(timeouts={"connect_seconds": 0.1, "first_byte_seconds": 0.2})
    standin.plan.wait_seconds = 3600
    answer = await gateway.ask()
    assert (answer.status_code, answer.json()["error"]["code"]) == (504, "router.model_too_slow")
    await until(lambda: standin.hung_up == 1)


@pytest.mark.parametrize(
    "timeouts",
    [{"idle_seconds": 0.2}, {"total_seconds": 0.3}],
    ids=["nothing more comes", "the whole answer takes too long"],
)
async def test_a_stream_that_never_ends_is_ended(
    gateway: Gateway, standin: StandIn, timeouts: dict[str, float]
) -> None:
    gateway.change(timeouts=timeouts)
    standin.plan.hang_after = 2
    async with asyncio.timeout(3):
        answer = await gateway.ask(stream=True)
    last = answer.text.strip().split("\n\n")[-1]
    assert json.loads(last.removeprefix("data: "))["error"]["next_step"]
    assert "[DONE]" not in answer.text
    assert (await gateway.entries())[0]["result"] == "interrupted"
    await until(lambda: standin.hung_up == 1)


async def test_a_stream_without_its_last_mark(gateway: Gateway, standin: StandIn) -> None:
    standin.plan.end_mark = False
    answer = await gateway.ask(stream=True)
    assert answer.text.endswith("data: [DONE]\n\n")
    assert (await gateway.entries())[0]["result"] == "answered"


async def test_something_that_is_not_an_answer(gateway: Gateway, standin: StandIn) -> None:
    standin.plan.raw = b"<html>Sample login page</html>"
    answer = await gateway.ask()
    assert answer.status_code == 502
    assert answer.json()["error"]["code"] == "router.answer_not_readable"


# Unknown fields


async def test_unknown_fields_go_on_as_they_came(gateway: Gateway, standin: StandIn) -> None:
    fields: dict[str, Any] = {
        "sample_new_field": {"deep": [1, 2.5, None, "ü😀"]},
        "seed": 12345678901234567890,
        "stream_options": {"sample_option": True},
    }
    await gateway.ask(**fields, stream=True)
    sent = standin.requests[0]
    assert sent["sample_new_field"] == {"deep": [1, 2.5, None, "ü😀"]}
    assert sent["seed"] == 12345678901234567890
    assert sent["stream_options"] == {"sample_option": True, "include_usage": True}


async def test_half_a_character_survives(gateway: Gateway, standin: StandIn) -> None:
    body = b'{"model": "auto", "messages": [{"role": "user", "content": "\\ud83d"}]}'
    answer = await gateway.http.post(gateway.path, content=body)
    assert answer.status_code == 200
    assert standin.requests[0]["messages"][0]["content"] == "\ud83d"


@pytest.mark.parametrize(
    "body",
    [b"", b"not json", b"[1]", b'{"model": NaN}', b"[" * 200_000, b'{"messages": []}', b"\xff\xfe"],
)
async def test_a_request_that_cannot_be_read(
    gateway: Gateway, standin: StandIn, body: bytes
) -> None:
    answer = await gateway.http.post(gateway.path, content=body)
    assert answer.status_code == 400
    assert answer.json()["error"]["code"].startswith("router.")
    assert standin.requests == []


# Size


async def test_a_request_above_the_limit_is_refused_at_once(
    gateway: Gateway, standin: StandIn
) -> None:
    gateway.document["limits"] = {"max_request_bytes": 2000}
    gateway.apply()
    assert (await gateway.ask()).status_code == 200
    reader, writer = await asyncio.open_connection("127.0.0.1", gateway.port)
    head = (
        f"POST {gateway.path} HTTP/1.1\r\nhost: 127.0.0.1\r\nauthorization: Bearer {KEY}\r\n"
        "content-length: 5000000\r\n\r\n"
    )
    writer.write(head.encode())
    # Nothing of the body was sent yet, and the answer is already there.
    async with asyncio.timeout(1):
        assert b" 413 " in await reader.readline()
    writer.close()

    async def pieces() -> AsyncIterator[bytes]:
        for _ in range(100):
            yield b" " * 100

    answer = await gateway.http.post(gateway.path, content=pieces())
    assert answer.status_code == 413
    assert "2,000 bytes" in answer.json()["error"]["message"]
    assert len(standin.requests) == 1


async def test_a_caller_that_never_sends_the_rest(gateway: Gateway) -> None:
    gateway.document["limits"] = {"receive_seconds": 0.2}
    gateway.apply()

    async def pieces() -> AsyncIterator[bytes]:
        yield b"{"
        await asyncio.sleep(1)

    answer = await gateway.http.post(gateway.path, content=pieces())
    assert answer.json()["error"]["code"] == "router.request_too_slow"


# Keys, names and headers


async def test_only_the_key_of_the_agent_opens_its_address(
    gateway: Gateway, standin: StandIn
) -> None:
    seen = set()
    for headers in (
        {"authorization": ""},
        {"authorization": f"Basic {KEY}"},
        {"authorization": f"Bearer {KEY}x"},
        {"authorization": f"Bearer {OTHER_KEY}"},
    ):
        answer = await gateway.http.post(gateway.path, json=request(), headers=headers)
        assert answer.status_code == 401
        seen.add(answer.text)
    unknown = await gateway.http.post("/agents/nobody/v1/chat/completions", json=request())
    seen.add(unknown.text)
    assert len(seen) == 1
    assert standin.requests == []


async def test_an_ended_key_is_refused(gateway: Gateway) -> None:
    gateway.document["keys"][0]["expires_at"] = "2026-01-01T00:00:00Z"
    gateway.apply()
    assert (await gateway.ask()).status_code == 401


async def test_the_callers_key_and_cookies_stay_here(gateway: Gateway, standin: StandIn) -> None:
    gateway.change_target(secret="sample/service")
    for _ in range(2):
        answer = await gateway.http.post(
            gateway.path, json=request(), headers={"cookie": "mine=1", "x-custom": "private"}
        )
        assert "set-cookie" not in answer.headers
    for headers in standin.headers:
        assert headers["authorization"] == f"Bearer {SERVICE_KEY}"
        assert "cookie" not in headers
        assert "x-custom" not in headers


async def test_a_service_key_that_is_not_there(gateway: Gateway, standin: StandIn) -> None:
    gateway.change_target(secret="sample/missing")
    answer = await gateway.ask()
    assert answer.json()["error"]["code"] == "router.model_key_missing"
    assert standin.requests == []


async def test_a_web_page_with_its_own_name_is_refused(gateway: Gateway) -> None:
    answer = await gateway.http.post(
        gateway.path, json=request(), headers={"host": f"evil.example:{gateway.port}"}
    )
    assert answer.status_code == 403
    localhost = {"host": f"localhost:{gateway.port}"}
    assert (await gateway.http.get("/health", headers=localhost)).status_code == 200


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/agents/claims/v1/chat/completions", 405),
        ("POST", "/agents/claims/v1/models", 405),
        ("POST", "/agents/claims/v1/responses", 404),
        ("POST", "/v1/chat/completions", 404),
        ("GET", "/control/status", 404),
        ("GET", "/", 404),
    ],
)
async def test_other_paths(gateway: Gateway, method: str, path: str, status: int) -> None:
    answer = await gateway.http.request(method, path)
    assert answer.status_code == status
    assert answer.json()["error"]["next_step"]


# The log and the times


async def test_an_entry_has_counts_and_no_text(gateway: Gateway) -> None:
    marker = "MARKER-7f3a"
    messages = [{"role": "user", "content": marker}]
    await gateway.ask(messages=messages, user=marker, metadata={"note": marker})
    await gateway.ask(messages=messages, stream=True)
    entries = await gateway.entries(2)
    for entry in entries:
        assert entry["result"] == "answered"
        assert entry["agent_id"] == "agent-1"
        assert entry["version_id"] == "version-1"
        assert entry["settings_revision"] == 1
        assert (entry["input_tokens"], entry["output_tokens"]) == (12, 5)
        assert entry["cached_input_tokens"] == 4
        assert 0 < entry["added_ms"] < entry["total_ms"]
    assert entries[1]["first_token_ms"] <= entries[1]["total_ms"]
    text = json.dumps(entries)
    assert marker not in text
    assert "stand-in" not in text
    assert KEY not in text


async def test_the_log_says_how_the_task_was_known(gateway: Gateway) -> None:
    """Another policy may read the signs in another way. A word that is no task stays out of
    the log, because it could be anything."""
    marker = "MARKER4T"
    gateway.document["policy"] = {
        "version_id": "v",
        "number": 1,
        "tasks": ["triage", "letters"],
        "task_rules": [
            {"id": "word", "task": "letters", "names": [marker]},
            {"id": "tools", "task": "letters", "has_tools": True},
        ],
    }
    gateway.apply()
    tools = [{"type": "function", "function": {"name": "find_claim"}}]
    await gateway.ask(model="triage")
    await gateway.ask(model="auto", tools=tools)
    await gateway.ask(model=marker)
    await gateway.ask(model="auto")
    gateway.document["keys"][0]["tasks"] = ["triage"]
    gateway.apply()
    await gateway.ask(model=marker)
    entries = await gateway.entries(5)
    found = [(e["task"], e["details"].get("task_known_by")) for e in entries]
    assert found == [
        ("triage", "name"),
        ("letters", "signs"),
        ("letters", "other_name"),
        (None, None),
        ("triage", "key"),
    ]
    assert marker not in json.dumps(entries)


async def test_an_answer_without_counts_gets_an_estimate(
    gateway: Gateway, standin: StandIn
) -> None:
    """It costs money too. The entry says that the numbers are an estimate."""
    standin.plan.break_after = 3
    await gateway.ask(stream=True, messages=[{"role": "user", "content": "x" * 400}])
    standin.plan.break_after = None
    choice = {"index": 0, "message": {"role": "assistant", "content": "y" * 41}}
    standin.plan.raw = json.dumps({"choices": [choice | {"finish_reason": "stop"}]}).encode()
    await gateway.ask()
    standin.plan.raw = None
    await gateway.ask()
    broken, uncounted, counted = await gateway.entries(3)
    assert broken["result"] == "interrupted"
    # Two pieces came, "Sample " and "answer ".
    assert (broken["output_tokens"], broken["usage_estimated"]) == (4, True)
    assert broken["input_tokens"] == broken["details"]["request_tokens"] >= 100
    assert (uncounted["output_tokens"], uncounted["usage_estimated"]) == (11, True)
    assert (counted["output_tokens"], counted["usage_estimated"]) == (5, False)


async def test_a_model_that_did_not_begin_has_no_estimate(
    gateway: Gateway, standin: StandIn
) -> None:
    standin.plan.break_after = 0
    await gateway.ask(stream=True)
    (entry,) = await gateway.entries()
    assert (entry["input_tokens"], entry["output_tokens"]) == (None, None)
    assert entry["usage_estimated"] is False


async def test_the_time_of_the_model_is_not_ours(gateway: Gateway, standin: StandIn) -> None:
    standin.plan.wait_seconds = 0.3
    answer = await gateway.ask()
    standin.plan.piece_seconds = 0.05
    await gateway.ask(stream=True)
    whole, streamed = await gateway.entries(2)
    assert whole["total_ms"] > 300
    assert streamed["total_ms"] > 700
    assert max(whole["added_ms"], streamed["added_ms"]) < 100
    assert answer.headers["server-timing"].startswith("model;dur=3")
    summary = gateway.runtime.added_times.summary()
    assert summary["measured_requests"] == 2
