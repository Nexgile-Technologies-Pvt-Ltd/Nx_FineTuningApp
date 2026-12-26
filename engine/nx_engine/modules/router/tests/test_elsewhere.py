"""Copies of released versions at other places, such as Amazon or a cluster of the customer."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import (
    LOCAL_REGION,
    ModelKind,
    RolloutState,
    RolloutStep,
    RouterNotFoundError,
    TargetInUseError,
    Verdict,
)
from nx_engine.contracts.serving import (
    Endpoint,
    EndpointState,
    Engine,
    ModelRef,
    OutsideCopy,
    PlaceKind,
    Purpose,
)
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID, SERVICE_PROJECT_ID
from nx_engine.fakes.registry import FAILED_GATE_VERSION_ID, LIVE_VERSION_ID, PASSED_VERSION_ID
from nx_engine.modules.router.agents import AgentValues
from nx_engine.modules.router.api import list_choices, list_targets
from nx_engine.modules.router.elsewhere import REMOVED_PATH
from nx_engine.modules.router.own_gpus import THIS_COMPUTERS_GPUS
from nx_engine.modules.router.policy import RoutingLimit, RoutingMatch
from nx_engine.modules.router.price_api import list_own_gpus
from nx_engine.modules.router.targets import NOT_RUNNING

from .support import World
from .test_ledger import used
from .test_log import NOW
from .test_policy import CLAIMS, CLAIMS_LINE, FRAUD, activate, ask, live_version, policy, rule
from .test_prices import PLAN, gpu_price

COPY = "copy:sample-copy"
REGION = "eu-central-1"
PATH = f"own_gpu:aws-sagemaker:{REGION}"


def send(world: World, version_id: str = LIVE_VERSION_ID, **values: Any) -> OutsideCopy:
    """A made-up copy, as `serving` lists it."""
    endpoint = Endpoint(
        id="sample-copy",
        model=ModelRef.version(version_id),
        purpose=Purpose.PRODUCTION,
        engine=Engine.VLLM,
        state=EndpointState.READY,
        base_url="http://127.0.0.1:8123/outside/sample-copy/v1",
        model_name="tuned",
        api_key="made-up-key",
        created_at=NOW,
        line_id=CLAIMS_LINE_ID,
    )
    fields: dict[str, Any] = {
        "id": "sample-copy",
        "endpoint": endpoint,
        "place": PlaceKind.SAGEMAKER,
        "place_name": "Sample: Frankfurt",
        "region": REGION,
        "gpu": "ml.g6.2xlarge",
        "price_path": PATH,
    }
    copy = OutsideCopy(**(fields | values))
    world.serving.outside[copy.id] = copy
    return copy


def test_it_is_not_on_this_computer_although_its_address_is(world: World) -> None:
    """The word of a person must not turn a cluster into this computer either."""
    copy = send(world)
    found = world.router.targets.resolve(COPY)
    target = found.target
    assert (target.id, target.region, str(target.kind)) == (COPY, REGION, ModelKind.TUNED)
    assert (target.version_id, target.line_id) == (LIVE_VERSION_ID, CLAIMS_LINE_ID)
    assert (target.base_url, target.upstream_model) == (copy.endpoint.base_url, "tuned")
    assert (target.endpoint_id, target.refusal) == ("sample-copy", None)
    assert found.secret is not None
    assert found.secret.get_secret_value() == "made-up-key"
    assert target.name.endswith(" at “Sample: Frankfurt”")
    for word in ("local", " LOCAL ", ""):
        send(world, region=word)
        assert world.router.targets.resolve(COPY).target.region is None


def test_a_limit_on_the_region_holds_for_it(world: World) -> None:
    send(world)
    live_version(world)
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    agent = world.add_agent(None)
    personal = RoutingMatch(data_classes=("personal",))
    limit = RoutingLimit(id="here", name="Stays here", when=personal, regions=(LOCAL_REGION,))
    activate(
        world,
        policy(
            rule("Claims", COPY, CLAIMS_LINE, choose="in_order", tasks=(CLAIMS,)),
            limits=(limit,),
            data_classes=("personal", "open"),
        ),
    )
    assert ask(world, agent, data_class="open").target_id == COPY
    strict = ask(world, agent, data_class="personal")
    assert strict.target_id == LIVE_VERSION_ID
    [refused] = [c for c in strict.candidates if c.target_id == COPY]
    assert (refused.verdict, refused.reason_code) == (
        Verdict.REFUSED,
        "router.region_not_allowed",
    )


def test_it_gets_only_the_tasks_that_its_version_passed(world: World) -> None:
    send(world)
    agent = world.add_agent(None)
    activate(world, policy(rule("All", COPY)))
    assert ask(world, agent).target_id is None
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    world.router.targets.forget_checks()
    assert ask(world, agent).target_id == COPY
    assert ask(world, agent, FRAUD).target_id is None


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("no release", "router.not_released"),
        ("stopped", NOT_RUNNING),
        ("removed", "router.model_removed"),
        ("unknown", NOT_RUNNING),
    ],
)
def test_it_answers_only_while_it_is_there_and_released(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str, code: str
) -> None:
    copy = send(world)
    agent = world.add_agent(COPY)
    assert ask(world, agent, None).target_id == COPY
    if change == "no release":
        send(world, FAILED_GATE_VERSION_ID)
    elif change == "stopped":
        words = "Its files there are not the ones that were released."
        stopped = replace(copy.endpoint, state=EndpointState.STOPPED, reason=words)
        send(world, endpoint=stopped)
    elif change == "removed":
        world.serving.outside.clear()
    else:

        def broken(**_: object) -> list[OutsideCopy]:
            raise OSError("made-up")

        monkeypatch.setattr(world.serving, "outside_copies", broken)
    refusal = world.router.targets.resolve(COPY).target.refusal
    assert refusal is not None
    assert refusal.code == code
    if change == "stopped":
        assert refusal.reason == words
    if change != "unknown":
        assert ask(world, agent, None).target_id is None


def test_agents_and_rules_can_name_it(world: World) -> None:
    with pytest.raises(RouterNotFoundError):
        world.router.add_agent(CLAIMS_PROJECT_ID, AgentValues(name="Sample", model=COPY))
    assert world.router.targets.display_name(COPY) == "A copy at another place"
    send(world)
    offered = {choice.model: choice for choice in list_choices(world.router, CLAIMS_PROJECT_ID)}
    assert offered[COPY].ready
    assert COPY not in {c.model for c in list_choices(world.router, SERVICE_PROJECT_ID)}
    [listed] = [m for m in list_targets(world.router) if m.target.id == COPY]
    assert (listed.target.region, listed.target.price_path) == (REGION, PATH)
    assert listed.base_url is None
    assert [t.id for t in world.router.list_targets(line_id=CLAIMS_LINE_ID)] == [COPY]
    world.evaluation.set_gate(LIVE_VERSION_ID, GateStatus.PASSED)
    world.router.targets.forget_checks()
    draft = policy(rule("Claims", COPY, tasks=(CLAIMS,)))
    assert world.router.routing.check(draft) == []
    activate(world, draft)
    assert not world.router.target_use(COPY).can_stop
    # Only `serving` removes it.
    with pytest.raises(TargetInUseError):
        world.router.remove_target(COPY)


def test_its_hours_cost_money_and_its_tokens_do_not_cost_it_again(world: World) -> None:
    send(world)
    live_version(world)
    targets, gpus = world.router.targets, world.router.targets.gpus
    first = targets.resolve(COPY).target
    assert (first.is_free, first.paid_by_the_hour, first.prices) == (False, True, ())
    # What somebody enters for this computer says nothing about the other place.
    gpu_price(world, PATH)
    gpu_price(world)
    world.router.set_own_gpus(COPY, PLAN)
    targets.forget_checks()
    assert targets.resolve(COPY).target.prices != ()
    assert targets.resolve(CLAIMS_LINE).target.is_free
    assert {its.id: its.path for its in list_own_gpus(world.router)} == {
        THIS_COMPUTERS_GPUS: THIS_COMPUTER,
        COPY: PATH,
    }
    values: dict[str, Any] = {
        "version_id": LIVE_VERSION_ID,
        "line_id": CLAIMS_LINE_ID,
        "kind": "tuned",
    }
    here, there = (
        [used(n + i, name, NOW - timedelta(days=4 - i), **values) for i in (0, 1)]
        for n, name in ((1, LIVE_VERSION_ID), (3, COPY))
    )
    world.router.change_listen(17860, network_access=False)
    world.router.store("start-1", [*here, *there])
    world.now = NOW
    for name, path in ((COPY, PATH), (THIS_COMPUTERS_GPUS, THIS_COMPUTER)):
        world.router.set_own_gpus(name, PLAN)
        # The first day is not a full one, so only the other request counts.
        price = gpus.price(name, path)
        assert price is not None
        assert price.measured is not None
        assert price.measured.requests == 1

    world.router.ledger.catch_up()
    entries = {e.entry.key: e for e in world.cost.entries().items}
    paths = [entries[e["id"]].entry.path for e in (here[0], there[0])]
    assert paths == [THIS_COMPUTER, PATH]
    assert [entries[e["id"]].amount for e in (here[0], there[0])] == [Money.zero("USD")] * 2
    world.serving.outside.clear()
    last = used(5, COPY, **values)
    world.router.store("start-1", [last])
    world.router.ledger.catch_up()
    [entry] = [e for e in world.cost.entries().items if e.entry.key == last["id"]]
    assert (entry.entry.path, entry.amount) == (REMOVED_PATH, Money.zero("USD"))


def test_the_price_comparison_shows_both_places(world: World) -> None:
    send(world)
    live_version(world)
    activate(world, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,))))
    found = {p.target_id: p.path for p in world.router.price_paths.compare(CLAIMS).paths}
    assert found[COPY] == PATH
    assert found[LIVE_VERSION_ID] == THIS_COMPUTER


def test_a_move_takes_a_task_away_from_it_but_never_to_it(world: World) -> None:
    send(world)
    live_version(world)
    for version_id in (LIVE_VERSION_ID, PASSED_VERSION_ID):
        world.evaluation.set_gate(version_id, GateStatus.PASSED)
    agent = world.add_agent(None)
    activate(world, policy(rule("Claims", COPY, tasks=(CLAIMS,))))
    [task] = [t for t in world.router.rollouts.choices() if t.task == CLAIMS]
    assert [m.target_id for m in task.now] == [COPY]
    assert COPY not in {m.target_id for m in task.models}
    steps = (RolloutStep(percent=10), RolloutStep(percent=100))
    with pytest.raises(RouterNotFoundError):
        world.router.start_rollout(CLAIMS, COPY, reason="Sample", steps=steps)

    move = world.router.start_rollout(CLAIMS, PASSED_VERSION_ID, reason="Sample", steps=steps)
    assert (move.from_target_id, move.to_target_id) == (COPY, PASSED_VERSION_ID)
    done = world.router.next_step(move.id, percent=100, reason="Sample: it is good.")
    assert done.state is RolloutState.FINISHED
    assert ask(world, agent).target_id == PASSED_VERSION_ID
    [moved] = world.router.routing.policies.active().intact().rules
    # As after each move, the one before is next in line when the new one fails.
    assert moved.models == (CLAIMS_LINE, COPY)
