"""A model in shadow, with a real gateway process and stand-in models."""

from __future__ import annotations

import time
from dataclasses import replace

import pytest

from nx_engine.contracts.cost import Activity, CostFilter, GroupBy
from nx_engine.contracts.evaluation import Subject
from nx_engine.contracts.pricing import Money
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.pricing import SAMPLE_DIRECT, SAMPLE_TOKEN_PRICES
from nx_engine.modules.router.shadow_store import Shadow, ShadowResults, job_of

from .support import World, until
from .test_gateway_process import ANSWERED, ASKED, ModelServer, ask, models, running
from .test_policy import CLAIMS, activate, policy

__all__ = ["models"]


class Pair:
    """All claims go to the first model. The second one can answer them in shadow."""

    def __init__(self, world: World, servers: tuple[ModelServer, ModelServer]) -> None:
        self.world, (self.real, self.second) = world, servers
        price = replace(SAMPLE_TOKEN_PRICES[0], model=OPEN_STUDENT_ID)
        world.pricing._token_prices = (price,)
        self.real_id, self.second_id = (
            world.add_model(
                server.base_url, name=f"Sample: {server.name}", price_path=SAMPLE_DIRECT
            )
            for server in servers
        )
        world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model(OPEN_STUDENT_ID))
        self.agent_id = world.add_agent(self.real_id)
        _, self.key = world.router.add_key(self.agent_id)
        activate(world, policy())
        world.router.start()
        running(world)

    def start(self, *, is_scored: bool = False) -> Shadow:
        return self.world.router.shadows.start(
            CLAIMS,
            self.second_id,
            percent=100,
            days=1,
            limit=Money(5_000_000, "USD"),
            is_scored=is_scored,
            reason="Sample",
        )

    def ask(self) -> str:
        answer = ask(self.world, self.agent_id, self.key, CLAIMS)
        assert answer.status_code == 200, answer.text
        return answer.text

    def results(self, shadow: Shadow) -> ShadowResults:
        return self.world.router.shadow_store.results(shadow.id)


@pytest.fixture
def pair(world: World, gateway_port: int, models: tuple[ModelServer, ModelServer]) -> Pair:
    return Pair(world, models)


def test_from_the_request_to_the_score(world: World, pair: Pair) -> None:
    shadow = pair.start(is_scored=True)
    answers = [pair.ask() for _ in range(3)]
    assert all(f"first {ANSWERED}" in text and "second" not in text for text in answers)

    until(lambda: pair.results(shadow).scores.pairs == 3)
    # More when one had to give way to the next real request and was asked again.
    assert len(pair.second.asked) >= 3
    until(lambda: pair.results(shadow).without_cost == 0)
    results = pair.results(shadow)
    (costs,) = results.costs
    assert (results.answers, costs.requests) == (3, 3) and costs.real == costs.shadow
    # Both answers were scored by the stand-in of the judge, and it knows only their text.
    both = world.evaluation.score_live_answers(
        "", [], (f"first {ANSWERED}", f"second {ANSWERED}"), job_id=""
    )
    good = tuple(score.is_good for score in both)
    assert results.scores.both == (3 if good == (True, True) else 0)
    (usage,) = world.router.usage()
    assert usage.requests == 3
    job = CostFilter(job_id=job_of(shadow.id))
    until(lambda: world.cost.totals(GroupBy.JOB, job).total.entries == 3)
    serving = CostFilter(activity=Activity.SERVING)
    assert world.cost.totals(GroupBy.AGENT, serving).total.entries == 3

    # The texts were in memory only, at the gateway and here.
    world.router.stop()
    world.database.close()
    for path in world.folder.rglob("*"):
        content = path.read_bytes() if path.is_file() else b""
        for marker in (ASKED, ANSWERED):
            assert marker.encode() not in content, path


def test_a_shadow_that_hangs_slows_nobody_down(world: World, pair: Pair) -> None:
    shadow = pair.start()
    pair.second.may_answer.clear()
    for _ in range(4):
        began = time.monotonic()
        assert "first" in pair.ask()
        assert time.monotonic() - began < 2
    assert until(lambda: len(pair.second.asked) >= 1)
    assert pair.results(shadow).answers == 0
    pair.second.may_answer.set()
    until(lambda: pair.results(shadow).answers >= 1)


def test_the_end_counts_at_once(world: World, pair: Pair) -> None:
    shadow = pair.start()
    pair.ask()
    until(lambda: pair.results(shadow).answers == 1)
    world.router.shadows.stop(shadow.id, reason="Enough.")
    pair.ask()
    until(lambda: world.router.usage()[0].requests == 2)
    assert len(pair.second.asked) == 1


def test_a_budget_that_is_used_up_ends_the_shadow_by_itself(world: World, pair: Pair) -> None:
    shadow = world.router.shadows.start(
        CLAIMS,
        pair.second_id,
        percent=100,
        days=1,
        limit=Money(1_000, "USD"),
        is_scored=False,
        reason="Sample",
    )
    pair.ask()
    until(lambda: not world.router.shadow_store.get(shadow.id).is_active)
    assert world.router.shadow_store.get(shadow.id).end_reason == (
        "A budget does not allow another answer."
    )
    assert not pair.second.asked
    assert "first" in pair.ask()
