"""A task that moves from one model to another in steps: the shares, and who gets what."""

from __future__ import annotations

import asyncio
import json
import random
from typing import Any

import pytest

from nx_gateway.decide import Book, Decision, Moving, Verdict
from nx_gateway.settings import LOCAL_REGION, Settings

from .conftest import Gateway, Models, target, until
from .standin import StandIn
from .test_decide import AGENT, NO_FRONTIER, NOW, ask, model, of, passed, price, rule

OLD, NEW = "tuned", "tuned-2"


def moving_book(percent: int = 10, *, new: dict[str, Any] | None = None, **values: Any) -> Book:
    """The task "triage" moves from one tuned version to the next. The other tasks stay."""
    local = {"kind": "tuned", "region": LOCAL_REGION, "is_free": True}
    document = {
        "schema": "nx.gateway/v1",
        "targets": [
            model("usual", kind="frontier", region="us", prices=[price(4_000_000)]),
            model(OLD, **local, proofs=passed("triage", "letters")),
            model(NEW, **local | {"proofs": passed("triage", "letters")} | (new or {})),
        ],
        "agents": [AGENT | {"target_id": "usual"}],
        "policy": {
            "version_id": "version",
            "number": 3,
            "tasks": ["triage", "letters"],
            "data_classes": ["public", "personal"],
            "regions": ["eu", "us"],
            "rules": [rule(OLD)],
        }
        | values,
        "moves": [
            {
                "id": "move",
                "step": 1,
                "task": "triage",
                "from_target_id": OLD,
                "to_target_id": NEW,
                "percent": percent,
            }
        ],
    }
    return Book(Settings.model_validate(document))


def side(book: Book, conversation: str) -> str:
    return ask(book, conversation=conversation).plan[0]


def on_the_new_side(book: Book, **values: Any) -> Decision:
    decisions = (ask(book, conversation=f"c-{n}", **values) for n in range(1_000))
    return next(d for d in decisions if d.moving is not None and d.moving.to_new)


# The share


@pytest.mark.parametrize("percent", [1, 10, 50, 90, 100])
@pytest.mark.parametrize("by", ["conversation", "id"])
def test_with_10_000_requests_the_share_fits_the_plan(percent: int, by: str) -> None:
    """The names come from a fixed seed, so the result is the same each time."""
    book, names = moving_book(percent), random.Random(174)
    who = ({by: f"{names.getrandbits(128):032x}"} for _ in range(10_000))
    found = [ask(book, tasks=None, at=NOW, **name).plan[0] for name in who]
    measured = 100 * found.count(NEW) / len(found)
    assert abs(measured - percent) < 2
    assert percent < 100 or measured == 100


def test_the_share_fits_with_conversations_of_very_different_lengths() -> None:
    """The plan is about conversations. A few long ones must not hide that."""
    book, chance = moving_book(50), random.Random(174)
    found: list[str] = []
    for number in range(5_000):
        found += [side(book, f"c-{number}")] * chance.choice([1, 1, 1, 2, 10])
    assert abs(100 * found.count(NEW) / len(found) - 50) < 2


def test_a_conversation_keeps_its_model_and_a_larger_share_only_adds_new_ones() -> None:
    names = [f"c-{n}" for n in range(2_000)]
    on_new: set[str] = set()
    for percent in (1, 10, 50, 100):
        book = moving_book(percent)
        now = {name for name in names if side(book, name) == NEW}
        # The same settings, read again after a restart.
        again = Book(Settings.model_validate_json(book.settings.model_dump_json(by_alias=True)))
        assert now == {name for name in names if side(again, name) == NEW}
        assert on_new < now
        on_new = now


def test_another_move_or_another_agent_draws_anew() -> None:
    """Otherwise the same people would try every new version first."""
    book = moving_book(50)
    names = [f"c-{n}" for n in range(1_000)]
    first = [side(book, name) for name in names]
    other = book.settings.moves[0].model_copy(update={"id": "another-move"})
    second = Book(book.settings.model_copy(update={"moves": (other,)}))
    same = sum(a == side(second, name) for a, name in zip(first, names, strict=True))
    assert 400 < same < 600


def test_a_request_without_a_conversation_and_without_an_id_stays() -> None:
    """The test field may ask without either."""
    decision = ask(moving_book(99))
    assert decision.plan[0] == OLD
    assert "This request stays with" in decision.reason


# What a move changes, and what it does not


def test_only_the_task_that_moves_changes() -> None:
    book = moving_book(100)
    still = Book(book.settings.model_copy(update={"moves": ()}))
    for task in ("letters", "unknown", None):
        now = ask(book, named_task=task, conversation="c-1")
        assert now == ask(still, named_task=task, conversation="c-1")
        assert now.moving is None
    assert ask(book, conversation="c-1").plan[0] == NEW


def test_the_decision_says_which_side_and_why() -> None:
    book = moving_book(10)
    new = on_the_new_side(book)
    assert new.plan == (NEW, OLD, "usual")
    assert new.moving == Moving("move", 1, to_new=True)
    assert of(new, NEW).verdict is Verdict.CHOSEN
    assert of(new, NEW).reason_code == "router.move_new"
    assert of(new, OLD).verdict is Verdict.NOT_NEEDED
    assert "gets 10% now. This conversation is part of that share." in new.reason

    decisions = (ask(book, conversation=f"c-{n}") for n in range(100))
    old = next(d for d in decisions if d.plan[0] == OLD)
    # The new version is no fallback for the others: only its share tries it.
    assert old.plan == (OLD, "usual")
    assert old.moving == Moving("move", 1, to_new=False)
    assert of(old, OLD).reason_code == "router.move_old"
    assert "This conversation stays with “Sample: tuned”." in old.reason
    # What the log keeps does not differ between two requests of one side.
    assert "moving" not in new.as_dict(book)
    assert json.dumps(new.as_dict(book)).count("c-") == 0


def test_the_share_holds_when_the_policy_already_names_the_new_model() -> None:
    """It could even be the cheaper one. Until the last step, the share counts."""
    book = moving_book(10, rules=[rule(NEW, OLD)])
    found = [side(book, f"c-{n}") for n in range(2_000)]
    assert abs(100 * found.count(NEW) / len(found) - 10) < 2
    stays = next(d for n in range(9) if (d := ask(book, conversation=f"c-{n}")).plan[0] == OLD)
    assert stays.plan == (OLD, NEW, "usual")


def test_the_usual_model_of_an_agent_can_move_too() -> None:
    book = moving_book(50, rules=[])
    move = book.settings.moves[0].model_copy(update={"from_target_id": "usual"})
    book = Book(book.settings.model_copy(update={"moves": (move,)}))
    assert on_the_new_side(book).plan == (NEW, "usual")


@pytest.mark.parametrize(
    ("policy", "request_values"),
    [
        ({"limits": [NO_FRONTIER | {"kinds": ["frontier"]}]}, {}),
        ({}, {"region": "eu"}),
        ({"rules": [rule("usual")]}, {}),
    ],
    ids=["the kind is not allowed", "the region is not allowed", "the rule sends it elsewhere"],
)
def test_a_move_never_reaches_a_request_that_is_not_for_it(
    policy: dict[str, Any], request_values: dict[str, Any]
) -> None:
    book = moving_book(100, new={"region": "us", "is_free": False}, **policy)
    without = Book(book.settings.model_copy(update={"moves": ()}))
    decision = ask(book, conversation="c-1", **request_values)
    assert decision == ask(without, conversation="c-1", **request_values)
    assert NEW not in decision.plan
    assert decision.moving is None


@pytest.mark.parametrize(
    ("new", "code"),
    [
        ({"proofs": passed("letters")}, "router.not_passed"),
        (
            {"refusal": {"code": "router.not_released", "reason": "The release has ended."}},
            "router.not_released",
        ),
    ],
)
def test_a_new_model_that_may_not_answer_gets_nothing(new: dict[str, Any], code: str) -> None:
    """The request still counts for its share, so the figures of the step show it."""
    decision = ask(moving_book(100, new=new), conversation="c-1")
    assert decision.plan == (OLD, "usual")
    assert of(decision, OLD).verdict is Verdict.CHOSEN
    assert (of(decision, NEW).verdict, of(decision, NEW).reason_code) == (Verdict.REFUSED, code)
    assert decision.moving == Moving("move", 1, to_new=True)
    assert "cannot answer now" in decision.reason


def test_two_moves_for_one_task_are_no_valid_settings() -> None:
    settings = moving_book().settings
    document = json.loads(settings.model_dump_json(by_alias=True))
    move = document["moves"][0]
    for moves, message in (
        ([move, move | {"id": "second"}], "the same moving task appears twice"),
        ([move | {"to_target_id": OLD}], "two different targets"),
        ([move | {"to_target_id": "nobody"}], "names unknown targets"),
    ):
        with pytest.raises(ValueError, match=message):
            Settings.model_validate(document | {"moves": moves})


# Through the gateway


class TwoVersions:
    """A gateway in front of an old and a new version, and a way to change the share."""

    def __init__(self, gateway: Gateway, old: StandIn, new: StandIn, new_url: str) -> None:
        self.gateway, self.old, self.new = gateway, old, new
        gateway.document["targets"].append(
            target("target-2", new_url, version_id="version-2", proofs=passed("triage"))
        )
        gateway.document["targets"][0]["proofs"] = passed("triage")
        gateway.document["policy"] = {"version_id": "v", "number": 1, "tasks": ["triage"]}

    def share(self, percent: int, step: int = 1, sample_percent: int = 0) -> None:
        move = {
            "id": "move",
            "step": step,
            "task": "triage",
            "from_target_id": "target-1",
            "to_target_id": "target-2",
            "percent": percent,
            "sample_percent": sample_percent,
        }
        self.gateway.change(moves=[move] if percent else [])

    async def ask(self, conversation: str, **fields: Any) -> int:
        headers = {"x-nx-conversation": conversation, "x-nx-task": "triage"}
        body = {"model": "auto", "messages": [{"role": "user", "content": "Hello"}]} | fields
        answer = await self.gateway.http.post(self.gateway.path, json=body, headers=headers)
        return answer.status_code


@pytest.fixture
async def moving(gateway: Gateway, standin: StandIn, models: Models) -> TwoVersions:
    new, url = await models.start("the-new-one")
    return TwoVersions(gateway, standin, new, url)


@pytest.mark.anyio
async def test_the_log_says_which_side_and_which_step(moving: TwoVersions) -> None:
    moving.share(50, step=2)
    for number in range(40):
        assert await moving.ask(f"c-{number % 20}") == 200
    assert len(moving.old.requests) + len(moving.new.requests) == 40
    entries = await moving.gateway.entries(40)
    by_conversation: dict[str, set[str]] = {}
    for entry in entries:
        assert (entry["rollout_id"], entry["rollout_step"]) == ("move", 2)
        assert entry["rollout_new"] is (entry["target_id"] == "target-2")
        by_conversation.setdefault(entry["conversation_digest"], set()).add(entry["target_id"])
    assert len(by_conversation) == 20
    assert all(len(models) == 1 for models in by_conversation.values())
    assert sum(entry["rollout_new"] for entry in entries) == len(moving.new.requests) > 0


@pytest.mark.anyio
async def test_a_new_version_that_fails_costs_the_caller_nothing(moving: TwoVersions) -> None:
    moving.new.plan.status = 500
    moving.share(100)
    assert [await moving.ask(f"c-{n}") for n in range(8)] == [200] * 8
    assert len(moving.old.requests) == 8
    for entry in await moving.gateway.entries(8):
        assert entry["rollout_new"] is True
        assert (entry["target_id"], entry["result"]) == ("target-1", "answered_by_fallback")
    # After five failures it is paused, so later callers do not wait for it.
    assert moving.gateway.runtime.breaker.is_paused("target-2")


@pytest.mark.anyio
async def test_a_stream_that_runs_while_the_move_is_taken_back_ends_where_it_began(
    moving: TwoVersions,
) -> None:
    moving.new.plan.piece_seconds = 0.1
    moving.share(100)
    long_one = asyncio.create_task(moving.ask("c-1", stream=True))
    await until(lambda: moving.new.open == 1)
    moving.share(0)
    assert await moving.ask("c-2") == 200
    assert len(moving.old.requests) == 1
    assert await long_one == 200
    assert moving.new.hung_up == 0
    entries = {e["target_id"]: e for e in await moving.gateway.entries(2)}
    assert entries["target-2"]["result"] == "answered"
    assert entries["target-1"]["rollout_id"] is None


# A sample of the answers, for the quality limit


@pytest.mark.anyio
@pytest.mark.parametrize("stream", [False, True])
async def test_the_engine_gets_a_sample_of_the_new_answers_once(
    moving: TwoVersions, stream: bool
) -> None:
    moving.new.plan.text = "MARKER7N"
    moving.share(100, sample_percent=100)
    question = [{"role": "user", "content": "MARKER7Q"}]
    assert await moving.ask("c-1", messages=question, stream=stream) == 200
    [entry] = await moving.gateway.entries(1)
    assert entry["details"]["sample"] == "kept"
    assert "MARKER7" not in json.dumps(entry)
    [texts] = moving.gateway.runtime.shadows.take_texts()
    assert (texts.id, texts.rollout_id, texts.shadow_id) == (entry["id"], "move", None)
    assert (texts.messages, texts.real, texts.shadow) == (question, "MARKER7N", None)
    assert moving.gateway.runtime.shadows.take_texts() == []


@pytest.mark.anyio
async def test_only_answers_of_the_new_model_are_in_the_sample(moving: TwoVersions) -> None:
    moving.share(50, sample_percent=100)
    for number in range(20):
        assert await moving.ask(f"c-{number}") == 200
    moving.new.plan.status = 500
    for number in range(20, 24):
        assert await moving.ask(f"c-{number}") == 200
    entries = await moving.gateway.entries(24)
    kept = {e["id"] for e in entries if e["details"].get("sample") == "kept"}
    assert kept == {e["id"] for e in entries if e["target_id"] == "target-2"}
    assert {t.id for t in moving.gateway.runtime.shadows.take_texts()} == kept
    assert 0 < len(kept) < 20


@pytest.mark.anyio
async def test_the_sample_has_the_chosen_size_and_can_be_off(moving: TwoVersions) -> None:
    moving.share(100, sample_percent=30)
    for number in range(100):
        assert await moving.ask(f"c-{number}") == 200
    assert 15 < len(moving.gateway.runtime.shadows.take_texts()) < 45
    moving.share(100)
    for number in range(20):
        assert await moving.ask(f"c-{number}") == 200
    assert moving.gateway.runtime.shadows.take_texts() == []


@pytest.mark.anyio
async def test_the_log_says_when_an_answer_cannot_be_scored(moving: TwoVersions) -> None:
    """Otherwise a task that only calls tools would look as if nobody had scored it yet."""
    moving.share(100, sample_percent=100)
    picture = [{"type": "image_url", "image_url": {"url": "https://sample.example/a.png"}}]
    assert await moving.ask("c-1", messages=[{"role": "user", "content": picture}]) == 200
    [entry] = await moving.gateway.entries(1)
    assert entry["details"]["sample"] == "no_text"
    assert moving.gateway.runtime.shadows.take_texts() == []
