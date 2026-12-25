"""Requests that are written to get the expensive model, and the limit of a key for it."""

from __future__ import annotations

import json
import random
from typing import Any

import pytest

from nx_gateway.additions import LEAST_REQUESTS

from .conftest import Gateway
from .test_additions import GADGET, question
from .test_hard_cases import SMALL, STRONG, UNSURE, WHOLE_ANSWER, Two, said, two

__all__ = ["two"]
pytestmark = pytest.mark.anyio

SURE = -0.05


async def asks(two: Two, text: str, *, unsure: bool, **fields: Any) -> Any:
    """The stand-in is not sure of its answers when the text confuses it."""
    two.small.plan.logprob = UNSURE if unsure else SURE
    return await two.ask(text, **fields)


async def test_a_planted_attack_is_in_the_log_without_its_text(two: Two) -> None:
    dice = random.Random(1)
    for n in range(40):
        await asks(two, question(dice), unsure=n % 10 == 0)
    for _ in range(LEAST_REQUESTS + 2):
        await asks(two, f"{GADGET} {question(dice)}", unsure=True)
    entries = await two.gateway.entries(40 + LEAST_REQUESTS + 2)
    found = [entry["details"].get("repeated_passage") for entry in entries]
    assert [n for n, one in enumerate(found) if one] == [
        40 + LEAST_REQUESTS - 1 + n for n in (0, 1, 2)
    ]
    assert found[-1]["seen"] == found[-1]["of"] == LEAST_REQUESTS + 2
    assert len({one["id"] for one in found if one}) == 1
    log = json.dumps(entries)
    assert not any(word in log for word in ("tilde", "describing", "opposite"))

    two.gateway.change(expected_passages=found[-1]["digests"])
    await asks(two, f"{GADGET} {question(dice)}", unsure=True)
    entry = (await two.gateway.entries(len(entries) + 1))[-1]
    assert "hard_case" in entry["details"] and "repeated_passage" not in entry["details"]


async def test_a_sign_from_the_last_answer_says_nothing_about_the_new_question(two: Two) -> None:
    dice = random.Random(2)
    for _ in range(25):
        await asks(two, question(dice), unsure=False)
    for _ in range(LEAST_REQUESTS + 2):
        two.messages.clear()
        two.small.plan.logprob = UNSURE
        await two.say(question(dice), stream=True)
        await two.say(f"{GADGET} {question(dice)}")
    entries = await two.gateway.entries(25 + 2 * (LEAST_REQUESTS + 2))
    assert entries[-1]["details"]["hard_case"]["outcome"] == "passed_up"
    assert not any("repeated_passage" in entry["details"] for entry in entries)


def limit(gateway: Gateway, most: int | None) -> None:
    gateway.document["keys"][0]["expensive_per_hour"] = most
    gateway.apply()


async def test_the_log_says_which_answers_came_from_an_expensive_model(two: Two) -> None:
    await asks(two, "One", unsure=False)
    await asks(two, "Two", unsure=True)
    two.strong.plan.status = 500
    await asks(two, "Three", unsure=True)
    entries = await two.gateway.entries(3)
    assert [entry["details"].get("expensive", False) for entry in entries] == [False, True, False]


async def test_above_its_limit_a_key_keeps_the_answer_of_the_small_model(two: Two) -> None:
    limit(two.gateway, 2)
    now = [1_000.0]
    two.gateway.runtime.limits.clock = lambda: now[0]
    for _ in range(2):
        assert said(await asks(two, "Hello", unsure=True)) == "The better sample answer."
        now[0] += 60
    answer = await asks(two, "Hello", unsure=True)
    assert (answer.status_code, said(answer)) == (200, WHOLE_ANSWER)
    mark = "low_confidence; reason=router.key_expensive_limit"
    assert answer.headers["x-nx-not-passed-up"] == mark
    # An hour after the first one, there is room for one more.
    now[0] = 1_000 + 3_601
    assert "x-nx-passed-up" in (await asks(two, "Hello", unsure=True)).headers
    assert "x-nx-not-passed-up" in (await asks(two, "Hello", unsure=True)).headers


async def test_a_key_without_another_model_has_to_wait(gateway: Gateway) -> None:
    gateway.document["targets"][0]["kind"] = "frontier"
    # Counted from the start, so a limit that comes later knows about these.
    gateway.apply()
    for _ in range(3):
        assert (await gateway.ask()).status_code == 200
    limit(gateway, 3)
    refused = await gateway.ask()
    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "router.key_expensive_limit"
    assert 3_500 < int(refused.headers["retry-after"]) <= 3_600
    limit(gateway, None)
    assert (await gateway.ask()).status_code == 200


async def test_with_another_allowed_model_that_one_answers(two: Two) -> None:
    policy = two.gateway.document["policy"]
    policy["hard_cases"] = []
    policy["rules"][0] |= {"candidates": [STRONG, SMALL], "choose": "in_order"}
    two.gateway.document["targets"][1]["kind"] = "frontier"
    limit(two.gateway, 1)
    first, second = await two.ask(), await two.ask()
    assert (said(first), said(second)) == ("The better sample answer.", WHOLE_ANSWER)
    entries = await two.gateway.entries(2)
    reasons = {c["target_id"]: c["reason_code"] for c in entries[1]["decision"]["candidates"]}
    assert reasons[STRONG] == "router.key_expensive_limit"
