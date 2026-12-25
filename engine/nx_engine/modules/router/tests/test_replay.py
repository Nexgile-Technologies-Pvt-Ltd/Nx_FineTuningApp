"""A draft policy on the requests of the past. Every request, price and result is made up."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from nx_engine.contracts.evaluation import Subject
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import ModelKind
from nx_engine.fakes.catalogue import make_model
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.pricing import (
    SAMPLE_DIRECT,
    SAMPLE_LARGE,
    SAMPLE_OPEN,
    SAMPLE_SMALL,
    SAMPLE_UNPRICED,
)
from nx_engine.modules.router import replay
from nx_engine.modules.router.policy import (
    RoutingHardCase,
    RoutingLimit,
    RoutingMatch,
    RoutingPolicy,
    RoutingTaskRule,
)
from nx_engine.modules.router.replay import Replay, ReplayedTask, ReplayPrices

from .support import World
from .test_hard_case_costs import raised
from .test_ledger import dollars
from .test_log import NOW, decision, item
from .test_policy import CLAIMS, FRAUD, activate, policy, rule

DAY, MINUTE = timedelta(days=1), timedelta(minutes=1)


class Past:
    """An agent whose requests all went to a frontier model, and a small model with tests."""

    def __init__(self, world: World) -> None:
        self.world = world
        world.now = NOW + timedelta(minutes=5)
        world.router.change_listen(17860, network_access=False)
        for name in (SAMPLE_LARGE, SAMPLE_OPEN, SAMPLE_SMALL, SAMPLE_UNPRICED):
            world.catalogue.models[name] = make_model(name, context_length=400_000)
        self.strong = world.add_model(
            name="Sample: Strong",
            kind=ModelKind.FRONTIER,
            model_id=SAMPLE_LARGE,
            price_path=SAMPLE_DIRECT,
        )
        self.small = self.add_small()
        self.agent = world.add_agent(self.strong)
        self.passes(SAMPLE_LARGE, 196)
        self.passes(SAMPLE_OPEN, 190)
        activate(world, policy())
        self._numbers = iter(range(1, 100_000))

    def add_small(self, **values: Any) -> str:
        fields = {"name": "Sample: Small", "model_id": SAMPLE_OPEN, "price_path": SAMPLE_DIRECT}
        return self.world.add_model(**(fields | values))

    def passes(self, model: str, passed: int) -> None:
        self.world.evaluation.set_result(model, passed=passed)
        self.world.evaluation.run(CLAIMS_TEST_SET_ID, Subject.stock_model(model))
        self.world.router.targets.forget_checks()

    def had(self, target_id: str, count: int = 1, **values: Any) -> None:
        self.keep(*(self.one(target_id, **values) for _ in range(count)))

    def one(self, target_id: str, **values: Any) -> dict[str, Any]:
        details = {"has_tools": False, "request_tokens": 1_000, "max_output_tokens": 100}
        fields = {
            "agent_id": self.agent,
            "target_id": target_id,
            "task": CLAIMS,
            "input_tokens": 1_000,
            "output_tokens": 100,
            "total_ms": 900.0 if target_id == self.strong else 200.0,
            "decision": values.pop("decision", None) or decision(target_id),
            "details": details | values.pop("details", {}),
        }
        return item(next(self._numbers), values.pop("at", NOW), **(fields | values))

    def keep(self, *items: dict[str, Any]) -> None:
        self.world.router.store("start-1", items)
        self.world.router.ledger.catch_up()

    def replay(self, draft: RoutingPolicy, prices: ReplayPrices = ReplayPrices.THEN) -> Replay:
        return self.world.router.replays.replay(draft, days=30, prices=prices)


@pytest.fixture
def past(world: World) -> Past:
    return Past(world)


def of_claims(found: Replay) -> ReplayedTask:
    (task,) = (t for t in found.tasks if t.task == CLAIMS)
    return task


def test_known_values_and_estimates_are_apart(past: Past) -> None:
    past.had(past.strong, 30)
    past.had(past.small, 20)
    task = of_claims(past.replay(policy(rule("Claims", past.small, tasks=(CLAIMS,)))))
    assert (task.requests, task.moved, task.refused) == (50, 30, 0)
    (way,) = task.ways
    assert (way.from_name, way.to_name, way.requests) == ("Sample: Strong", "Sample: Small", 30)

    # What happened is known. 1,000 × 4 + 100 × 20, and 1,000 × 0.15 + 100 × 0.60 dollars for 1M.
    then, draft = task.then, task.draft
    assert then.cost.known == (dollars("0.1842"),)
    assert (then.cost.estimated, then.cost.unknown_requests) == ((), 0)
    assert (then.time.p50_ms, then.time.p95_ms) == (900.0, 900.0)
    assert (then.time.estimated_requests, then.time.unknown_requests) == (0, 0)

    # 20 requests stay where they were. For the other 30, nobody knows what would have come.
    assert draft.cost.known == (dollars("0.0042"),)
    assert draft.cost.estimated == (dollars("0.0063"),)
    assert (draft.time.p50_ms, draft.time.estimated_requests) == (200.0, 30)

    # The quality comes from the tests of the models: 98% for 30, and 95% for 20.
    assert then.quality.rate == pytest.approx((30 * 0.98 + 20 * 0.95) / 50)
    assert draft.quality.rate == pytest.approx(0.95)


def test_without_texts_only_the_cost_comes_from_the_requests_and_it_says_so(past: Past) -> None:
    past.had(past.strong)
    found = past.replay(policy())
    assert not found.can_measure
    assert "were not stored" in found.why_not
    assert "Only the cost is worked out from these requests" in found.why_not


def test_the_active_policy_as_a_draft_changes_nothing(past: Past) -> None:
    past.had(past.strong, 3)
    found = past.replay(policy())
    task = of_claims(found)
    assert (task.moved, task.moved_anyway, task.ways) == (0, 0, ())
    assert task.draft == task.then
    assert found.total.then.cost == task.then.cost


def test_a_replay_sends_pays_and_writes_nothing(past: Past) -> None:
    past.had(past.strong, 3)
    before = (len(past.world.security.audit.entries), len(past.world.cost.entries().items))
    past.replay(policy(rule("Claims", past.small, tasks=(CLAIMS,))))
    assert before == (len(past.world.security.audit.entries), len(past.world.cost.entries().items))


# Corner cases


def test_prices_were_different_then_so_both_are_possible(past: Past) -> None:
    """The large model costs 5 and 25 dollars until 30 November, and 4 and 20 dollars since."""
    past.had(past.strong, at=datetime(2026, 11, 28, 12, tzinfo=UTC))
    past.had(past.strong, at=NOW)
    draft = policy(rule("Claims", past.small, tasks=(CLAIMS,)))
    then = past.replay(draft)
    assert then.prices_changed
    assert of_claims(then).then.cost.known == (dollars("0.0135"),)
    # The small model had no price in November.
    assert of_claims(then).draft.cost.unknown_requests == 1
    assert of_claims(then).draft.cost.estimated == (dollars("0.00021"),)

    today = of_claims(past.replay(draft, prices=ReplayPrices.TODAY))
    assert today.then.cost.known == (dollars("0.012"),)
    assert today.draft.cost.estimated == (dollars("0.00042"),)
    assert today.draft.cost.unknown_requests == 0


def test_a_missing_price_and_too_few_answers_are_not_known(past: Past) -> None:
    unpriced = past.add_small(name="Sample: Other", model_id=SAMPLE_UNPRICED)
    past.passes(SAMPLE_UNPRICED, 200)
    past.had(past.strong, 5)
    past.had(unpriced, replay.LEAST_ANSWERS - 1)
    task = of_claims(past.replay(policy(rule("Claims", unpriced, tasks=(CLAIMS,)))))
    assert task.draft.cost.unknown_requests == task.requests
    assert (task.draft.cost.known, task.draft.cost.estimated) == ((), ())
    assert (task.draft.time.estimated_requests, task.draft.time.unknown_requests) == (0, 5)


def test_a_draft_that_refuses_requests_says_how_many(past: Past) -> None:
    past.had(past.strong, 2, details={"data_class": "personal"})
    past.had(past.strong, 3, details={"data_class": "public"})
    # The word itself is not in the log, only that there was one that nobody knew.
    said = decision(past.strong, unknown_details=["data_class"])
    past.had(past.strong, 1, details={"data_class": None}, decision=said)
    only_open = RoutingLimit(
        id="personal",
        name="Personal data",
        when=RoutingMatch(data_classes=("personal",)),
        kinds=(ModelKind.OPEN,),
    )
    draft = policy(data_classes=("personal", "public"), limits=(only_open,))
    task = of_claims(past.replay(draft))
    assert (task.refused, task.moved) == (3, 0)
    assert [(way.to_name, way.requests) for way in task.ways] == [(None, 3)]
    assert task.draft.cost.known == (dollars("0.018"),)


def test_a_conversation_stays_with_its_model(past: Past) -> None:
    """The draft takes the cheapest model. For a short request that is another one than for a
    long one, and a conversation that began short stays where it is for an hour."""
    short = past.add_small(name="Sample: For short ones", model_id=SAMPLE_SMALL)
    past.passes(SAMPLE_SMALL, 200)
    long: dict[str, Any] = {"input_tokens": 150_000, "details": {"request_tokens": 150_000}}
    past.had(past.strong, conversation_digest="sample-talk")
    past.had(past.strong, conversation_digest="sample-talk", at=NOW + 10 * MINUTE, **long)
    past.had(past.strong, conversation_digest="sample-talk", at=NOW + 75 * MINUTE, **long)
    past.had(past.strong, conversation_digest="another-talk", at=NOW + 76 * MINUTE, **long)
    past.world.now = NOW + DAY
    task = of_claims(past.replay(policy(rule("Claims", short, past.small, tasks=(CLAIMS,)))))
    assert {way.to_name: way.requests for way in task.ways} == {
        "Sample: For short ones": 2,
        "Sample: Small": 2,
    }


def test_the_way_in_which_the_task_was_known_counts(past: Past) -> None:
    """The draft reads the signs in another way. A name that the agent gave stays."""
    past.had(past.strong, 2, details={"has_tools": True, "task_known_by": "signs"})
    past.had(past.strong, 3, details={"has_tools": True, "task_known_by": "name"})
    past.had(past.strong, 4, task=None, decision=decision(past.strong, unknown_task=True))
    rules = (RoutingTaskRule(id="tools", task=FRAUD, has_tools=True),)
    found = past.replay(policy(rule("Claims", past.small, tasks=(CLAIMS,)), task_rules=rules))
    assert of_claims(found).moved == 3
    assert found.unknown_names == 4


def test_hard_cases_of_the_past_count_for_the_draft(past: Past) -> None:
    def with_rule(confidence: float | None = 0.6, *, to: str = past.strong) -> RoutingPolicy:
        hard = RoutingHardCase(
            id="unsure", name="Unsure", model=to, least_confidence=confidence, unfamiliar=True
        )
        claims = rule("Claims", past.small, tasks=(CLAIMS,))
        return policy(claims, hard_cases=(hard,) if confidence is not None else ())

    activate(past.world, with_rule())
    entry = raised(next(past._numbers), past.small, past.strong)
    past.keep(entry | {"agent_id": past.agent, "task": CLAIMS})
    past.had(past.small)

    same = of_claims(past.replay(with_rule()))
    assert (same.moved, same.hard_cases_unknown) == (0, False)
    assert same.draft == same.then

    without = of_claims(past.replay(with_rule(None)))
    assert (without.moved, without.hard_cases_unknown) == (1, False)
    # The first answer is known: 1,000 × 0.15 + 50 × 0.60. The other one is not needed.
    assert without.draft.cost.known == (dollars("0.00018") + dollars("0.00021"),)
    assert without.draft.cost.estimated == ()

    stricter = of_claims(past.replay(with_rule(0.9)))
    assert stricter.hard_cases_unknown, "nobody knows how many more it would find"


def test_the_active_policy_may_have_changed_since_then(past: Past) -> None:
    """Otherwise the draft would seem to save what is saved already."""
    past.had(past.strong, 4)
    moved = policy(rule("Claims", past.small, tasks=(CLAIMS,)))
    activate(past.world, moved)
    task = of_claims(past.replay(moved))
    assert (task.moved, task.moved_anyway) == (4, 4)


def test_requests_without_an_answer_or_an_agent_are_left_out(past: Past) -> None:
    past.had(past.strong, 2)
    past.had(past.strong, result="failed", input_tokens=None, output_tokens=None)
    past.had(past.strong, agent_id="removed-agent")
    past.had(past.strong, is_test=True)
    past.had(past.strong, at=NOW - 40 * DAY)
    found = past.replay(policy())
    assert (found.requests, found.replayed) == (3, 2)
    assert (found.without_answer, found.without_agent) == (1, 1)


def test_of_very_many_requests_evenly_spread_ones_are_replayed(
    past: Past, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(replay, "MOST_REQUESTS", 10)
    past.had(past.strong, 25)
    past.had(past.strong, 12, task=None)
    found = past.replay(policy())
    assert (found.requests, found.every, found.replayed) == (37, 4, 9)
    assert {task.task: task.requests for task in found.tasks} == {CLAIMS: 6, None: 3}
    assert found.total.then.cost.known == (Money(9 * 6_000, "USD"),)
