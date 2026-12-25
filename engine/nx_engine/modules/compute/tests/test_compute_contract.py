"""The contract tests. They run against the fake, and against the real module
once it is there: add it to the `make` fixture."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Ability,
    Compute,
    ComputeError,
    ComputeRun,
    DoesNotFitError,
    FitResult,
    ModelShape,
    PackKind,
    PackMissingError,
    RunNotFoundError,
    RunSpecError,
    RunState,
    RunStateError,
    TargetNotFoundError,
    Workload,
)
from nx_engine.contracts.compute import Override as OverrideRequest
from nx_engine.fakes import compute as fake

RUN_SPEC = {"schema": "nx.run/v1", "sample": True}
HUGE = Workload(model=ModelShape(parameters=70_000_000_000), weight_bits=16)
SMALL = Workload(model=ModelShape(parameters=500_000_000), weight_bits=16)


@pytest.fixture(params=[fake.FakeCompute], ids=["fake"])
def make(request: pytest.FixtureRequest) -> Callable[[], Compute]:
    factory: Callable[[], Compute] = request.param
    return factory


def submit(compute: Compute, override: OverrideRequest | None = None) -> ComputeRun:
    return compute.submit(
        RUN_SPEC,
        run_id="one",
        run_dir=Path("/sample/run"),
        model_dir=Path("/sample/model"),
        override=override,
    )


def test_it_offers_every_call(make: Callable[[], Compute]) -> None:
    assert isinstance(make(), Compute)


def test_the_probe_gives_a_reason_and_a_way_out(make: Callable[[], Compute]) -> None:
    report = make().probe()
    assert report.verdicts
    for verdict in report.verdicts:
        assert verdict.reason
        if verdict.ability is Ability.DOES_NOT_RUN:
            assert verdict.missing
            assert verdict.alternatives


def test_the_parts_of_an_estimate_add_up(make: Callable[[], Compute]) -> None:
    estimate = make().estimate(SMALL)
    assert sum(p.bytes for p in estimate.memory) == estimate.memory_bytes
    assert sum(p.bytes for p in estimate.disk) == estimate.disk_bytes
    assert all(p.formula for p in [*estimate.memory, *estimate.disk])


def test_an_estimate_for_an_unknown_target_is_refused(make: Callable[[], Compute]) -> None:
    with pytest.raises(TargetNotFoundError):
        make().estimate(SMALL, "no such target")


def test_the_local_target_comes_first(make: Callable[[], Compute]) -> None:
    assert make().targets()[0].id == LOCAL_TARGET_ID


def test_an_unknown_run_is_an_error(make: Callable[[], Compute]) -> None:
    for call in (make().get_run, make().events, make().pause, make().resume, make().cancel):
        with pytest.raises(RunNotFoundError):
            call("no such run")


@pytest.mark.parametrize(
    "error", [DoesNotFitError, RunSpecError, PackMissingError, TargetNotFoundError]
)
def test_errors_have_a_code_a_sentence_and_a_next_step(error: type[ComputeError]) -> None:
    raised = error("Something is wrong.")
    assert raised.code.startswith("compute.")
    assert raised.detail
    assert raised.next_step


# The rest is about the fake only.


def test_a_run_that_does_not_fit_needs_an_override() -> None:
    compute = fake.FakeCompute(fit=FitResult.DOES_NOT_FIT)
    with pytest.raises(DoesNotFitError) as refused:
        submit(compute)
    assert refused.value.estimate is not None
    assert refused.value.estimate.suggestion is not None

    override = OverrideRequest(reason="A test", actor="Sample Owner")
    run = submit(compute, override)
    assert run.state is RunState.SUCCEEDED
    assert compute.overrides[run.id].reason == "A test"


def test_a_model_that_is_too_large_does_not_fit() -> None:
    assert fake.FakeCompute().estimate(HUGE).fit is FitResult.DOES_NOT_FIT
    assert fake.FakeCompute(machine=fake.laptop()).estimate(HUGE).fit is FitResult.UNKNOWN


def test_the_same_run_twice_is_one_run() -> None:
    compute = fake.FakeCompute()
    first = submit(compute)
    assert submit(compute) == first
    assert len(compute.runs) == 1


def test_a_run_can_be_followed_paused_and_ended() -> None:
    compute = fake.FakeCompute(finish_runs=False)
    run = submit(compute)
    compute.emit(run.id, {"type": "step", "step": 1}, {"type": "step", "step": 2})
    assert [e.number for e in compute.events(run.id)] == [1, 2]
    assert [e.number for e in compute.events(run.id, after=1)] == [2]

    assert compute.pause(run.id).state is RunState.PAUSED
    with pytest.raises(RunStateError):
        compute.pause(run.id)
    assert compute.resume(run.id).state is RunState.RUNNING
    assert compute.finish(run.id).state is RunState.SUCCEEDED
    assert compute.cancel(run.id).state is RunState.SUCCEEDED


def test_a_pack_has_to_be_installed_first() -> None:
    compute = fake.FakeCompute(packs={})
    with pytest.raises(PackMissingError):
        compute.require_pack(PackKind.DOCUMENTS)
    compute.install_pack(PackKind.DOCUMENTS)
    assert compute.require_pack(PackKind.DOCUMENTS).kind is PackKind.DOCUMENTS
    with pytest.raises(PackMissingError):
        compute.require_pack(PackKind.DOCUMENTS, "another version")
