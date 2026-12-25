"""A request that is too hard for a small model goes to a stronger one, and the log says why."""

from __future__ import annotations

import json
import math
import random
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
import pytest

from nx_gateway.familiar import learn
from nx_gateway.log import EntryLog
from nx_gateway.settings import Settings

from .conftest import Gateway, Models, target, until
from .standin import ANSWER, StandIn
from .test_conversations import price
from .test_signals import question

pytestmark = pytest.mark.anyio

SMALL, STRONG = "target-1", "target-2"
UNSURE = math.log(0.5)
WHOLE_ANSWER = "".join(ANSWER)
MARKER = "MARKER9X"


class Two:
    """A small model that has every request, and a stronger one for the hard cases."""

    def __init__(self, gateway: Gateway, small: StandIn, strong: StandIn, url: str) -> None:
        self.gateway, self.small, self.strong = gateway, small, strong
        self.messages: list[dict[str, Any]] = []
        document = gateway.document
        document["targets"].append(target(STRONG, url, prices=price(20)))
        document["targets"][0] |= {"prices": price(1), "kind": "tuned"}
        for one in document["targets"]:
            one["proofs"] = [{"task": "triage", "evaluation_id": "run"}]
        self.rule: dict[str, Any] = {
            "id": "hard-1",
            "name": "Sample",
            "to": STRONG,
            "least_confidence": 0.7,
            "checks": ["empty", "not_json", "tool_call"],
            "unfamiliar": True,
        }
        document["policy"] = {
            "version_id": "v",
            "number": 1,
            "tasks": ["triage"],
            "data_classes": ["personal"],
            "rules": [{"id": "r", "name": "Rule", "candidates": [SMALL]}],
            "hard_cases": [self.rule],
        }
        strong.plan.text = "The better sample answer."
        gateway.apply()

    async def ask(self, text: str = "Hello", **fields: Any) -> httpx2.Response:
        headers = {"x-nx-task": "triage"} | fields.pop("headers", {})
        messages = fields.pop("messages", [{"role": "user", "content": text}])
        return await self.gateway.ask(messages=messages, headers=headers, **fields)

    async def say(self, text: str = "Hello", **fields: Any) -> httpx2.Response:
        """The next question of one conversation."""
        self.messages.append({"role": "user", "content": text})
        answer = await self.ask(messages=self.messages, **fields)
        if fields.get("stream"):
            pieces = [json.loads(e[6:]) for e in answer.text.split("\n\n") if e[:7] == "data: {"]
            deltas = [c["delta"].get("content") or "" for p in pieces for c in p["choices"]]
            self.messages.append({"role": "assistant", "content": "".join(deltas)})
        else:
            self.messages.append(answer.json()["choices"][0]["message"])
        return answer

    @property
    def asked(self) -> tuple[int, int]:
        return len(self.small.requests), len(self.strong.requests)

    async def hard(self, count: int = 1) -> dict[str, Any]:
        return (await self.gateway.entries(count))[-1]["details"]["hard_case"]  # type: ignore[no-any-return]


@pytest.fixture
async def two(gateway: Gateway, standin: StandIn, models: Models) -> Two:
    strong, url = await models.start("the-strong-one")
    return Two(gateway, standin, strong, url)


def said(answer: httpx2.Response) -> str:
    return answer.json()["choices"][0]["message"]["content"]  # type: ignore[no-any-return]


# Each signal


async def test_a_sure_answer_goes_to_the_caller_as_it_came(two: Two) -> None:
    two.small.plan.raw = b'{"choices": [{"message": {"content": "x \\u00e4"}}],  "own": 1.50}'
    answer = await two.ask()
    assert answer.content == two.small.plan.raw
    assert "x-nx-passed-up" not in answer.headers and "server-timing" in answer.headers
    assert two.asked == (1, 0)
    [entry] = await two.gateway.entries()
    assert "hard_case" not in entry["details"] and entry["result"] == "answered"
    assert entry["details"]["confidence"] is None  # this answer does not say it


async def test_low_confidence(two: Two) -> None:
    two.small.plan.logprob = UNSURE
    answer = await two.ask()
    assert said(answer) == "The better sample answer."
    assert answer.headers["x-nx-passed-up"] == "low_confidence"
    assert two.asked == (1, 1)
    # The caller did not ask for the confidence, so it does not see it, and the stronger
    # model was not asked for it.
    assert two.small.requests[0]["logprobs"] is True
    assert "logprobs" not in two.strong.requests[0]
    [entry] = await two.gateway.entries()
    assert entry["details"]["confidence"] == 0.5
    assert entry["details"]["hard_case"]["first"].pop("total_ms") > 0
    assert entry["details"]["hard_case"] == {
        "rule_id": "hard-1",
        "to_target_id": STRONG,
        "signal": "low_confidence",
        "what": "unsure",
        "value": 0.5,
        "limit": 0.7,
        "outcome": "passed_up",
        "first": {
            "target_id": SMALL,
            "kind": "tuned",
            "line_id": "line-1",
            "version_id": "version-1",
            "endpoint_id": None,
            "input_tokens": 12,
            "cached_input_tokens": 4,
            "output_tokens": 5,
            "usage_estimated": False,
        },
    }
    assert (entry["target_id"], entry["result"], entry["failed_models"]) == (
        STRONG,
        "answered",
        [],
    )
    assert entry["decision"]["plan"] == [STRONG, SMALL]
    assert entry["decision"]["reason"] == (
        "This is a hard case, so “Sample: target-2” gets it. "
        "Another model was too unsure of its answer."
    )


async def test_a_confidence_that_nobody_asked_for_stays_here(two: Two) -> None:
    answer = await two.ask()
    [choice] = answer.json()["choices"]
    assert (choice["message"]["content"], choice["logprobs"]) == (WHOLE_ANSWER, None)
    stream = await two.ask(stream=True)
    assert WHOLE_ANSWER.split()[0] in stream.text and '"logprob"' not in stream.text
    # An agent that wants it gets it.
    answer = await two.ask(logprobs=True, top_logprobs=3)
    assert len(answer.json()["choices"][0]["logprobs"]["content"]) == 5
    assert two.small.requests[-1]["top_logprobs"] == 3
    entries = await two.gateway.entries(3)
    assert [entry["details"]["confidence"] for entry in entries] == [pytest.approx(0.9048)] * 3


@pytest.mark.parametrize("status", [400, 403, 422])
async def test_a_service_that_refuses_to_say_how_sure_it_is(two: Two, status: int) -> None:
    two.small.plan.refuses_logprobs = status
    for _ in range(2):
        assert said(await two.ask()) == WHOLE_ANSWER
    assert ["logprobs" in request for request in two.small.requests] == [True, False, False]
    # It may still allow it for streams.
    await two.ask(stream=True)
    assert "logprobs" in two.small.requests[3]
    entries = await two.gateway.entries(3)
    assert {entry["details"]["confidence"] for entry in entries} == {None}
    assert not two.gateway.runtime.breaker.paused()


async def test_a_wrong_request_does_not_turn_the_signal_off(two: Two) -> None:
    two.small.plan.status = 400
    assert (await two.ask()).status_code == 400
    assert not two.gateway.runtime.no_confidence


async def test_a_failed_check(two: Two) -> None:
    answer = await two.ask(response_format={"type": "json_object"})
    assert answer.headers["x-nx-passed-up"] == "failed_check"
    hard = await two.hard()
    assert (hard["signal"], hard["what"], hard["outcome"]) == (
        "failed_check",
        "not_json",
        "passed_up",
    )


async def test_a_wrong_call_of_a_tool_in_a_loop(two: Two) -> None:
    """The agent has not seen the call yet, so no tool has run."""
    two.small.plan.tool_call = two.strong.plan.tool_call = True
    two.small.plan.arguments = '{"number": '
    tool = {"type": "function", "function": {"name": "find_claim"}}
    messages = [{"role": "user", "content": "Hello"}, {"role": "tool", "content": "Result"}]
    answer = await two.ask(messages=messages, tools=[tool])
    [call] = answer.json()["choices"][0]["message"]["tool_calls"]
    assert call["function"]["arguments"] == '{"number": "sample-1"}'
    assert (await two.hard())["what"] == "arguments_not_json"


@pytest.mark.parametrize("stream", [False, True])
async def test_an_unfamiliar_question_does_not_reach_the_small_model(
    two: Two, stream: bool
) -> None:
    chance = random.Random(1)
    profile = learn(question(chance) for _ in range(200))
    assert profile is not None
    two.gateway.change_target(familiar=profile.model_dump())
    await two.ask(question(chance), stream=stream)
    assert two.asked == (1, 0)
    text = f"Please write a poem about the sea {MARKER}"
    answer = await two.ask(text, stream=stream)
    assert two.asked == (1, 1) and "The better sample answer." in answer.text
    assert answer.headers["x-nx-passed-up"] == "unfamiliar"
    hard = await two.hard(2)
    assert "first" not in hard
    assert (hard["signal"], hard["what"], hard["value"]) == ("unfamiliar", "unknown_words", 1)
    # The same words as the result of a tool are no question.
    messages = [{"role": "user", "content": text}, {"role": "tool", "content": text}]
    await two.ask(messages=messages, stream=stream)
    assert two.asked == (2, 1)


# Not passed up


async def test_the_stronger_model_is_not_allowed_for_this_data(two: Two) -> None:
    limit = {"id": "l", "name": "Only at home", "when": {"data_classes": ["personal"]}}
    two.gateway.document["policy"]["limits"] = [limit | {"regions": ["eu"]}]
    two.gateway.document["targets"][1]["region"] = "us"
    two.gateway.document["targets"][0]["region"] = "eu"
    two.gateway.apply()
    two.small.plan.logprob = UNSURE
    personal = {"x-nx-data-class": "personal"}
    answer = await two.ask(headers=personal)
    assert said(answer) == WHOLE_ANSWER and two.asked == (1, 0)
    mark = "low_confidence; reason=router.region_not_allowed"
    assert answer.headers["x-nx-not-passed-up"] == mark
    hard = await two.hard()
    assert (hard["outcome"], hard["reason_code"]) == ("not_allowed", "router.region_not_allowed")
    assert "“Only at home”" in hard["reason"]
    [entry] = await two.gateway.entries()
    assert (entry["target_id"], entry["output_tokens"]) == (SMALL, 5)
    # In a stream, the mark comes at the end. The OpenAI client does not mind it.
    stream = await two.ask(headers=personal, stream=True)
    assert f": x-nx-not-passed-up: {mark}\n\ndata: [DONE]" in stream.text
    events = await two.gateway.openai.chat.completions.create(
        model="auto",
        messages=[{"role": "user", "content": "Hello"}],
        stream=True,
        extra_headers=personal | {"x-nx-task": "triage"},
    )
    pieces = [event.choices[0].delta.content or "" async for event in events]
    assert "".join(pieces) == WHOLE_ANSWER
    # Other data may go.
    assert said(await two.ask(headers={"x-nx-data-class": "public"})) == WHOLE_ANSWER


async def test_a_model_without_proof_gets_no_hard_case(two: Two) -> None:
    two.gateway.document["targets"][1]["proofs"] = []
    two.gateway.apply()
    two.small.plan.logprob = UNSURE
    answer = await two.ask()
    assert answer.headers["x-nx-not-passed-up"] == "low_confidence; reason=router.not_passed"
    assert two.asked == (1, 0)


@pytest.mark.parametrize("status", [400, 401, 500])
async def test_the_stronger_model_fails(two: Two, status: int) -> None:
    two.gateway.document["fallback"] = {"repeats": 0}
    two.gateway.apply()
    two.small.plan.logprob, two.strong.plan.status = UNSURE, status
    answer = await two.say()
    assert (answer.status_code, said(answer)) == (200, WHOLE_ANSWER)
    assert answer.headers["x-nx-not-passed-up"].startswith("low_confidence; reason=router.model_")
    [entry] = await two.gateway.entries()
    assert (entry["target_id"], entry["result"], entry["status"]) == (SMALL, "answered", 200)
    assert (entry["input_tokens"], entry["output_tokens"]) == (12, 5)
    assert entry["details"]["hard_case"]["outcome"] == "failed"
    assert "first" not in entry["details"]["hard_case"]
    assert [model["target_id"] for model in entry["failed_models"]] == [STRONG]
    assert entry["decision"]["plan"] == [SMALL]
    # The conversation is still known by the answer that the caller got.
    two.small.plan.logprob = -0.1
    await two.say("And now?")
    [_, entry] = await two.gateway.entries(2)
    assert entry["details"]["conversation"] == {"by": "text", "state": "kept"}


async def test_the_stronger_model_takes_too_long(two: Two) -> None:
    two.small.plan.logprob, two.strong.plan.wait_seconds = UNSURE, 30
    answer = await two.ask(headers={"x-nx-time-limit": "0.6"})
    assert said(answer) == WHOLE_ANSWER
    assert answer.headers["x-nx-not-passed-up"].endswith("reason=router.time_limit")
    await until(lambda: two.strong.open == 0)


async def test_a_paused_model_is_not_asked(two: Two) -> None:
    two.gateway.document["fallback"] = {"repeats": 0, "errors_before_pause": 1}
    two.gateway.apply()
    two.small.plan.logprob, two.strong.plan.status = UNSURE, 500
    for _ in range(2):
        answer = await two.ask()
    assert answer.headers["x-nx-not-passed-up"].endswith("reason=router.model_paused")
    assert two.asked == (2, 1)


async def test_a_question_that_is_too_long_for_the_stronger_model(two: Two) -> None:
    """The small model has counted 12 tokens, so nobody has to guess."""
    two.small.plan.logprob = UNSURE
    two.gateway.document["targets"][1]["context_tokens"] = 100
    two.gateway.apply()
    answer = await two.ask(max_tokens=89)
    code = "router.conversation_too_long"
    assert answer.headers["x-nx-not-passed-up"] == f"low_confidence; reason={code}"
    assert two.asked == (1, 0)
    assert "x-nx-passed-up" in (await two.ask(max_tokens=88)).headers


async def test_a_service_that_runs_tools_itself_is_not_asked_twice(two: Two) -> None:
    """The small model may have run a tool already. The next question can go up."""
    two.small.plan.logprob = UNSURE
    search = [{"type": "web_search"}]
    answer = await two.ask(tools=search)
    assert answer.headers["x-nx-not-passed-up"].endswith("reason=router.next_question")
    answer = await two.ask(tools=search, headers={"x-nx-repeat": "safe"})
    assert "x-nx-passed-up" in answer.headers


async def test_requests_that_the_rule_is_not_for(two: Two) -> None:
    two.small.plan.logprob = UNSURE
    two.rule["tasks"] = ["summary"]
    two.gateway.document["policy"]["tasks"].append("summary")
    two.gateway.apply()
    assert said(await two.ask()) == WHOLE_ANSWER
    # The usual model of the agent is the stronger one, so there is nothing to pass up.
    two.rule["tasks"] = []
    two.gateway.document["agents"][0]["target_id"] = STRONG
    two.gateway.document["policy"]["rules"] = []
    two.gateway.apply()
    assert said(await two.ask()) == "The better sample answer."
    entries = await two.gateway.entries(2)
    assert all("hard_case" not in entry["details"] for entry in entries)


# Conversations


async def test_a_streamed_answer_goes_up_only_at_the_next_question(two: Two) -> None:
    two.small.plan.logprob = UNSURE
    answer = await two.say(stream=True)
    assert two.asked == (1, 0)
    assert "x-nx-not-passed-up: low_confidence; reason=router.next_question" in answer.text
    assert '"logprob"' not in answer.text
    answer = await two.say("And now?", stream=True)
    assert answer.headers["x-nx-passed-up"] == "low_confidence"
    assert two.asked == (1, 1)
    # From now on it stays there, also when nothing is wrong any more.
    await two.say("Thank you.")
    assert two.asked == (1, 2)
    entries = await two.gateway.entries(3)
    hard = [entry["details"]["hard_case"] for entry in entries]
    assert [one["outcome"] for one in hard] == ["next_question", "passed_up", "stays"]
    assert hard[0]["value"] == hard[1]["value"] == 0.5
    steps = [entry["details"]["conversation"] for entry in entries]
    assert [step["state"] for step in steps] == ["new", "changed", "kept"]
    assert (steps[1]["from_target_id"], steps[1]["reason_code"]) == (
        SMALL,
        "router.low_confidence",
    )
    assert len({entry["conversation_digest"] for entry in entries}) == 1
    # A new conversation begins with the small model.
    await two.ask("Something else")
    assert two.asked[0] == 2


@pytest.mark.parametrize("named", [False, True])
async def test_a_long_conversation_with_tools(two: Two, named: bool) -> None:
    """In the middle of a tool loop, an unsure answer changes nothing. The next question of
    the user goes up, and the whole rest of the conversation stays there."""
    headers = {"x-nx-conversation": "case 7"} if named else {}
    tools = [{"type": "function", "function": {"name": "find_claim"}}]

    async def turn(calls: bool, stream: bool) -> None:
        two.small.plan.tool_call = two.strong.plan.tool_call = calls
        await two_say(stream)

    async def two_say(stream: bool) -> None:
        fields: Any = {
            "model": "auto",
            "messages": two.messages,
            "tools": tools,
            "extra_headers": headers | {"x-nx-task": "triage"},
        }
        client = two.gateway.openai.chat.completions
        if stream:
            async with client.stream(**fields) as events:
                message: Any = (await events.get_final_completion()).choices[0].message
        else:
            message = (await client.create(**fields)).choices[0].message
        two.messages.append(message.model_dump(exclude_none=True, exclude={"parsed"}))
        for call in message.tool_calls or ():
            result = {"role": "tool", "tool_call_id": call.id, "content": "Result"}
            two.messages.append(result)

    two.messages = [{"role": "user", "content": "Hello"}]
    await turn(calls=True, stream=True)
    await turn(calls=True, stream=False)
    two.small.plan.logprob = UNSURE
    await turn(calls=False, stream=True)  # the last answer of the loop, and it is unsure
    assert two.asked == (3, 0)
    two.messages.append({"role": "user", "content": "Next question"})
    for number in range(6):
        await turn(calls=number % 3 != 2, stream=number % 2 == 0)
        if number == 2:
            two.messages.append({"role": "user", "content": "One more"})
    assert two.asked == (3, 6)
    entries = await two.gateway.entries(9)
    steps = [entry["details"]["conversation"]["state"] for entry in entries]
    assert steps == ["new", "kept", "kept", "changed"] + ["kept"] * 5
    outcomes = [e["details"].get("hard_case", {}).get("outcome") for e in entries]
    assert outcomes == [None, None, "next_question", "passed_up"] + ["stays"] * 5


async def test_the_sign_waits_until_the_tool_has_answered(two: Two) -> None:
    two.small.plan.logprob = UNSURE
    headers = {"x-nx-conversation": "case 8"}
    await two.ask(headers=headers, stream=True)
    two.small.plan.logprob = -0.1
    loop = [{"role": "user", "content": "Hello"}, {"role": "tool", "content": "Result"}]
    await two.ask(messages=loop, headers=headers)
    assert two.asked == (2, 0)
    await two.ask("And now?", headers=headers)
    assert two.asked == (2, 1)
    # After its time, the conversation begins again with the small model.
    links = two.gateway.runtime.conversations._links
    [link] = links.values()
    link_time = datetime.now(UTC) - timedelta(hours=2)
    object.__setattr__(link, "used_at", link_time)
    await two.ask("Hello again", headers=headers)
    assert two.asked == (3, 1)


async def test_the_rule_goes_away_and_the_conversation_goes_back(two: Two) -> None:
    two.small.plan.logprob = UNSURE
    await two.say()
    two.gateway.document["policy"]["hard_cases"] = []
    two.gateway.apply()
    await two.say("And now?")
    [_, entry] = await two.gateway.entries(2)
    assert entry["target_id"] == SMALL
    assert entry["details"]["conversation"]["reason_code"] == "router.not_in_policy"


async def test_the_stronger_model_fails_later_in_the_conversation(two: Two) -> None:
    two.gateway.document["fallback"] = {"repeats": 0}
    two.gateway.apply()
    two.small.plan.logprob = UNSURE
    await two.say()
    two.strong.plan.status = 500
    answer = await two.say("And now?")
    assert said(answer) == WHOLE_ANSWER
    [_, entry] = await two.gateway.entries(2)
    assert entry["result"] == "answered_by_fallback"
    assert entry["details"]["hard_case"]["outcome"] == "failed"
    assert entry["details"]["conversation"]["reason_code"] == "router.model_failed"


# Money


async def test_both_answers_count_for_the_budget(two: Two) -> None:
    """12 tokens in and 5 out: 17 for the small model and 340 for the stronger one."""
    budget = {"id": "b", "name": "Sample", "agent_id": "agent-1", "currency": "USD"}
    two.gateway.change(budgets={"each": [budget | {"limit_picos": 20_000, "used_picos": 0}]})
    two.small.plan.logprob = UNSURE
    await two.ask(max_tokens=5)
    runtime = two.gateway.runtime
    assert runtime.tally.used(datetime.now(UTC)) == {"b": 17 + 340}
    # Also after a crash, from the entries that nobody has fetched yet.
    settings = Settings.model_validate(two.gateway.document)
    again = type(runtime.tally)(runtime.log.instance)
    again.apply(settings.budgets)
    again.recover(runtime.log.left_behind(), runtime.book.targets, settings.budgets)
    assert again.used(datetime.now(UTC)) == {"b": 17 + 340}


async def test_a_budget_that_is_too_small_for_the_stronger_model(two: Two) -> None:
    budget = {"id": "b", "name": "Sample", "agent_id": "agent-1", "currency": "USD"}
    two.gateway.change(budgets={"each": [budget | {"limit_picos": 300, "used_picos": 0}]})
    two.small.plan.logprob = UNSURE
    answer = await two.ask(max_tokens=5)
    assert said(answer) == WHOLE_ANSWER
    assert answer.headers["x-nx-not-passed-up"].endswith("reason=router.budget_reached")
    assert two.gateway.runtime.tally.used(datetime.now(UTC)) == {"b": 17}


async def test_no_text_in_the_log(two: Two) -> None:
    two.small.plan.logprob, two.small.plan.text = UNSURE, f"Answer {MARKER}"
    await two.ask(f"Question {MARKER}")
    two.small.plan.text = json.dumps({"wrong": MARKER})
    schema = {"type": "object", "required": ["right"]}
    wanted = {"type": "json_schema", "json_schema": {"name": "s", "schema": schema}}
    await two.ask(f"Question {MARKER}", response_format=wanted)
    log: EntryLog = two.gateway.runtime.log
    batch = await log.read(after=0, limit=10, wait_seconds=0)
    assert len(batch.entries) == 2 and MARKER.encode() not in batch.encode()
