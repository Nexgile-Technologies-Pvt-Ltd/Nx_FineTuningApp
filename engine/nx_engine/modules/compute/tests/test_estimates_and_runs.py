"""TRN-4: the block before a run, and the estimate beside the measurement after it. #136.

The whole module works here on an empty workspace, with a made-up GPU and the fake
training worker, whose memory and speed are made up too."""

from __future__ import annotations

import functools
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import (
    TOPIC_RUN_CHANGED,
    TOPIC_RUN_PROGRESS,
    Compute,
    ComputeRun,
    DoesNotFitError,
    InstalledPack,
    Override,
    PackKind,
    RunState,
    Workload,
)
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.security import AuditFilter, Security
from nx_engine.contracts.training import Method
from nx_engine.core import events, registry
from nx_engine.fakes.catalogue import FakeCatalogue
from nx_engine.fakes.datasets import CHAT_VERSION_ID, FakeDatasets
from nx_engine.modules.compute import service as module
from nx_engine.modules.compute.estimates.measured import read
from nx_engine.modules.compute.packs.manager import Packs
from nx_engine.modules.compute.probe import Probe
from nx_engine.modules.compute.runs.places import ThisComputer
from nx_engine.modules.compute.service import ComputeService
from nx_engine.modules.compute.tests import sample_systems as systems
from nx_engine.modules.compute.tests.test_estimates import MODEL, Desk
from nx_engine.modules.compute.tests.test_runs import fake_worker, wait_for

PACK = InstalledPack(
    kind=PackKind.TRAINER,
    version="1.0.0",
    root=Path(sys.prefix),
    programs={"python": Path(sys.executable)},
)


@pytest.fixture
def app(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[ComputeService]:
    """The real service. Only the GPU, the pack and the worker are stand-ins."""
    system = systems.linux_nvidia()
    monkeypatch.setattr(module, "Probe", functools.partial(Probe, system=lambda: system))
    monkeypatch.setattr(Packs, "require", lambda self, kind, version=None: PACK)
    place = functools.partial(ThisComputer, command=fake_worker())
    monkeypatch.setattr(module, "ThisComputer", place)
    found = module.create()
    registry.current().provide(Compute, cast(Compute, found))
    registry.current().provide(Catalogue, FakeCatalogue([Desk.model()]))
    registry.current().provide(Datasets, FakeDatasets())
    yield found
    found.stop()


Start = Callable[..., ComputeRun]


@pytest.fixture
def start(app: ComputeService, tmp_path: Path) -> Start:
    def submit(run_id: str = "run-1", override: Override | None = None, **settings: Any) -> Any:
        run_dir = tmp_path / run_id
        run_dir.mkdir(exist_ok=True)
        return app.submit(
            Desk().spec(CHAT_VERSION_ID, **settings),
            run_id=run_id,
            run_dir=run_dir,
            model_dir=tmp_path,
            override=override,
        )

    return submit


HUGE: dict[str, Any] = {"batch_size": 64, "gradient_checkpointing": False}


def test_a_run_over_the_limit_cannot_start_without_an_override(
    app: ComputeService, start: Start
) -> None:
    with pytest.raises(DoesNotFitError) as refused:
        start(**HUGE)
    assert refused.value.estimate is not None
    assert refused.value.estimate.is_blocked
    assert refused.value.estimate.suggestion is not None
    assert "does not fit" in refused.value.detail
    assert app._runs.all() == []

    reason = Override(reason="I closed the other programs.", actor="Sample Person")
    run = start(override=reason, **HUGE)
    assert app._runs.join(run.id).state is RunState.SUCCEEDED
    entries = registry.get(Security).audit.search(AuditFilter(), limit=200).entries
    entry = next(e for e in entries if e.action == "compute.run_submitted")
    assert entry.details["override_reason"] == reason.reason


def test_an_override_for_a_run_that_fits_is_not_written_down(
    app: ComputeService, start: Start
) -> None:
    start(override=Override(reason="Not needed", actor="Sample Person"))
    app._runs.join("run-1")
    entries = registry.get(Security).audit.search(AuditFilter(), limit=200).entries
    entry = next(e for e in entries if e.action == "compute.run_submitted")
    assert entry.details["over_the_limit"] is False


def test_others_hear_of_each_run(app: ComputeService, start: Start) -> None:
    """`training` waits for these two topics (#134)."""
    heard: list[events.Event] = []
    stop = events.subscribe([TOPIC_RUN_CHANGED, TOPIC_RUN_PROGRESS], heard.extend)
    start()
    app._runs.join("run-1")
    wait_for(lambda: any(e.data.get("state") == "succeeded" for e in heard))
    stop()
    states = [e.data["state"] for e in heard if e.topic == TOPIC_RUN_CHANGED]
    assert states == ["running", "succeeded"]
    numbers = [e.data["number"] for e in heard if e.topic == TOPIC_RUN_PROGRESS]
    assert numbers and numbers[-1] <= app.events("run-1")[-1].number


def test_the_report_has_each_estimate_beside_its_measurement(
    app: ComputeService, start: Start, client: TestClient
) -> None:
    for number in range(3):
        start(f"run-{number}")
        assert app._runs.join(f"run-{number}").state is RunState.SUCCEEDED
    items = client.get("/api/v1/compute/estimates").json()["items"]
    assert [item["run_id"] for item in items] == ["run-2", "run-1", "run-0"]
    for item in items:
        assert item["device"] == "NVIDIA GeForce RTX 4090"
        assert item["model_id"] == MODEL
        assert item["estimated_bytes"] == sum(p["estimated_bytes"] for p in item["parts"])
        assert item["measured_bytes"] == sum(p["measured_bytes"] for p in item["parts"])
        assert all(part["formula"] for part in item["parts"])
        error = item["estimated_bytes"] / item["measured_bytes"] - 1
        assert item["error"] == pytest.approx(error)
        assert item["tokens_per_second"] > 0


def test_after_the_first_run_the_time_is_a_range(app: ComputeService, start: Start) -> None:
    file = Desk().spec(CHAT_VERSION_ID)
    assert app.estimate(file).time.low_seconds is None
    start()
    app._runs.join("run-1")
    first = app.estimate(file).time
    assert first.low_seconds is not None and first.high_seconds is not None
    assert first.low_seconds < first.high_seconds
    assert "From 1 earlier run of this model" in first.basis
    # Another model on the same GPU gets a wider range.
    other = replace(Desk.model(), id="sample-other")
    registry.current().provide(Catalogue, FakeCatalogue([Desk.model(), other]))
    file["base_model"]["id"] = "sample-other"
    second = app.estimate(file).time
    assert second.low_seconds is not None and second.high_seconds is not None
    assert "other runs" in second.basis
    assert second.low_seconds < first.low_seconds
    assert second.high_seconds > first.high_seconds


def test_the_memory_of_a_run_at_work_is_free_for_the_next_one(
    app: ComputeService, start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = Workload(model=Desk().question(Desk().spec(CHAT_VERSION_ID)).shape)
    free = app.estimate(work).memory_limit_bytes
    assert free is not None
    start()
    app._runs.join("run-1")
    report = app._probe.report()
    gpu = report.machine.gpus[0]
    busy = replace(
        report, machine=replace(report.machine, gpus=(replace(gpu, memory_free_bytes=1),))
    )
    monkeypatch.setattr(app._probe, "recent", lambda: busy)
    assert app.estimate(work).is_blocked
    monkeypatch.setattr(app._runs, "at_work", lambda target_id: ("run-1", None))
    assert app.estimate(work).memory_limit_bytes == free


def test_a_model_that_nobody_knows_does_not_stop_a_run(
    app: ComputeService, start: Start, client: TestClient
) -> None:
    registry.current().provide(Catalogue, FakeCatalogue([]))
    estimate = app.estimate(Desk().spec(CHAT_VERSION_ID))
    assert not estimate.is_blocked
    assert "size of this model is not known" in estimate.headline
    start()
    assert app._runs.join("run-1").state is RunState.SUCCEEDED
    assert client.get("/api/v1/compute/estimates").json()["items"] == []


# --- reading the events of a run -------------------------------------------


def _step(tokens: int, at: float) -> dict[str, Any]:
    return {"type": "step", "tokens": tokens, "elapsed_s": at}


def _memory(total: int, other: int = 0) -> dict[str, Any]:
    names = ("weights", "adapter", "gradients", "optimizer", "activations", "cache")
    return {"type": "memory", "other_bytes": other} | {f"{n}_bytes": total // 6 for n in names}


def test_the_time_between_two_parts_of_a_run_does_not_count() -> None:
    events = [
        {"type": "start"},
        *[_step(100 * n, 10.0 * n) for n in range(1, 5)],
        {"type": "start"},
        *[_step(400 + 100 * n, 9000 + 10.0 * n) for n in range(1, 5)],
    ]
    found = read(events)
    assert (found.tokens, found.seconds) == (600, 60.0)
    assert found.tokens_per_second == 10


def test_runs_with_and_without_a_teacher_are_not_compared(
    app: ComputeService, start: Start
) -> None:
    """A model that writes its answers itself is far slower for each token."""
    start()
    app._runs.join("run-1")
    question = Desk().question(Desk().spec(CHAT_VERSION_ID))
    device = "NVIDIA GeForce RTX 4090"
    assert app._measurements.speed(question, device) is not None
    stage = replace(question.stages[0], learns=Method.DISTIL_ON_POLICY, longest_answer=512)
    assert app._measurements.speed(replace(question, stages=(stage,)), device) is None


def test_the_memory_of_a_teacher_is_a_part_of_its_own() -> None:
    found = read([_memory(600) | {"teacher_bytes": 300}])
    assert found.parts is not None
    assert (found.parts["teacher"], found.bytes) == (300, 900)
    assert "teacher" not in (read([_memory(600)]).parts or {})


def test_too_few_steps_say_nothing_about_the_speed() -> None:
    assert read([{"type": "start"}, _step(100, 1), _step(200, 2)]).tokens_per_second is None
    assert read([]).bytes is None


def test_the_highest_memory_counts_without_the_memory_of_other_programs() -> None:
    found = read([_memory(600), _memory(6000, other=900), _memory(60)], used_before=800)
    assert found.bytes == 6100
    assert found.parts is not None
    assert found.parts["overhead"] == 1100
    assert read([_memory(6000, other=900)], used_before=None).bytes == 6000
