from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import pytest
from sqlalchemy import update

from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import DecisionEntry, Rollout, Router, Target, TargetInUseError
from nx_engine.contracts.serving import ModelRef, Purpose
from nx_engine.fakes import projects
from nx_engine.fakes import router as sample
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID
from nx_engine.fakes.registry import PASSED_VERSION_ID
from nx_engine.modules.router.decision_log import DecisionLog
from nx_engine.modules.router.models import AgentRow, TargetRow
from nx_engine.modules.router.policy import RoutingTask
from nx_engine.modules.router.targets import LINE

from .contract_suite import RouterContractSuite
from .support import World
from .test_log import item
from .test_policy import activate, policy, rule


class TestFakeRouter(RouterContractSuite):
    @pytest.fixture
    def router(self) -> Router:
        return sample.FakeRouter()


class TestRealRouter(RouterContractSuite):
    """The same data in the workspace, with stand-ins for the other modules. No gateway runs,
    because no request is sent here. ``test_gateway_process`` has the real one."""

    @pytest.fixture
    def router(self, world: World) -> Router:
        fill_with_the_sample(world)
        return world.router


def fill_with_the_sample(world: World) -> None:
    fake, router = sample.FakeRouter(), world.router
    router.change_listen(17860, network_access=False)
    for version_id in (sample.OLD_VERSION_ID, sample.NEW_VERSION_ID, sample.FAILED_VERSION_ID):
        candidate = world.registry.get(PASSED_VERSION_ID)
        world.registry.versions[version_id] = replace(candidate, id=version_id)
        world.registry.allow(version_id)
        world.serving.start(ModelRef.version(version_id), Purpose.PRODUCTION)
    world.registry.disallow(sample.FAILED_VERSION_ID, "Sample: a test failed.")
    for version_id in fake.passed:
        world.evaluation.set_gate(version_id, GateStatus.PASSED)
    world.serving.switch(sample.CLAIMS_LINE_ID, sample.OLD_VERSION_ID)
    for server_id, server in world.serving.servers.items():
        world.serving.servers[server_id] = replace(server, line_id=sample.CLAIMS_LINE_ID)

    for target_id in (sample.FRONTIER_TARGET_ID, sample.OPEN_TARGET_ID):
        target = fake.targets[target_id]
        with_id(world, TargetRow, world.add_model(**outside(target)), target_id)
    for agent in fake.agents.values():
        row_id = world.add_agent(sample.FRONTIER_TARGET_ID, agent.project_id)
        with_id(world, AgentRow, row_id, agent.id)
    task = RoutingTask(name=sample.CLAIMS_TASK, line_id=sample.CLAIMS_LINE_ID)
    claims = rule("Claims", LINE + sample.CLAIMS_LINE_ID, tasks=(sample.CLAIMS_TASK,))
    activate(world, policy(claims, tasks=(task,)))

    costs = {entry.id: entry.cost for entry in fake.entries}

    def cost_of(entry: Mapping[str, Any]) -> tuple[Money, str | None] | None:
        cost = costs[entry["id"]]
        return (cost, "sample-price") if cost is not None else None

    router.log = DecisionLog(router.log._parts, cost_of, router.rollout_store.count)
    router.store("start-1", [as_reported(n, e) for n, e in enumerate(fake.entries, 1)])


def outside(target: Target) -> dict[str, Any]:
    names = ("name", "kind", "region", "price_path")
    return {name: getattr(target, name) for name in names} | {"model_id": OPEN_STUDENT_ID}


def with_id(world: World, table: type[TargetRow | AgentRow], row_id: str, new_id: str) -> None:
    """The contract tests look things up by the IDs of the sample."""
    with world.database.session() as session:
        session.execute(update(table).where(table.id == row_id).values(id=new_id))


def as_reported(number: int, entry: DecisionEntry) -> dict[str, Any]:
    """The entry in the form in which the gateway sends it."""
    same = (
        *("id", "project_id", "line_id", "version_id", "kind", "error_code", "input_tokens"),
        *("cached_input_tokens", "output_tokens", "first_token_ms", "total_ms", "added_ms"),
        *("streamed", "is_test"),
    )
    decision = entry.decision
    return item(
        number,
        entry.at,
        **{name: getattr(entry, name) for name in same},
        result=entry.result,
        agent_id=decision.agent_id,
        task=decision.task,
        target_id=decision.target_id,
        policy_version_id=decision.policy_version_id,
        policy_number=decision.policy_number,
    )


def test_the_sample_data_is_labelled_as_made_up() -> None:
    fake = sample.FakeRouter()
    names = [a.name for a in fake.agents.values()]
    names += [t.name for t in fake.targets.values()]
    assert sample.FakeRouter.is_fake
    assert all(name.startswith("Sample: ") for name in names)


def test_the_sample_data_is_the_same_each_time() -> None:
    assert sample.FakeRouter().entries == sample.FakeRouter().entries


def test_the_sample_ids_match_the_other_fakes() -> None:
    assert sample.CLAIMS_PROJECT_ID == projects.CLAIMS_PROJECT_ID
    assert sample.SERVICE_PROJECT_ID == projects.SERVICE_PROJECT_ID
    assert sample.CLAIMS_LINE_ID == projects.CLAIMS_LINE_ID


def test_an_open_request_keeps_a_model_from_being_removed() -> None:
    fake = sample.FakeRouter()
    fake.open_requests[sample.OPEN_TARGET_ID] = 1
    assert fake.target_use(sample.OPEN_TARGET_ID).in_flight == 1
    with pytest.raises(TargetInUseError):
        fake.remove_target(sample.OPEN_TARGET_ID)


def test_a_rollout_is_plain_data() -> None:
    assert Rollout.__dataclass_params__.frozen  # type: ignore[attr-defined]
