"""What the app asks about training runs. The rest is in `apps/desktop/src/main/jobs/training.ts`."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.compute import LOCAL_TARGET_ID, Compute, ComputeRun, RunState
from nx_engine.contracts.training import StepEvent, Training
from nx_engine.core import registry
from nx_engine.core.registry import Registry
from nx_engine.fakes.compute import FakeCompute
from nx_engine.fakes.training import FakeTraining, sample_spec
from nx_engine.modules.desktop.service import DesktopService

AT_WORK = "/api/v1/desktop/training-at-work"
UNKNOWN = "00000000-0000-4000-8000-000000000001"


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def training(client: TestClient, clock: Clock) -> FakeTraining:
    fake = FakeTraining(clock=clock)
    registry.current().provide(Training, fake)
    return fake


@pytest.fixture
def compute(client: TestClient) -> FakeCompute:
    fake = FakeCompute()
    registry.current().provide(Compute, fake)
    return fake


def at_work(compute: FakeCompute, run_id: str) -> None:
    now = datetime.now(UTC)
    compute.runs[run_id] = ComputeRun(
        id=run_id, target_id=LOCAL_TARGET_ID, state=RunState.RUNNING, created_at=now
    )


def test_the_app_learns_which_run_has_a_worker_and_how_far_it_is(
    client: TestClient, compute: FakeCompute, training: FakeTraining, clock: Clock
) -> None:
    run = training.launch(sample_spec(), project_id="p", line_id="l")
    at_work(compute, run.id)
    [first] = client.get(AT_WORK).json()["runs"]
    assert (first["run_id"], first["step"], first["seconds_left"]) == (run.id, None, None)

    clock.now = 30.0
    [later] = client.get(AT_WORK).json()["runs"]
    events = training.events(run.id)
    step = [event for event in events if isinstance(event, StepEvent)][-1]
    assert (later["step"], later["total_steps"]) == (step.step, step.total_steps)
    assert (later["seconds"], later["seconds_left"]) == (events[-1].elapsed_s, step.time_left_s)

    compute.finish(run.id)
    assert client.get(AT_WORK).json() == {"runs": []}


def test_a_run_that_only_compute_knows(client: TestClient, compute: FakeCompute) -> None:
    at_work(compute, UNKNOWN)
    [found] = client.get(AT_WORK).json()["runs"]
    assert (found["run_id"], found["step"], found["seconds"]) == (UNKNOWN, None, None)


def test_a_waiting_run_can_pause(client: TestClient, compute: FakeCompute) -> None:
    at_work(compute, UNKNOWN)
    path = "/api/v1/desktop/training-waiting/{}/pause"
    assert client.post(path.format(UNKNOWN)).status_code == 204
    assert compute.get_run(UNKNOWN).state is RunState.PAUSED
    nobody = client.post(path.format(UNKNOWN.replace("1", "2")))
    assert (nobody.status_code, nobody.json()["code"]) == (404, "compute.run_not_found")


def test_an_app_without_training_has_no_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    alone = Registry({"desktop"}, allow_fakes=False)
    monkeypatch.setattr(registry, "get", alone.get)
    assert DesktopService().training_at_work() == ()
