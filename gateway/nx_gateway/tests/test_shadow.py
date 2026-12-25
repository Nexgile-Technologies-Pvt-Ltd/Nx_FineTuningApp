"""A second model answers some requests too. Nobody waits for it, and nobody sees its answer."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest

from nx_gateway import shadow
from nx_gateway.control import Control
from nx_gateway.decide import is_drawn
from nx_gateway.runtime import SettingsFile
from nx_gateway.settings import Budget, Settings, Shadow, Target
from nx_gateway.shadow import Shadows

from .conftest import Gateway, Models, request, target, until
from .standin import ANSWER, StandIn
from .test_conversations import price

pytestmark = pytest.mark.anyio

REAL, SHADOW, OTHER = "target-1", "target-2", "target-3"
REAL_ANSWER = "".join(ANSWER)
SHADOW_ANSWER = "MARKER7S this answer is only for the comparison."
BILLION = 10**9


class Pair:
    """One model answers. The other one works in shadow for all requests of the task."""

    def __init__(self, gateway: Gateway, real: StandIn, second: StandIn, url: str) -> None:
        self.gateway, self.real, self.second = gateway, real, second
        self.local: set[str] = set()
        """The models that share this computer with the real ones."""
        second.plan.text = SHADOW_ANSWER
        self.document = document = gateway.document
        document["targets"].append(target(SHADOW, url, line_id="line-2", version_id="version-2"))
        for one in document["targets"]:
            one |= {"proofs": [{"task": "triage", "evaluation_id": "run"}], "is_free": True}
        document["policy"] = {
            "version_id": "v",
            "number": 1,
            "tasks": ["triage", "letters"],
            "data_classes": ["personal"],
            "regions": ["eu"],
            "rules": [{"id": "r", "name": "Rule", "candidates": [REAL]}],
        }
        document["shadows"] = [
            {"id": "shadow-1", "task": "triage", "target_id": SHADOW, "percent": 100}
        ]
        gateway.apply()

    def change(self, **values: Any) -> None:
        self.document["shadows"][0] |= values
        self.gateway.apply()

    def change_target(self, number: int = 1, **values: Any) -> None:
        self.document["targets"][number] |= values
        self.gateway.apply()

    def allow(self, limit: int, used: int = 0, **owner: str) -> None:
        fields = {"id": "budget", "name": "Sample", "currency": "USD", "used_picos": used}
        owner = owner or {"shadow_id": "shadow-1"}
        self.document["budgets"] = {"each": [fields | {"limit_picos": limit} | owner]}
        self.gateway.apply()

    async def ask(self, **fields: Any) -> httpx2.Response:
        headers = {"x-nx-task": "triage"} | fields.pop("headers", {})
        return await self.gateway.ask(headers=headers, **fields)

    async def shadows(self, requests: int = 1) -> list[dict[str, Any]]:
        """What the log says, when each request has a line for its shadow, too."""
        entries = await self.gateway.entries(2 * requests)
        real = [entry for entry in entries if "shadow" not in entry]
        found = [entry["shadow"] for entry in entries if "shadow" in entry]
        assert {one["request_id"] for one in found} == {entry["id"] for entry in real}
        return found


@pytest.fixture
async def pair(
    gateway: Gateway, standin: StandIn, models: Models, monkeypatch: pytest.MonkeyPatch
) -> Pair:
    second, url = await models.start("the-model-in-shadow")
    pair = Pair(gateway, standin, second, url)
    monkeypatch.setattr(Target, "is_local", property(lambda target: target.id in pair.local))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    return pair


# Nobody gets the answer


@pytest.mark.parametrize("stream", [False, True])
async def test_the_answer_of_a_shadow_never_reaches_a_caller(pair: Pair, stream: bool) -> None:
    """The caller gets the same bytes and headers, with or without a shadow."""
    pair.change(keeps_texts=True)
    with_shadow = await pair.ask(stream=stream)
    [entry] = await pair.shadows()
    assert entry["result"] == "answered" and entry["output_tokens"] == 5
    assert len(pair.second.requests) == 1
    assert "traceparent" in pair.real.headers[0]
    assert "traceparent" not in pair.second.headers[0], "It belongs to no trace of the caller"
    pair.document["shadows"] = []
    pair.gateway.apply()
    without = await pair.ask(stream=stream)
    assert len(pair.second.requests) == 1

    assert with_shadow.content == without.content
    assert set(with_shadow.headers) == set(without.headers)
    assert "MARKER7S" not in f"{with_shadow.text}{with_shadow.headers}"
    assert REAL_ANSWER.split()[0] in with_shadow.text


async def test_the_answer_of_a_shadow_gets_to_no_later_request_either(pair: Pair) -> None:
    """Not to a repeated request, and not to the next question of the conversation."""
    headers = {"x-nx-request-id": "sample-1"}
    first = await pair.ask(headers=headers)
    await pair.shadows()
    assert (await pair.ask(headers=headers)).content == first.content
    assert (len(pair.real.requests), len(pair.second.requests)) == (1, 1)

    messages = [*request()["messages"], first.json()["choices"][0]["message"]]
    messages.append({"role": "user", "content": "And then?"})
    answer = await pair.ask(messages=messages)
    assert "MARKER7S" not in answer.text and REAL_ANSWER in answer.text


async def test_no_text_gets_into_the_log(pair: Pair) -> None:
    pair.change(keeps_texts=True)
    pair.real.plan.text = "MARKER7R"
    await pair.ask(messages=[{"role": "user", "content": "MARKER7Q"}])
    await pair.shadows()
    batch = await pair.gateway.runtime.log.read(after=0, limit=1000, wait_seconds=0)
    assert b"MARKER7" not in batch.encode()


async def test_even_a_mistake_in_this_program_cannot_send_it() -> None:
    with pytest.raises(AssertionError):
        await shadow._nobody({"type": "http.response.body", "body": b"MARKER7S"})


# Nobody waits for it


@pytest.mark.parametrize("stream", [False, True])
async def test_the_real_answer_never_waits_for_the_shadow(pair: Pair, stream: bool) -> None:
    pair.second.plan.hold = asyncio.Event()
    for _ in range(3):
        began = time.perf_counter()
        answer = await pair.ask(stream=stream)
        assert answer.status_code == 200 and time.perf_counter() - began < 1
    await until(lambda: len(pair.second.requests) == 3)
    entries = await pair.gateway.entries(3)
    assert all("shadow" not in entry for entry in entries)
    pair.second.plan.hold.set()
    assert len(await pair.shadows(3)) == 3


async def test_the_shadow_begins_when_the_caller_has_the_whole_answer(pair: Pair) -> None:
    pair.real.plan.piece_seconds = 0.03
    path, body = pair.gateway.path, request(stream=True)
    headers = {"x-nx-task": "triage"}
    async with pair.gateway.http.stream("POST", path, json=body, headers=headers) as answer:
        async for piece in answer.aiter_text():
            if "[DONE]" not in piece:
                assert not pair.second.requests
    await pair.shadows()


async def test_only_a_few_at_the_same_time(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shadow, "MOST_WAITING", 2)
    pair.second.plan.hold = asyncio.Event()
    for _ in range(8):
        await pair.ask()
    await until(lambda: len(pair.second.requests) == shadow.MOST_AT_ONCE)
    assert pair.gateway.runtime.shadows.counts() == {"running": 4, "waiting": 2}
    pair.second.plan.hold.set()
    found = await pair.shadows(8)
    assert sorted(entry["result"] for entry in found) == ["answered"] * 6 + ["skipped"] * 2
    assert {entry["error_code"] for entry in found} == {None, "router.shadow_too_busy"}


async def test_long_requests_do_not_fill_the_memory(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shadow, "MOST_WAITING_BYTES", 10)
    await pair.ask()
    [entry] = await pair.shadows()
    assert entry["error_code"] == "router.shadow_too_busy" and not pair.second.requests


async def test_a_shadow_on_this_computer_gives_way_to_a_real_request(pair: Pair) -> None:
    pair.local = {REAL, SHADOW}
    pair.second.plan.hold = asyncio.Event()
    await pair.ask()
    await until(lambda: pair.second.open == 1)
    pair.real.plan.hold = asyncio.Event()
    asked = asyncio.create_task(pair.ask())
    await until(lambda: pair.real.open == 1 and pair.second.open == 0)
    assert pair.gateway.runtime.shadows.counts() == {"running": 0, "waiting": 1}
    pair.real.plan.hold.set()
    assert (await asked).status_code == 200
    # Now nothing real runs, so both shadows get their turn.
    pair.second.plan.hold.set()
    assert [entry["result"] for entry in await pair.shadows(2)] == ["answered"] * 2


async def test_a_shadow_that_never_gets_its_turn_is_given_up(pair: Pair) -> None:
    pair.local = {REAL, SHADOW}
    pair.second.plan.hold = asyncio.Event()
    for number in range(shadow.MOST_TRIES + 1):
        await pair.ask()
        await until(lambda: pair.second.open == min(number + 1, 3))  # noqa: B023
    found = [e["shadow"] for e in await pair.gateway.entries(5) if "shadow" in e]
    assert [entry["error_code"] for entry in found] == ["router.shadow_too_busy"]


# Which requests


def test_the_share_fits_and_a_larger_one_only_adds_requests() -> None:
    names = [f"request-{number}" for number in range(10_000)]
    drawn: set[str] = set()
    for percent in (1, 10, 50, 100):
        one = Shadow(id="shadow-1", task="triage", target_id=SHADOW, percent=percent)
        now = {name for name in names if is_drawn(one.id, one.percent, name)}
        assert abs(len(now) / 100 - percent) < 2 and drawn < now
        drawn = now


async def test_only_whole_answers_of_the_task_get_a_shadow(pair: Pair) -> None:
    await pair.ask(headers={"x-nx-task": "letters"})
    await pair.gateway.ask()
    pair.real.plan.status = 400
    await pair.ask()
    await asyncio.sleep(0.05)
    assert not pair.second.requests
    assert all("shadow" not in entry for entry in await pair.gateway.entries(3))


async def test_the_same_model_never_answers_twice(pair: Pair) -> None:
    pair.change(target_id=REAL)
    await pair.ask()
    await asyncio.sleep(0.05)
    assert len(pair.real.requests) == 1


async def test_only_the_real_request_may_run_a_tool(pair: Pair) -> None:
    """The service runs a web search by itself, so a second request would run a second one."""
    await pair.ask(tools=[{"type": "web_search"}])
    [entry] = await pair.shadows()
    assert (entry["result"], entry["error_code"]) == ("skipped", "router.shadow_runs_a_tool")
    assert len(pair.real.requests) == 1 and not pair.second.requests


async def test_a_tool_of_the_agent_that_the_shadow_wants_runs_nowhere(pair: Pair) -> None:
    """The agent runs its own tools, and it never hears that the shadow wants one."""
    pair.change(keeps_texts=True)
    pair.second.plan.tool_call = True
    tool = {"type": "function", "function": {"name": "find_claim", "parameters": {}}}
    answer = await pair.ask(tools=[tool])
    assert "find_claim" not in answer.text
    [entry] = await pair.shadows()
    assert entry["calls_tools"] is True and entry["waits_for_score"] is False


async def test_hard_limits_count_for_the_shadow_too(pair: Pair) -> None:
    pair.change_target(0, region="eu")
    pair.change_target(1, region="us")
    await pair.ask(headers={"x-nx-region": "eu"})
    [entry] = await pair.shadows()
    assert entry["result"] == "skipped" and entry["error_code"] == "router.region_not_allowed"
    assert not pair.second.requests


async def test_a_model_without_passed_tests_or_without_a_licence_gets_nothing(pair: Pair) -> None:
    pair.change_target(proofs=[])
    await pair.ask()
    await pair.shadows()
    refusal = {"code": "models.licence_not_checked", "reason": "Sample reason."}
    pair.change_target(proofs=[{"task": "triage", "evaluation_id": "run"}], refusal=refusal)
    await pair.ask()
    found = await pair.shadows(2)
    assert [e["error_code"] for e in found] == ["router.not_passed", "models.licence_not_checked"]
    assert not pair.second.requests


async def test_a_shadow_that_was_stopped_does_not_run_any_more(pair: Pair) -> None:
    pair.second.plan.hold = asyncio.Event()
    for _ in range(shadow.MOST_AT_ONCE + 1):
        await pair.ask()
    await until(lambda: len(pair.second.requests) == shadow.MOST_AT_ONCE)
    pair.document["shadows"] = []
    pair.gateway.apply()
    pair.second.plan.hold.set()
    codes = [entry["error_code"] for entry in await pair.shadows(shadow.MOST_AT_ONCE + 1)]
    assert sorted(codes, key=str) == [None] * shadow.MOST_AT_ONCE + ["router.shadow_stopped"]


async def test_the_gateway_stops_without_waiting_for_shadows(pair: Pair) -> None:
    pair.second.plan.hold = asyncio.Event()
    for _ in range(shadow.MOST_AT_ONCE + 1):
        await pair.ask()
    await until(lambda: len(pair.second.requests) == shadow.MOST_AT_ONCE)
    async with asyncio.timeout(1):
        await pair.gateway.runtime.shadows.close()
    found = await pair.shadows(shadow.MOST_AT_ONCE + 1)
    assert {entry["error_code"] for entry in found} == {"router.shadow_stopped"}


# What goes to the model


async def test_new_settings_do_not_end_a_shadow_that_goes_on(pair: Pair) -> None:
    """The engine sends them often, for example when somebody adds another agent."""
    pair.second.plan.hold = asyncio.Event()
    for _ in range(shadow.MOST_AT_ONCE + 1):
        await pair.ask()
    pair.change(percent=50)
    pair.change_target(name="Sample: another name")
    pair.second.plan.hold.set()
    found = await pair.shadows(shadow.MOST_AT_ONCE + 1)
    assert {entry["result"] for entry in found} == {"answered"}


async def test_the_model_in_shadow_gets_the_same_question(pair: Pair) -> None:
    fields = {"temperature": 0.3, "store": True, "metadata": {"case": "sample"}, "logprobs": True}
    await pair.ask(stream=True, **fields)
    [entry] = await pair.shadows()
    [real], [second] = pair.real.requests, pair.second.requests
    assert (second["messages"], second["temperature"]) == (real["messages"], 0.3)
    # Nothing about it is kept at the service, and nobody reads it word by word.
    assert not second.keys() & {"stream", "stream_options", "store", "metadata", "logprobs"}
    assert entry["real"]["target_id"] == REAL and entry["target_id"] == SHADOW
    assert entry["total_ms"] > 0 and entry["real"]["total_ms"] > 0


@pytest.mark.parametrize(("status", "code"), [(500, "router.model_error"), (400, "too_long")])
async def test_errors_of_the_shadow_stay_in_the_shadow(pair: Pair, status: int, code: str) -> None:
    pair.second.plan.status = status
    for _ in range(12):
        assert (await pair.ask()).status_code == 200
    found = await pair.shadows(12)
    assert {entry["result"] for entry in found} == {"failed"}
    # It is not paused for real requests, whose errors are counted apart.
    assert pair.gateway.runtime.breaker.paused() == []


# Budgets


async def test_without_a_budget_of_its_own_no_shadow_may_cost_anything(pair: Pair) -> None:
    pair.change_target(prices=price(2), is_free=False)
    await pair.ask()
    [entry] = await pair.shadows()
    assert entry["error_code"] == "router.budget_unknown" and not pair.second.requests


async def test_the_budget_ends_the_shadow_and_not_the_real_request(pair: Pair) -> None:
    pair.change_target(prices=price(2), is_free=False)
    pair.allow(100 * BILLION)
    await pair.ask(max_tokens=5)
    [entry] = await pair.shadows()
    assert entry["result"] == "answered"
    [used] = pair.gateway.runtime.tally.used(datetime.now(UTC)).values()
    assert used > 0
    pair.allow(used)
    answers = [await pair.ask(max_tokens=5) for _ in range(3)]
    assert [answer.status_code for answer in answers] == [200] * 3
    found = await pair.shadows(4)
    assert [e["error_code"] for e in found] == [None] + ["router.budget_reached"] * 3


async def test_a_shadow_uses_nothing_of_the_budget_of_the_agent(pair: Pair) -> None:
    pair.change_target(prices=price(2), is_free=False)
    each = {"agent_id": "agent-1"}, {"shadow_id": "shadow-1"}, {"project_id": "project-1"}
    limits = (0, 100 * BILLION, 100 * BILLION)
    pair.document["budgets"] = {
        "each": [
            {"id": "/".join(owner), "name": "B", "currency": "USD", "used_picos": 0}
            | {"limit_picos": limit, **owner}
            for owner, limit in zip(each, limits, strict=True)
        ]
    }
    pair.gateway.apply()
    await pair.ask(max_tokens=5)
    [entry] = await pair.shadows()
    assert (entry["result"], entry["error_code"]) == ("answered", None)
    used = pair.gateway.runtime.tally.used(datetime.now(UTC))
    assert used["agent_id"] == 0 and used["shadow_id"] == used["project_id"] > 0


# Texts for the engine


async def test_the_engine_fetches_the_texts_once(pair: Pair, tmp_path: Path) -> None:
    pair.change(keeps_texts=True)
    await pair.ask(messages=[{"role": "user", "content": "A sample question"}])
    [entry] = await pair.shadows()
    assert entry["waits_for_score"] is True
    file = SettingsFile(tmp_path / "settings.json", "sample-control-token")
    control = Control(pair.gateway.runtime, pair.gateway.listener, file, "sample-control-token")
    transport = httpx2.ASGITransport(app=control.app())
    async with httpx2.AsyncClient(transport=transport, base_url="http://control") as client:
        assert (await client.post("/control/shadows/take", json={"most": 4})).status_code == 401
        client.headers["authorization"] = "Bearer sample-control-token"
        [texts] = (await client.post("/control/shadows/take", json={"most": 4})).json()["texts"]
        assert texts["messages"] == [{"role": "user", "content": "A sample question"}]
        assert (texts["real"], texts["shadow"]) == (REAL_ANSWER, SHADOW_ANSWER)
        assert texts["shadow_id"] == "shadow-1" and texts["local_only"] is False
        assert (await client.post("/control/shadows/take", json={"most": 4})).json() == {
            "texts": []
        }
    assert not list(tmp_path.iterdir())


async def test_texts_wait_only_when_somebody_scores_them(pair: Pair) -> None:
    await pair.ask()
    [entry] = await pair.shadows()
    assert entry["waits_for_score"] is False
    assert pair.gateway.runtime.shadows.take_texts() == []


async def test_texts_that_nobody_fetches_are_thrown_away(
    pair: Pair, monkeypatch: pytest.MonkeyPatch
) -> None:
    pair.change(keeps_texts=True)
    monkeypatch.setattr(shadow, "KEEP_TEXTS_SECONDS", 0.05)
    await pair.ask()
    await pair.shadows()
    shadows: Shadows = pair.gateway.runtime.shadows
    assert len(shadows._texts) == 1
    await until(lambda: not shadows._texts)
    monkeypatch.setattr(shadow, "KEEP_TEXTS_SECONDS", 60)
    monkeypatch.setattr(shadow, "MOST_TEXTS", 2)
    for _ in range(4):
        await pair.ask()
    await pair.shadows(5)
    assert len(shadows.take_texts()) == 2


async def test_texts_with_a_hard_limit_must_stay_on_this_computer(pair: Pair) -> None:
    pair.change(keeps_texts=True)
    pair.document["policy"]["limits"] = [
        {
            "id": "limit",
            "name": "Personal data",
            "when": {"data_classes": ["personal"]},
            "kinds": ["tuned"],
        }
    ]
    pair.document["policy"]["data_classes"] = ["personal", "public"]
    pair.gateway.apply()
    await pair.ask(headers={"x-nx-data-class": "public"})
    await pair.ask(headers={"x-nx-data-class": "personal"})
    await pair.shadows(2)
    found = pair.gateway.runtime.shadows.take_texts()
    assert [texts.local_only for texts in found] == [False, True]


@pytest.mark.parametrize(
    "messages",
    [
        [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:"}}]}],
        [{"role": "tool", "content": "x", "tool_call_id": "1"}],
        [{"role": "user", "content": "x"}, {"role": "assistant", "content": "y"}],
        [{"role": "assistant", "content": None, "tool_calls": [{}]}],
        [],
        "x",
    ],
)
def test_what_is_no_plain_question_is_not_scored(messages: object) -> None:
    assert shadow.plain_messages(messages) is None


def test_plain_questions_in_both_forms() -> None:
    parts = [{"type": "text", "text": "A "}, {"type": "text", "text": "question"}]
    messages = [{"role": "developer", "content": "Be short."}, {"role": "user", "content": parts}]
    assert shadow.plain_messages(messages) == [
        {"role": "system", "content": "Be short."},
        {"role": "user", "content": "A question"},
    ]


# Settings


def test_settings_that_do_not_fit_together_are_refused() -> None:
    def settings(*shadows: dict[str, Any]) -> Settings:
        targets = [target(REAL, "http://127.0.0.1:9/v1")]
        document = {"schema": "nx.gateway/v1", "targets": targets, "shadows": shadows}
        return Settings.model_validate(document)

    one = {"id": "s", "task": "triage", "target_id": REAL, "percent": 5}
    assert settings(one).shadows[0].percent == 5
    with pytest.raises(ValueError, match="unknown target"):
        settings(one | {"target_id": OTHER})
    with pytest.raises(ValueError, match="task in shadow"):
        settings(one, one | {"id": "s-2"})
    with pytest.raises(ValueError, match="belongs to one"):
        Budget(
            id="b",
            name="B",
            currency="USD",
            limit_picos=1,
            used_picos=0,
            shadow_id="s",
            agent_id="a",
        )
