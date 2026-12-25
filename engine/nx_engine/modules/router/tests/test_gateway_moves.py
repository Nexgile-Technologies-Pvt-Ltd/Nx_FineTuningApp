"""A task moves in steps, with a real gateway process and stand-in models."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor

import httpx
import psutil
import pytest

from nx_engine.contracts.evaluation import GateStatus
from nx_engine.contracts.registry import VersionStatus
from nx_engine.contracts.router import RolloutState, RolloutStep
from nx_engine.contracts.serving import ModelRef, Purpose
from nx_engine.fakes.registry import LIVE_VERSION_ID, PASSED_VERSION_ID
from nx_engine.modules.router.rollout_store import ERRORS_BEFORE_HOLD

from .support import World, free_port, until
from .test_gateway_process import ModelServer, name_of_answer, running
from .test_policy import CLAIMS, CLAIMS_LINE, activate, live_version, policy, rule

STEPS = (RolloutStep(percent=50, min_requests=10), RolloutStep(percent=100))


class Moving:
    """The live version answers as "old", and the next one as "new"."""

    def __init__(self, world: World) -> None:
        self.world, self.old, self.new = world, ModelServer("old"), ModelServer("new")
        live_version(world)
        for version_id, server in ((LIVE_VERSION_ID, self.old), (PASSED_VERSION_ID, self.new)):
            world.evaluation.set_gate(version_id, GateStatus.PASSED)
            self.point(version_id, server.base_url)
        usual = world.add_model(f"http://127.0.0.1:{free_port()}/v1")
        self.agent_id = world.add_agent(usual)
        _, self.key = world.router.add_key(self.agent_id)
        activate(world, policy(rule("Claims", CLAIMS_LINE, tasks=(CLAIMS,))))
        world.router.start()
        running(world)
        # The server was there before the move, so the test can give it an address.
        self.rollout_id = world.router.start_rollout(
            CLAIMS, PASSED_VERSION_ID, reason="The tests passed.", steps=STEPS
        ).id

    def point(self, version_id: str, address: str) -> None:
        """The stand-in for serving gives out addresses at which nothing answers."""
        serving, model = self.world.serving, ModelRef.version(version_id)
        serving.start(model, Purpose.PRODUCTION)
        # The line and the list of servers hold two objects for the same server.
        for endpoint in [*serving.servers.values(), *(r.endpoint for r in serving.routes())]:
            if endpoint.model == model:
                object.__setattr__(endpoint, "base_url", address)

    def ask(self, conversation: str) -> str:
        """Which model answered."""
        answer = httpx.post(
            f"{self.world.router.get_agent(self.agent_id).address}/chat/completions",
            json={"model": CLAIMS, "messages": [{"role": "user", "content": "Hello"}]},
            headers={
                "authorization": f"Bearer {self.key}",
                "x-nx-conversation": conversation,
            },
            trust_env=False,
            timeout=20,
        )
        assert answer.status_code == 200, answer.text
        return name_of_answer(answer)

    def close(self) -> None:
        for server in (self.old, self.new):
            server.shutdown()
            server.server_close()


@pytest.fixture
def moving(world: World, gateway_port: int) -> Iterator[Moving]:
    moving = Moving(world)
    yield moving
    moving.close()


NAMES = [f"conversation-{n}" for n in range(40)]


def test_a_task_moves_and_a_restart_changes_no_conversation(world: World, moving: Moving) -> None:
    def counted() -> int:
        step = world.router.rollout_store.get(moving.rollout_id).now
        return step.requests + step.old_requests

    first = {name: moving.ask(name) for name in NAMES}
    assert set(first.values()) == {"old", "new"}
    # A crash can cost the entries of the last moment, and that is not what this test is about.
    until(lambda: counted() == len(NAMES))

    # The gateway dies, and then the engine starts again, too.
    process = psutil.Process(running(world))
    process.kill()
    process.wait(timeout=10)
    world.router.stop()
    world.router = world.service()
    world.router.start()
    running(world)
    assert {name: moving.ask(name) for name in NAMES} == first

    until(lambda: counted() == 2 * len(NAMES))
    step = world.router.rollout_store.get(moving.rollout_id).now
    assert step.requests == len(moving.new.asked) == 2 * list(first.values()).count("new")
    assert (step.errors, step.without_conversation) == (0, 0)

    done = world.router.next_step(moving.rollout_id, percent=100, reason="All good.")
    assert done.state is RolloutState.FINISHED
    assert {moving.ask(name) for name in NAMES[:10]} == {"new"}


def test_when_the_new_version_fails_the_old_one_answers_and_the_step_holds(
    world: World, moving: Moving
) -> None:
    moving.point(PASSED_VERSION_ID, f"http://127.0.0.1:{free_port()}/v1")
    world.router.changed()
    assert {moving.ask(name) for name in NAMES} == {"old"}
    until(lambda: world.router.get_rollout(moving.rollout_id).state is RolloutState.HELD)
    held = world.router.get_rollout(moving.rollout_id)
    assert held.errors >= ERRORS_BEFORE_HOLD
    assert held.percent == 50
    # The other half of the conversations did not notice it, and nobody waits twice.
    pauses = world.router.status().paused_models
    assert [pause.target_id for pause in pauses] == [PASSED_VERSION_ID]


def test_an_answer_that_runs_while_the_move_is_taken_back_ends_where_it_began(
    world: World, moving: Moving
) -> None:
    on_new = next(name for name in NAMES if moving.ask(name) == "new")
    moving.new.may_answer = threading.Event()
    with ThreadPoolExecutor(1) as pool:
        asked = len(moving.new.asked)
        slow = pool.submit(moving.ask, on_new)
        until(lambda: len(moving.new.asked) > asked)
        world.router.take_back(moving.rollout_id, reason="The answers are wrong.")
        assert moving.ask(on_new) == "old"
        assert world.router.target_use(PASSED_VERSION_ID).in_flight == 1
        moving.new.may_answer.set()
        assert slow.result(timeout=20) == "new"
    assert {moving.ask(name) for name in NAMES[:10]} == {"old"}
    assert world.registry.get(PASSED_VERSION_ID).status is VersionStatus.CANDIDATE
