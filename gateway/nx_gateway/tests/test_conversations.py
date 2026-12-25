"""A conversation stays with one model, and changes it only for a written reason."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nx_gateway import conversations
from nx_gateway.conversations import Conversations, ConversationsFile, Its, Link, Reading, Trail
from nx_gateway.ids import Digests

from .conftest import Gateway, Models, target, until
from .standin import ANSWER, StandIn

pytestmark = pytest.mark.anyio

TASK, OTHER_TASK = "triage", "summary"
MARKER = "MARKER7Q"
FIRST, SECOND = "target-1", "target-2"


def price(micros: int) -> list[dict[str, Any]]:
    rates = [{"input_micros": micros, "output_micros": micros}]
    return [{"id": "p", "currency": "USD", "starts_on": "2026-01-01", "rates": rates}]


class Talking:
    """An agent in one conversation. Two models passed the tests, and the first is cheaper."""

    def __init__(self, gateway: Gateway, first: StandIn, second: StandIn, url: str) -> None:
        self.gateway, self.first, self.second = gateway, first, second
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": f"Rules {MARKER}"}]
        self.headers = {"x-nx-task": TASK}
        document = gateway.document
        document["targets"].append(target(SECOND, url, version_id="version-2", prices=price(9)))
        document["targets"][0]["prices"] = price(1)
        for one in document["targets"]:
            one["proofs"] = [{"task": name, "evaluation_id": "run"} for name in (TASK, OTHER_TASK)]
            one["kind"] = "open"
        document["policy"] = {
            "version_id": "v",
            "number": 1,
            "tasks": [TASK, OTHER_TASK],
            "data_classes": ["personal"],
            "rules": [{"id": "r", "name": "Rule", "candidates": [FIRST, SECOND]}],
        }
        document["agents"][0]["target_id"] = None
        gateway.apply()

    def set_prices(self, first: int, second: int) -> None:
        self.gateway.document["targets"][0]["prices"] = price(first)
        self.gateway.document["targets"][1]["prices"] = price(second)
        self.gateway.apply()

    async def say(self, text: str = "Hello", *, stream: bool = False, **headers: str) -> None:
        self.messages.append({"role": "user", "content": f"{text} {MARKER}"})
        await self.go_on(stream=stream, **headers)

    async def go_on(self, *, stream: bool = False, **headers: str) -> None:
        client = self.gateway.openai
        fields: Any = {
            "model": "auto",
            "messages": self.messages,
            "tools": [{"type": "function", "function": {"name": "find_claim"}}],
            "extra_headers": self.headers | {k.replace("_", "-"): v for k, v in headers.items()},
        }
        if stream:
            async with client.chat.completions.stream(**fields) as events:
                message: Any = (await events.get_final_completion()).choices[0].message
        else:
            message = (await client.chat.completions.create(**fields)).choices[0].message
        self.messages.append(message.model_dump(exclude_none=True, exclude={"parsed"}))
        for call in message.tool_calls or ():
            result = {"role": "tool", "tool_call_id": call.id, "content": f"Result {MARKER}"}
            self.messages.append(result)

    def expire(self, **values: Any) -> None:
        """Changes each link, as if time had passed."""
        links = self.gateway.runtime.conversations._links
        for key, link in links.items():
            links[key] = Link(**{f: getattr(link, f) for f in Link.__slots__} | values)

    async def steps(self, count: int) -> list[dict[str, Any]]:
        return [entry["details"]["conversation"] for entry in await self.gateway.entries(count)]


@pytest.fixture
async def talking(gateway: Gateway, standin: StandIn, models: Models) -> Talking:
    second, url = await models.start("the-second-one")
    return Talking(gateway, standin, second, url)


@pytest.mark.parametrize("named", [False, True])
@pytest.mark.parametrize("stream", [False, True])
async def test_a_long_conversation_with_tools_stays_with_its_model(
    talking: Talking, named: bool, stream: bool
) -> None:
    if named:
        talking.headers["x-nx-conversation"] = "case 7"
    talking.first.plan.tool_call = True
    await talking.say(stream=stream)
    # From now on, the other model is cheaper. New conversations go there.
    talking.set_prices(9, 1)
    for turn in range(12):
        talking.first.plan.tool_call = turn % 3 != 2
        await (talking.go_on if turn % 3 else talking.say)(stream=stream)
    assert (len(talking.first.requests), len(talking.second.requests)) == (13, 0)
    entries = await talking.gateway.entries(13)
    by = "name" if named else "text"
    states = [entry["details"]["conversation"] for entry in entries]
    assert states == [{"by": by, "state": "new"}] + [{"by": by, "state": "kept"}] * 12
    # The log shows them as one conversation, although nobody had named it.
    assert len({entry["conversation_digest"] for entry in entries}) == 1
    stays = "This conversation is with “Sample: target-1” already, so it stays there."
    assert entries[-1]["decision"]["reason"].endswith(stays)

    talking.messages = []
    talking.headers.pop("x-nx-conversation", None)
    await talking.say("Something else")
    assert len(talking.second.requests) == 1


def change(code: str, by: str = "text") -> dict[str, Any]:
    return {"by": by, "state": "changed", "from_target_id": FIRST, "reason_code": code}


async def the_change(talking: Talking, count: int = 2) -> dict[str, Any]:
    """The last step, without the sentence, which must be there."""
    step = (await talking.steps(count))[-1]
    assert step.pop("reason")
    return step


async def test_the_link_ends_some_time_after_the_last_request(talking: Talking) -> None:
    await talking.say()
    talking.set_prices(9, 1)
    now = datetime.now(UTC)
    talking.expire(used_at=now - timedelta(minutes=59))
    await talking.say()
    assert len(talking.second.requests) == 0
    talking.expire(used_at=now - timedelta(minutes=61))
    await talking.say()
    assert len(talking.second.requests) == 1
    assert await the_change(talking, 3) == change("router.conversation_ended")


async def test_the_link_ends_a_day_after_its_start(talking: Talking) -> None:
    await talking.say()
    talking.set_prices(9, 1)
    talking.expire(started_at=datetime.now(UTC) - timedelta(hours=25))
    await talking.say()
    assert await the_change(talking) == change("router.conversation_ended")
    # The new link starts from here.
    talking.set_prices(1, 9)
    await talking.say()
    assert len(talking.second.requests) == 2


async def test_after_an_error_the_conversation_stays_with_the_model_that_answered(
    talking: Talking,
) -> None:
    await talking.say()
    talking.first.plan.status = 500
    await talking.say()
    talking.first.plan.status = 200
    await talking.say()
    assert (len(talking.second.requests), len(talking.first.requests)) == (2, 3)
    steps = await talking.steps(3)
    reason = steps[1].pop("reason")
    assert reason.startswith("The model “Sample: target-1” answered with the error 500.")
    assert steps[1] == change("router.model_failed")
    assert steps[2] == {"by": "text", "state": "kept"}


async def test_hard_limits_count_more_than_the_link(talking: Talking) -> None:
    limit = {
        "id": "l",
        "name": "In the EU",
        "when": {"data_classes": ["personal"]},
        "regions": ["eu"],
    }
    talking.gateway.document["targets"][1]["region"] = "eu"
    talking.gateway.document["policy"]["limits"] = [limit]
    talking.gateway.apply()
    talking.headers["x-nx-data-class"] = "public"
    await talking.say()
    talking.headers["x-nx-data-class"] = "personal"
    await talking.say()
    [_, entry] = await talking.gateway.entries(2)
    assert entry["target_id"] == SECOND


async def test_a_model_that_is_no_longer_allowed_loses_its_conversations(talking: Talking) -> None:
    await talking.say()
    talking.gateway.document["targets"][0]["proofs"] = []
    talking.gateway.apply()
    await talking.say()
    assert await the_change(talking) == change("router.not_passed")


async def test_a_model_that_the_policy_does_not_name_any_more(talking: Talking) -> None:
    await talking.say()
    talking.gateway.document["policy"]["rules"][0]["candidates"] = [SECOND]
    talking.gateway.apply()
    await talking.say()
    assert await the_change(talking) == change("router.not_in_policy")


async def test_a_model_that_is_gone(talking: Talking) -> None:
    await talking.say()
    talking.gateway.document["policy"]["rules"][0]["candidates"] = [SECOND]
    del talking.gateway.document["targets"][0]
    talking.gateway.document["agents"][1]["target_id"] = SECOND
    talking.gateway.apply()
    await talking.say()
    assert await the_change(talking) == change("router.model_gone")


async def test_another_version_goes_live_behind_the_same_name(talking: Talking) -> None:
    await talking.say()
    talking.gateway.document["targets"][0]["version_id"] = "version-9"
    talking.gateway.apply()
    await talking.say()
    await talking.say()
    steps = await talking.steps(3)
    assert steps[1]["reason_code"] == "router.version_switched"
    assert steps[2]["state"] == "kept"


async def test_another_task_can_have_another_model_and_each_task_keeps_its_own(
    talking: Talking,
) -> None:
    await talking.say()
    rule = {
        "id": "s",
        "name": "For summaries",
        "when": {"tasks": [OTHER_TASK]},
        "candidates": [SECOND],
    }
    talking.gateway.document["policy"]["rules"].insert(0, rule)
    talking.gateway.apply()
    await talking.say(x_nx_task=OTHER_TASK)
    talking.set_prices(9, 1)
    await talking.say()
    entries = await talking.gateway.entries(3)
    assert [entry["target_id"] for entry in entries] == [FIRST, SECOND, FIRST]
    assert [e["details"]["conversation"]["state"] for e in entries] == ["new", "changed", "kept"]
    code = entries[1]["details"]["conversation"]["reason_code"]
    assert code == "router.conversation_other_task"


async def test_a_conversation_that_is_too_long_for_the_other_model_does_not_go_there(
    talking: Talking,
) -> None:
    """The stand-in counts 17 tokens for each conversation."""
    await talking.say()
    talking.gateway.document["targets"][1]["context_tokens"] = 16
    talking.expire(used_at=datetime.now(UTC) - timedelta(hours=2))
    talking.set_prices(9, 1)
    await talking.say()
    [_, entry] = await talking.gateway.entries(2)
    assert entry["target_id"] == FIRST
    [refused] = [c for c in entry["decision"]["candidates"] if c["target_id"] == SECOND]
    assert (refused["verdict"], refused["reason_code"]) == (
        "refused",
        "router.conversation_too_long",
    )
    assert "(16 tokens)" in refused["reason"]
    assert len(talking.second.requests) == 0
    # With room for it, it goes.
    talking.gateway.document["targets"][1]["context_tokens"] = 17
    talking.expire(used_at=datetime.now(UTC) - timedelta(hours=2))
    talking.gateway.apply()
    await talking.say()
    assert len(talking.second.requests) == 1


async def test_a_conversation_under_way_does_not_move_with_a_larger_share(
    talking: Talking,
) -> None:
    def share(percent: int, **values: Any) -> None:
        move = {"id": "m", "step": 1, "task": TASK, "from_target_id": FIRST}
        move |= {"to_target_id": SECOND, "percent": percent}
        talking.gateway.change(moves=[move] if percent else [], **values)

    await talking.say()
    share(100)
    await talking.say()
    assert len(talking.second.requests) == 0
    other = [{"role": "user", "content": "New"}]
    talking.messages, before = other, talking.messages
    await talking.go_on()
    assert len(talking.second.requests) == 1
    # Taken back: this one goes back to the old model, and the log says why.
    share(0)
    talking.messages.append({"role": "user", "content": "And now?"})
    await talking.go_on()
    assert len(talking.second.requests) == 1
    talking.messages = before
    await talking.say()
    entries = await talking.gateway.entries(5)
    assert "so" not in entries[0]["decision"]["reason"]
    assert (
        "stays with “Sample: target-1”, because it is there already"
        in (entries[1]["decision"]["reason"])
    )
    assert entries[1]["rollout_new"] is False
    steps = [entry["details"]["conversation"] for entry in entries]
    assert steps[3]["reason_code"] == "router.move_ended"
    assert steps[4]["state"] == "kept"


async def test_examples_in_the_prompt_are_no_conversation(talking: Talking) -> None:
    """Some agents always begin with the same made-up questions and answers."""
    examples = [{"role": "user", "content": "1 + 1"}, {"role": "assistant", "content": "2"}]
    for number in range(3):
        talking.messages = [*examples]
        await talking.say(f"Question {number}")
    entries = await talking.gateway.entries(3)
    assert len({entry["conversation_digest"] for entry in entries}) == 3
    assert {entry["details"]["conversation"]["state"] for entry in entries} == {"new"}


async def test_links_can_be_turned_off(talking: Talking) -> None:
    talking.gateway.document["policy"]["conversation_minutes"] = 0
    talking.gateway.apply()
    await talking.say()
    talking.set_prices(9, 1)
    await talking.say()
    assert len(talking.second.requests) == 1
    assert len(talking.gateway.runtime.conversations) == 0


# The links


def test_a_trail_ignores_white_space_and_notices_everything_else() -> None:
    def trail(*messages: dict[str, Any], agent: str = "a") -> str:
        trail = Trail(agent)
        for message in messages:
            trail.message(message)
        return trail.end()

    user = {"role": "user", "content": "Hello there"}
    parts = {"role": "user", "content": [{"type": "text", "text": " Hello  there\n"}]}
    assert trail(user) == trail(parts)
    picture = {"type": "image_url", "image_url": {"url": "data:"}}
    others = [
        trail(user, agent="b"),
        trail({**user, "role": "system"}),
        trail({**user, "content": "Hello you"}),
        trail({**user, "content": [{"type": "text", "text": "Hello there"}, picture]}),
        trail(user, user),
        trail({"role": "assistant", "content": None, "tool_calls": [{"id": "1"}]}),
        trail({"role": "assistant", "content": None, "tool_calls": [{"id": "2"}]}),
        trail({"role": "tool", "content": "", "tool_call_id": "1"}),
        trail({"role": "assistant"}),
    ]
    assert len({trail(user), *others}) == len(others) + 1


def test_pieces_of_an_answer_leave_the_same_trail_as_the_whole_one() -> None:
    question = {"role": "user", "content": "Hi"}
    answer = {"role": "assistant", "content": "".join(ANSWER), "tool_calls": [{"id": "c-1"}]}
    reading = Reading("a", [question])
    reading.hear({"content": "from a model that broke off"})
    reading.again()
    for piece in ANSWER:
        reading.hear({"content": piece})
    reading.hear({"tool_calls": [{"index": 0, "id": "c-1"}]})
    reading.hear({"tool_calls": [{"index": 0, "function": {"arguments": "{"}}]})
    after = Reading("a", [question, answer, {"role": "user", "content": "And?"}])
    assert after.after_last_answer == reading.after_this_answer()
    # Whatever comes in, it must not break a request.
    strange: Any
    for strange in (None, "text", [None, 1, {}], [{"role": 7, "content": 8, "tool_calls": 9}]):
        Reading("a", strange).after_this_answer()


async def test_links_survive_a_restart_and_hold_no_text(
    talking: Talking, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    talking.headers["x-nx-conversation"] = f"of {MARKER}@example.com"
    await talking.say()
    del talking.headers["x-nx-conversation"]
    talking.messages = []
    await talking.say()
    all_of_them = talking.gateway.runtime.conversations
    file = ConversationsFile(tmp_path)
    assert file.load() == {}
    await file.save_changes(all_of_them)
    text = (tmp_path / "conversations.json").read_text(encoding="utf-8")
    assert MARKER not in text and ANSWER[-1] not in text
    assert len(file.load()) == 2 == len(json.loads(text)["links"])

    # Now and then the links are saved without a stop, so a crash loses little.
    (tmp_path / "conversations.json").unlink()
    monkeypatch.setattr(conversations, "SAVE_SECONDS", 0.01)
    all_of_them.keep("k", next(iter(all_of_them.snapshot().values())))
    saving = asyncio.create_task(file.keep_saving(all_of_them))
    await until(lambda: len(file.load()) == 3)
    saving.cancel()

    all_of_them._links.clear()
    all_of_them.restore(file.load())
    talking.set_prices(9, 1)
    await talking.say()
    assert len(talking.second.requests) == 0


@pytest.mark.parametrize("text", ["", "[]", '{"links": {"a": 1}}', '{"links": {"a": {}}}'])
def test_a_file_that_cannot_be_read_stops_nothing(tmp_path: Path, text: str) -> None:
    (tmp_path / "conversations.json").write_text(text, encoding="utf-8")
    assert ConversationsFile(tmp_path).load() == {}


def test_old_links_and_too_many_links_go(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime.now(UTC)
    kept = Conversations(Digests("sample"))

    def link(hours: int) -> Link:
        at = now - timedelta(hours=hours)
        return Link(
            conversation="d",
            seed=None,
            started_at=at,
            used_at=at,
            models={"": Its("t")},
            last_task="",
        )

    for hours in (30, 25, 23, 1):
        kept.keep(f"{hours}", link(hours))
    kept.forget_old(now)
    assert list(kept.snapshot()) == ["23", "1"]
    monkeypatch.setattr(conversations, "MOST_LINKS", 2)
    kept.keep("0", link(0))
    assert list(kept.snapshot()) == ["1", "0"]
