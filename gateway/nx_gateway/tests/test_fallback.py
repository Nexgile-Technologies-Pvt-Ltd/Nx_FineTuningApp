"""Models that are off, slow or broken, with stand-ins in their place."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from time import perf_counter
from typing import Any

import httpx2
import openai
import pytest

from nx_gateway import attempt, proxy
from nx_gateway.fallback import (
    RULES,
    Breaker,
    Sign,
    Step,
    asked_wait,
    service_runs_tools,
    wait_before,
)
from nx_gateway.settings import Fallback

from .conftest import SERVICE_KEY, Gateway, Models, free_port, request, target, until
from .standin import StandIn

pytestmark = pytest.mark.anyio

FAST = {"first_wait_seconds": 0.01, "longest_wait_seconds": 0.02}
SEARCH = [{"type": "sample_server_tool", "name": "sample"}]
FUNCTION = [{"type": "function", "function": {"name": "find_claim", "parameters": {}}}]


@pytest.fixture
async def second(gateway: Gateway, models: Models) -> StandIn:
    """Behind the first model there is now a second one: the usual model of the agent."""
    model, address = await models.start("sample-second-model")
    first = gateway.document["targets"][0]
    first |= {"proofs": [{"task": "claims"}], "region": "eu"}
    gateway.change(
        targets=[first, target("target-2", address, kind="frontier", version_id=None)],
        agents=[a | {"target_id": "target-2"} for a in gateway.document["agents"]],
        fallback=FAST,
        policy={
            "version_id": "policy-1",
            "number": 1,
            "tasks": ["claims"],
            "regions": ["eu", "us"],
            "rules": [{"id": "rule-1", "name": "Sample rule", "candidates": ["target-1"]}],
        },
    )
    return model


async def ask(gateway: Gateway, headers: dict[str, str] | None = None, **fields: Any) -> Any:
    """Names the task, so that the rule applies."""
    fields = request(model="claims") | fields
    return await gateway.http.post(gateway.path, json=fields, headers=headers)


def switch_off(gateway: Gateway, number: int = 0) -> None:
    gateway.document["targets"][number]["base_url"] = f"http://127.0.0.1:{free_port()}/v1"
    gateway.apply()


# The next model


@pytest.mark.parametrize("stream", [False, True])
async def test_the_second_model_answers_while_the_first_is_off(
    gateway: Gateway, second: StandIn, stream: bool
) -> None:
    switch_off(gateway)
    for _ in range(20):
        answer = await ask(gateway, stream=stream)
        assert answer.status_code == 200
        assert "sample-second-model" in answer.text
        assert "error" not in answer.text
    assert len(second.requests) == 20

    entries = await gateway.entries(20)
    for entry in entries:
        assert entry["result"] == "answered_by_fallback"
        assert (entry["target_id"], entry["kind"]) == ("target-2", "frontier")
        assert (entry["version_id"], entry["error_code"]) == (None, None)
        assert entry["added_ms"] < 100
        assert entry["output_tokens"] == 5
        first, usual = entry["decision"]["candidates"]
        assert (first["verdict"], usual["verdict"]) == ("failed", "chosen")
        assert "“Sample: target-1” gave no answer" in entry["decision"]["reason"]
    (failed,) = entries[0]["failed_models"]
    assert (failed["target_id"], failed["tries"]) == ("target-1", 2)
    assert entries[-1]["failed_models"] == [], "Nobody asked it while it was paused"
    reasons = [e["decision"]["candidates"][0]["reason_code"] for e in entries]
    assert reasons[0] == "router.model_unreachable"
    assert reasons[-1] == "router.model_paused"
    # The same words for the same failure, so that the log keeps them only once.
    assert len({json.dumps(e["decision"]) for e in entries}) <= 3


async def test_windows_does_not_wait_long_for_a_closed_port_on_this_computer(
    gateway: Gateway, second: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The way there needs more time, so an address elsewhere keeps the limit of the settings."""
    monkeypatch.setattr(attempt, "LOCAL_CONNECT_SECONDS", 1.0)
    limits: dict[str, set[float]] = {}
    send = httpx2.AsyncClient.send

    async def look(
        client: httpx2.AsyncClient, asked: httpx2.Request, **options: Any
    ) -> httpx2.Response:
        if asked.url.port != gateway.port:  # not the question of the test itself
            limits.setdefault(asked.url.host, set()).add(asked.extensions["timeout"]["connect"])
        if asked.url.host != "127.0.0.1":
            raise httpx2.ConnectError("made-up")
        return await send(client, asked, **options)

    monkeypatch.setattr(httpx2.AsyncClient, "send", look)
    gateway.document["targets"][0]["base_url"] = "https://models.example/v1"
    gateway.apply()
    assert (await ask(gateway)).status_code == 200
    assert len(second.requests) == 1
    assert limits == {"models.example": {5}, "127.0.0.1": {1.0}}


@pytest.mark.parametrize(
    ("status", "body", "asked", "code"),
    [
        (500, b"{}", 2, "router.model_failed"),
        (503, b"{}", 2, "router.model_failed"),
        (429, b"{}", 2, "router.model_busy"),
        (401, b"{}", 1, "router.model_key_refused"),
        (404, b"{}", 1, "router.model_not_found"),
        (413, b"{}", 1, "router.request_too_long"),
        (400, b'{"error": {"code": "context_length_exceeded"}}', 1, "router.request_too_long"),
        (400, b'{"error": {"type": "exceed_context_size_error"}}', 1, "router.request_too_long"),
        (
            400,
            b'{"error": {"code": 400, "message": "This model\'s maximum context length is 9."}}',
            1,
            "router.request_too_long",
        ),
    ],
)
async def test_each_error_has_its_rule(
    gateway: Gateway,
    standin: StandIn,
    second: StandIn,
    status: int,
    body: bytes,
    asked: int,
    code: str,
) -> None:
    standin.plan.status, standin.plan.error_body = status, body
    assert (await ask(gateway)).status_code == 200
    assert len(standin.requests) == asked
    entry = (await gateway.entries())[0]
    first = entry["decision"]["candidates"][0]
    assert first["reason_code"] == code
    assert ("It was asked 2 times." in first["reason"]) is (asked == 2)


@pytest.mark.parametrize("raw", [b"<html>", b'{"error": {"message": "Sample: overloaded"}}'])
async def test_something_that_is_no_answer(
    gateway: Gateway, standin: StandIn, second: StandIn, raw: bytes
) -> None:
    standin.plan.raw = raw
    assert "sample-second-model" in (await ask(gateway)).text


async def test_an_error_that_the_caller_can_correct_stops_the_request(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    standin.plan.status, standin.plan.error_body = 400, b'{"error": {"code": "sample_wrong_field"}}'
    answer = await ask(gateway)
    assert (answer.status_code, answer.json()["error"]["code"]) == (400, "sample_wrong_field")
    assert second.requests == []
    entry = (await gateway.entries())[0]
    assert (entry["result"], entry["target_id"]) == ("refused", "target-1")


async def test_a_model_without_its_key_is_passed_over(gateway: Gateway, second: StandIn) -> None:
    gateway.change_target(secret="sample/missing")
    assert "sample-second-model" in (await ask(gateway)).text
    assert gateway.runtime.breaker.paused() == []


async def test_a_request_that_no_model_can_read_gets_their_words(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    for model in (standin, second):
        model.plan.status = 400
        model.plan.error_body = b'{"error": {"code": "context_length_exceeded"}}'
    answer = await ask(gateway)
    assert (answer.status_code, answer.json()["error"]["code"]) == (400, "context_length_exceeded")


async def test_a_short_failure_is_over_after_a_repeat(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    standin.plan.status, standin.fail_first = 503, 1
    assert "sample-model" in (await ask(gateway)).text
    entry = (await gateway.entries())[0]
    assert (entry["result"], entry["target_id"]) == ("answered", "target-1")
    assert second.requests == []


async def test_a_busy_model_says_when_it_is_free(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    standin.plan.status, standin.plan.headers = 429, {"retry-after": "30"}
    assert (await ask(gateway)).status_code == 200
    assert len(standin.requests) == 1, "Nobody waits half a minute when there is another model"


# Hard limits and checks


async def test_a_next_model_outside_a_hard_limit_is_never_asked(
    gateway: Gateway, second: StandIn
) -> None:
    gateway.document["targets"][1]["region"] = "us"
    switch_off(gateway)
    answer = await ask(gateway, {"x-nx-region": "eu"})
    assert answer.status_code == 502
    assert answer.json()["error"]["code"] == "router.model_unreachable"
    assert second.requests == []
    verdicts = [
        (c["verdict"], c["reason_code"])
        for c in (await gateway.entries())[0]["decision"]["candidates"]
    ]
    assert ("refused", "router.region_not_allowed") in verdicts
    assert ("failed", "router.model_unreachable") in verdicts


async def test_a_check_that_cannot_run_refuses_the_request(
    gateway: Gateway, standin: StandIn, second: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise RuntimeError("Sample: the check is broken")

    monkeypatch.setattr(proxy, "decide", broken)
    answer = await ask(gateway)
    assert (answer.status_code, answer.json()["error"]["code"]) == (503, "router.check_failed")
    assert standin.requests == second.requests == []
    assert (await gateway.entries())[0]["result"] == "refused"


async def test_a_licence_that_is_not_checked_refuses_the_model(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    refusal = {"code": "router.licence_not_checked", "reason": "Sample: not checked."}
    gateway.document["targets"][1]["refusal"] = refusal
    gateway.apply()
    standin.plan.status = 500
    answer = await ask(gateway)
    assert answer.json()["error"]["code"] == "router.model_failed"
    assert second.requests == [], "A fallback does not lift a check"


# All of them fail


async def test_all_models_fail_with_one_clear_error(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    standin.plan.status = 500
    switch_off(gateway, 1)
    answer = await ask(gateway)
    error = answer.json()["error"]
    assert (answer.status_code, error["code"]) == (502, "router.all_models_failed")
    assert "“Sample: target-1” answered with the error 500" in error["message"]
    assert "cannot reach the model “Sample: target-2”" in error["message"]
    assert error["next_step"]
    entry = (await gateway.entries())[0]
    assert (entry["result"], entry["error_code"]) == ("failed", "router.all_models_failed")
    assert {c["verdict"] for c in entry["decision"]["candidates"]} == {"failed"}


async def test_all_models_are_busy(gateway: Gateway, standin: StandIn, second: StandIn) -> None:
    for model in (standin, second):
        model.plan.status, model.plan.headers = 429, {"retry-after": "9"}
    answer = await ask(gateway)
    assert (answer.status_code, answer.headers["retry-after"]) == (429, "9")


async def test_the_total_time_limit_covers_every_model(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    gateway.change(timeouts={"first_byte_seconds": 0.4, "total_seconds": 0.8})
    standin.plan.wait_seconds = second.plan.wait_seconds = 3600
    begin = perf_counter()
    answer = await ask(gateway)
    assert 0.6 < perf_counter() - begin < 0.85
    error = answer.json()["error"]
    assert (answer.status_code, error["code"]) == (504, "router.time_limit")
    assert "“Sample: target-1” did not start" in error["message"]
    await until(lambda: second.hung_up == 1)
    entry = (await gateway.entries())[0]
    assert (entry["result"], entry["target_id"]) == ("failed", "target-2")


# In the middle of a stream


async def test_no_change_of_model_in_the_middle_of_an_answer(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    standin.plan.break_after = 3
    answer = await ask(gateway, stream=True)
    assert "sample-second-model" not in answer.text
    assert second.requests == []
    last = answer.text.strip().split("\n\n")[-1]
    assert json.loads(last.removeprefix("data: "))["error"]["code"] == "router.model_broke_off"
    entry = (await gateway.entries())[0]
    assert (entry["result"], entry["target_id"]) == ("interrupted", "target-1")

    with pytest.raises(openai.APIError):
        async for _ in await gateway.openai.chat.completions.create(
            model="claims", messages=[{"role": "user", "content": "Hello"}], stream=True
        ):
            pass


@pytest.mark.parametrize("what", ["break_after", "error_event", "comment_then_break"])
async def test_before_its_first_event_a_stream_can_still_change(
    gateway: Gateway, standin: StandIn, second: StandIn, what: str
) -> None:
    standin.plan.break_after = 0 if what != "error_event" else None
    standin.plan.comment = what == "comment_then_break"
    standin.plan.error_event = what == "error_event"
    answer = await ask(gateway, stream=True)
    assert "sample-second-model" in answer.text
    assert "error" not in answer.text
    assert len(standin.requests) == 2
    assert (await gateway.entries())[0]["result"] == "answered_by_fallback"


# Tools


@pytest.mark.parametrize("fields", [{"tools": SEARCH}, {"web_search_options": {}}])
async def test_a_tool_of_the_service_never_runs_twice(
    gateway: Gateway, standin: StandIn, second: StandIn, fields: dict[str, Any]
) -> None:
    standin.plan.status = 500
    answer = await ask(gateway, **fields)
    assert answer.json()["error"]["code"] == "router.model_failed"
    assert answer.headers["x-should-retry"] == "false"
    assert (len(standin.requests), len(second.requests)) == (1, 0)
    assert "may already have run" in (await gateway.entries())[0]["decision"]["reason"]


async def test_the_client_of_openai_does_not_repeat_it_either(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    standin.plan.status = 500
    with pytest.raises(openai.InternalServerError):
        await gateway.openai.with_options(max_retries=2).chat.completions.create(
            model="claims",
            messages=[{"role": "user", "content": "Hello"}],
            web_search_options={},
        )
    assert (len(standin.requests), len(second.requests)) == (1, 0)


async def test_with_the_mark_it_may_run_twice(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    standin.plan.status = 500
    answer = await ask(gateway, {"x-nx-repeat": "safe"}, tools=SEARCH)
    assert "sample-second-model" in answer.text
    assert len(standin.requests) == 2


async def test_a_model_that_never_got_the_request_ran_no_tool(
    gateway: Gateway, second: StandIn
) -> None:
    switch_off(gateway)
    assert "sample-second-model" in (await ask(gateway, tools=SEARCH)).text


async def test_a_tool_of_the_agent_is_called_once(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    """The agent runs its tools when it has the answer, so it must get one call only."""
    standin.plan.tool_call, standin.plan.break_after = True, 0
    second.plan.tool_call = True
    answer = await ask(gateway, tools=FUNCTION, stream=True)
    assert answer.text.count("call_sample") == 1


def test_which_tools_run_at_the_service() -> None:
    assert not service_runs_tools({})
    assert not service_runs_tools({"tools": None})
    assert not service_runs_tools({"tools": [*FUNCTION, {"type": "custom"}]})
    assert service_runs_tools({"tools": [*FUNCTION, *SEARCH]})
    assert service_runs_tools({"tools": ["sample"]})


# Time


@pytest.mark.parametrize(
    ("header", "stream"),
    [("x-nx-time-limit", False), ("x-nx-time-limit", True), ("x-stainless-read-timeout", False)],
)
async def test_the_shorter_limit_of_the_caller_counts(
    gateway: Gateway, standin: StandIn, second: StandIn, header: str, stream: bool
) -> None:
    standin.plan.wait_seconds = 3600
    begin = perf_counter()
    answer = await ask(gateway, {header: "0.5"}, stream=stream)
    assert perf_counter() - begin < 0.5, "The error is there before the caller hangs up"
    assert (answer.status_code, answer.json()["error"]["code"]) == (504, "router.time_limit")
    assert "within 0.5 seconds" in answer.json()["error"]["message"]
    assert second.requests == []
    assert gateway.runtime.breaker.paused() == []


async def test_the_official_client_gets_the_error_before_it_gives_up(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    standin.plan.wait_seconds = 3600
    with pytest.raises(openai.APIStatusError) as caught:
        await gateway.openai.with_options(timeout=1).chat.completions.create(
            model="claims", messages=[{"role": "user", "content": "Hello"}]
        )
    assert caught.value.code == "router.time_limit"


async def test_the_limit_for_the_start_is_not_one_for_the_whole_stream(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    standin.plan.piece_seconds = 0.1
    answer = await ask(gateway, {"x-stainless-read-timeout": "0.4"}, stream=True)
    assert answer.text.endswith("data: [DONE]\n\n")
    answer = await ask(gateway, {"x-nx-time-limit": "0.4"}, stream=True)
    assert "router.time_limit" in answer.text


@pytest.mark.parametrize("value", ["soon", "0", "-1", "nan", "inf"])
async def test_a_limit_that_is_no_number(gateway: Gateway, second: StandIn, value: str) -> None:
    answer = await ask(gateway, {"x-nx-time-limit": value})
    assert answer.json()["error"]["code"] == "router.time_limit_not_valid"
    assert (await ask(gateway, {"x-stainless-read-timeout": value})).status_code == 200


async def test_a_slow_model_is_not_an_error(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    gateway.change(timeouts={"first_byte_seconds": 1, "idle_seconds": 0.2})
    standin.plan.wait_seconds = 0.6
    for _ in range(2):
        assert "sample-model" in (await ask(gateway)).text
    # Servers that send their headers at once have the same time for the first event.
    standin.plan.wait_seconds, standin.plan.first_event_seconds = 0, 0.6
    answer = await ask(gateway, stream=True)
    assert "sample-model" in answer.text
    assert answer.text.endswith("data: [DONE]\n\n")
    assert second.requests == []
    assert [e["result"] for e in await gateway.entries(3)] == ["answered"] * 3
    assert gateway.runtime.breaker.paused() == []


@pytest.mark.parametrize("stream", [False, True])
async def test_after_its_own_limit_the_next_model_gets_the_request(
    gateway: Gateway, standin: StandIn, second: StandIn, stream: bool
) -> None:
    gateway.change(timeouts={"first_byte_seconds": 0.2})
    standin.plan.wait_seconds = 0 if stream else 3600
    standin.plan.first_event_seconds = 3600
    assert "sample-second-model" in (await ask(gateway, stream=stream)).text
    assert len(standin.requests) == 1, "It had its time"
    code = (await gateway.entries())[0]["decision"]["candidates"][0]["reason_code"]
    assert code == "router.model_too_slow"
    await until(lambda: standin.hung_up == 1)


async def test_the_caller_hangs_up_during_the_fallback(gateway: Gateway, second: StandIn) -> None:
    switch_off(gateway)
    second.plan.wait_seconds = 3600
    asking = asyncio.create_task(ask(gateway))
    await until(lambda: second.open == 1)
    assert gateway.runtime.in_flight == {"target-2": 1}
    asking.cancel()
    await until(lambda: second.hung_up == 1)
    entry = (await gateway.entries())[0]
    assert (entry["result"], entry["target_id"]) == ("cancelled", "target-2")
    verdicts = [c["verdict"] for c in entry["decision"]["candidates"]]
    assert verdicts == ["failed", "chosen"]


# The circuit breaker, with real requests


async def test_the_breaker_opens_and_closes_again(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    gateway.change(fallback=FAST | {"errors_before_pause": 4, "pause_seconds": 0.3})
    standin.plan.status = 500
    for _ in range(6):
        assert (await ask(gateway)).status_code == 200
    assert len(standin.requests) == 4, "After four errors in a row nobody asks it"
    pause = gateway.runtime.breaker.paused()[0]
    assert (pause.target_id, pause.error_code, pause.errors) == (
        "target-1",
        "router.model_failed",
        4,
    )

    # One request tries it after the pause. It still fails, so the pause gets longer.
    await asyncio.sleep(0.35)
    await asyncio.gather(*(ask(gateway) for _ in range(5)))
    assert len(standin.requests) == 5
    assert 0.3 < gateway.runtime.breaker.paused()[0].seconds <= 0.6

    standin.plan.status = 200
    assert "sample-second-model" in (await ask(gateway)).text
    await asyncio.sleep(0.65)
    assert "sample-model" in (await ask(gateway)).text
    assert gateway.runtime.breaker.paused() == []
    assert "sample-model" in (await ask(gateway)).text


async def test_the_last_model_is_asked_although_it_is_paused(
    gateway: Gateway, standin: StandIn
) -> None:
    gateway.change(fallback=FAST | {"errors_before_pause": 1, "repeats": 3})
    standin.plan.status = 500
    for number in range(1, 4):
        assert (await gateway.ask()).status_code == 502
        assert len(standin.requests) == number, "Once, without a repeat"
    standin.plan.status = 200
    assert (await gateway.ask()).status_code == 200
    assert gateway.runtime.breaker.paused() == []


async def test_a_changed_model_gets_a_new_chance(
    gateway: Gateway, standin: StandIn, second: StandIn
) -> None:
    gateway.change(fallback=FAST | {"errors_before_pause": 1, "pause_seconds": 60})
    standin.plan.status = 401
    await ask(gateway)
    gateway.change(revision=2)
    assert len(gateway.runtime.breaker.paused()) == 1
    standin.plan.status = 200
    gateway.change_target(secret="sample/service")
    assert "sample-model" in (await ask(gateway)).text
    assert standin.headers[-1]["authorization"] == f"Bearer {SERVICE_KEY}"


# The breaker alone, with a clock of its own


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def breaker(clock: Clock) -> Breaker:
    return Breaker(clock)


BROKEN = "router.model_failed"


def fail(breaker: Breaker, times: int) -> None:
    for _ in range(times):
        permit = breaker.ask("m", last=False)
        assert permit is not None
        permit.failed(BROKEN)


def test_errors_must_be_in_a_row(breaker: Breaker) -> None:
    for _ in range(3):
        fail(breaker, 4)
        answered = breaker.ask("m", last=False)
        assert answered is not None
        answered.worked()
    assert not breaker.is_paused("m")
    fail(breaker, 5)
    assert breaker.is_paused("m")
    assert breaker.ask("m", last=False) is None
    assert breaker.ask("other", last=False) is not None


def test_only_one_request_is_the_trial(breaker: Breaker, clock: Clock) -> None:
    fail(breaker, 5)
    clock.now = 30
    trial = breaker.ask("m", last=False)
    assert trial is not None
    assert breaker.ask("m", last=False) is None
    trial.dropped()
    trial = breaker.ask("m", last=False)
    assert trial is not None, "The caller hung up, so the next request is the trial"
    trial.worked()
    assert not breaker.is_paused("m")


def test_the_pause_grows_up_to_a_limit(breaker: Breaker, clock: Clock) -> None:
    fail(breaker, 5)
    lengths = []
    for _ in range(12):
        lengths.append(breaker.paused()[0].seconds)
        clock.now += lengths[-1]
        fail(breaker, 1)
    assert lengths[:4] == [30, 60, 90, 120]
    assert lengths[-1] == 300


def test_old_requests_do_not_change_a_pause(breaker: Breaker) -> None:
    before = [breaker.ask("m", last=False) for _ in range(3)]
    fail(breaker, 5)
    last_chance = breaker.ask("m", last=True)
    for permit in (*before, last_chance):
        assert permit is not None
    before[0].worked()  # type: ignore[union-attr]
    before[1].failed(BROKEN)  # type: ignore[union-attr]
    last_chance.failed(BROKEN)  # type: ignore[union-attr]
    assert breaker.paused()[0].seconds == 30


def test_an_error_of_the_request_says_that_the_model_works(breaker: Breaker) -> None:
    fail(breaker, 4)
    permit = breaker.ask("m", last=False)
    assert permit is not None
    permit.failed("router.model_refused_request")
    fail(breaker, 4)
    assert not breaker.is_paused("m")


# Waiting


def test_the_wait_grows() -> None:
    settings = Fallback(first_wait_seconds=1, longest_wait_seconds=5)
    assert [wait_before(n, settings, draw=lambda: 1) for n in (1, 2, 3, 4)] == [1, 2, 4, 5]
    assert wait_before(1, settings, draw=lambda: 0) == 0.5
    assert wait_before(1, settings, asked_for=4) == 4
    assert wait_before(1, settings, asked_for=6) is None


def test_the_time_that_a_model_asks_for() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    assert asked_wait("3") == 3
    assert asked_wait("Thu, 01 Jan 2026 00:00:07 GMT", now) == 7
    assert asked_wait("Thu, 01 Jan 2020 00:00:07 GMT", now) == 0
    assert asked_wait("-1") == 0
    assert [asked_wait(text) for text in (None, "", "soon", "nan", "inf")] == [None] * 5


def test_every_error_of_a_model_has_a_rule() -> None:
    assert {rule.step for rule in RULES.values()} == set(Step)
    stops = {code for code, rule in RULES.items() if rule.step is Step.STOP}
    assert all(RULES[code].sign is Sign.WORKS for code in stops)
