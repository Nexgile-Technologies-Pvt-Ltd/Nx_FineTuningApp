"""Copies for `traces`: what is in them, what is never copied, and that nothing waits for them."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from nx_gateway.copies import Copies
from nx_gateway.log import Entry
from nx_gateway.settings import Agent

from .conftest import Gateway, request, until
from .standin import StandIn

pytestmark = pytest.mark.anyio
MARKER = "marker.person@example.com"
YES = {"x-nx-consent": "yes"}
ENTRY_TIME = datetime(2026, 11, 2, 9, tzinfo=UTC)


def capture(gateway: Gateway, how: str | None = "with_yes") -> None:
    gateway.document["agents"][0]["capture"] = how
    gateway.apply()


async def read(gateway: Gateway, instance: str | None = None, after: int = 0) -> dict[str, Any]:
    # An entry is in the log a moment after the caller has its answer.
    content = await gateway.runtime.copies.read(
        instance=instance, after=after, limit=100, wait_seconds=1
    )
    found: dict[str, Any] = json.loads(content)
    return found


async def test_without_the_switch_there_is_no_copy(gateway: Gateway) -> None:
    await gateway.ask(headers=YES)
    await gateway.entries(1)
    found = await gateway.runtime.copies.read(instance=None, after=0, limit=9, wait_seconds=0)
    assert json.loads(found)["copies"] == []


async def test_a_request_that_says_yes(gateway: Gateway) -> None:
    capture(gateway)
    headers = YES | {"x-nx-keep-days": "7", "x-nx-user": "Sample user", "x-nx-task": "auto"}
    await gateway.ask(headers=headers, temperature=0.2)
    (copy,) = (await read(gateway))["copies"]
    (entry,) = await gateway.entries(1)
    assert copy["id"] == entry["id"]
    assert copy["request"] == request(temperature=0.2)
    assert copy["answer"] == {"role": "assistant", "content": "Sample answer from a stand-in."}
    assert (copy["is_whole"], copy["finish_reason"]) == (True, "stop")
    assert (copy["consent"], copy["keep_days"]) == ("yes", 7)
    assert copy["model"] == gateway.runtime.book.targets[entry["target_id"]].name
    assert copy["user_digest"] == entry["user_digest"] != "Sample user"


async def test_a_stream_is_put_together(gateway: Gateway, standin: StandIn) -> None:
    capture(gateway, "all")
    await gateway.ask(stream=True)
    standin.plan.tool_call = True
    await gateway.ask(stream=True, tools=[{"type": "function", "function": {"name": "x"}}])
    await until(lambda: gateway.runtime.log.waiting == 2)
    texts, tools = (await read(gateway))["copies"]
    assert texts["answer"]["content"] == "Sample answer from a stand-in."
    (call,) = tools["answer"]["tool_calls"]
    assert call["id"]
    assert json.loads(call["function"]["arguments"]) == {"number": "sample-1"}


async def test_a_stream_that_breaks_off_is_not_whole(gateway: Gateway, standin: StandIn) -> None:
    capture(gateway, "all")
    standin.plan.break_after = 3
    await gateway.ask(stream=True)
    (copy,) = (await read(gateway))["copies"]
    assert copy["answer"]["content"] == "Sample answer "
    assert not copy["is_whole"]


async def test_no_copy_without_a_yes_only_a_count(gateway: Gateway) -> None:
    capture(gateway)
    for headers in ({}, {"x-nx-consent": "no"}, {"x-nx-consent": "maybe"}):
        await gateway.ask(headers=headers)
    await until(lambda: gateway.runtime.log.waiting == 3)
    found = await read(gateway)
    assert found["copies"] == []
    (counted,) = found["not_given"]
    assert (counted["reason"], counted["count"]) == ("no_consent", 3)
    # The reader has stored it, so it is not counted twice.
    again = await gateway.runtime.copies.read(
        instance=found["instance"], after=found["last"], limit=9, wait_seconds=0
    )
    assert json.loads(again)["not_given"] == []


async def test_a_yes_is_taken_back_also_when_capture_is_off(gateway: Gateway) -> None:
    await gateway.ask(headers={"x-nx-consent": "withdrawn", "x-nx-user": "Sample user"})
    (copy,) = (await read(gateway))["copies"]
    assert copy["withdrawn"] is True
    assert copy["user_digest"]
    assert "request" not in copy


async def test_requests_of_a_test_field_are_not_copied(gateway: Gateway) -> None:
    capture(gateway, "all")
    gateway.document["keys"][0]["is_test"] = True
    gateway.apply()
    await gateway.ask()
    await gateway.entries(1)
    found = await gateway.runtime.copies.read(instance=None, after=0, limit=9, wait_seconds=0)
    assert json.loads(found)["copies"] == []


async def test_the_log_never_gets_a_text(
    gateway: Gateway, caplog: pytest.LogCaptureFixture
) -> None:
    capture(gateway, "all")
    await gateway.ask(messages=[{"role": "user", "content": f"Write to {MARKER}"}])
    (copy,) = (await read(gateway))["copies"]
    assert MARKER in json.dumps(copy)
    assert MARKER not in json.dumps(await gateway.entries(1))
    assert MARKER not in caplog.text


async def test_the_oldest_copies_go_when_nobody_fetches_them() -> None:
    copies = Copies(max_waiting=2_000, max_copy=1_000)
    agent = Agent(
        id="agent-1", slug="a", name="Sample", project_id="p", target_id=None, capture="all"
    )

    def add(name: str, size: int = 100) -> None:
        copy = copies.begin(agent, {}, request(user=name), size)
        assert copy is not None
        entry = Entry(id=name, at=ENTRY_TIME, operation="chat/completions")
        entry.project_id = "p"
        copies.add(copy, agent, entry)

    for number in range(20):
        add(str(number))
    add("large", 1_001)
    found = json.loads(await copies.read(instance=None, after=0, limit=100, wait_seconds=0))
    kept = [copy["id"] for copy in found["copies"]]
    assert kept
    assert kept[-1] == "19"
    counts = {it["reason"]: it["count"] for it in found["not_given"]}
    assert counts == {"no_room": 20 - len(kept), "too_large": 1}
