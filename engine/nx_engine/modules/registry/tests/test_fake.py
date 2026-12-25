"""The fake passes the same checks as the module, and its data is labelled as made up."""

from __future__ import annotations

from pathlib import Path

import pytest

from nx_engine.contracts.registry import (
    Direction,
    GateOpenError,
    Health,
    NodeKind,
    NotReleasedError,
    TraceNode,
    VersionOrigin,
    VersionStatus,
    weights_digest,
)
from nx_engine.fakes import datasets, evaluation, projects
from nx_engine.fakes import registry as fake

from .contract_suite import DANA, Harness, RegistryContractSuite
from .exports_suite import ExportsContractSuite, Pair
from .gate_suite import Clock, GateContractSuite, GateHarness, request


class TestFakeRegistry(RegistryContractSuite):
    @pytest.fixture
    def harness(self) -> Harness:
        registry = fake.FakeRegistry(samples=False)
        return Harness(
            registry=registry,
            allow=registry.allow,
            disallow=registry.disallow,
            damage=lambda version_id: registry.damage(version_id, "A file is missing."),
            open_to=lambda version_id, everybody: registry.open_to_too_many(
                version_id, "Not all of them may see 1 document." if everybody else None
            ),
        )


class TestFakeGates(GateContractSuite):
    @pytest.fixture
    def harness(self) -> GateHarness:
        clock = Clock()
        gates = fake.FakeGates(on=True, clock=clock)
        return GateHarness(gates=gates, clock=clock, reopen=lambda: gates)

    @pytest.fixture
    def team(self, harness: GateHarness) -> GateHarness:
        return harness


class TestFakeExports(ExportsContractSuite):
    @pytest.fixture
    def pair(self, tmp_path: Path) -> Pair:
        registry = fake.FakeRegistry()
        return Pair(
            here=fake.FakeExports(registry),
            there=fake.FakeExports(fake.FakeRegistry(samples=False)),
            version_id=fake.LIVE_VERSION_ID,
            folder=tmp_path,
        )


def test_the_gates_of_the_stand_in_are_off_until_a_test_wants_them() -> None:
    assert fake.FakeGates().require(request()).is_automatic
    gates = fake.FakeGates(on=True)
    with pytest.raises(GateOpenError):
        gates.require(request())
    gates.approve_all()
    assert not gates.require(request()).is_automatic


def test_the_sample_data_is_labelled_as_made_up() -> None:
    registry = fake.FakeRegistry()
    assert registry.is_fake
    for version_id in registry.versions:
        trace = registry.trace(version_id, Direction.BACKWARD, limit=200)
        assert all(node.label.startswith("SAMPLE") for node in (trace.root, *trace.nodes))
        assert registry.get(version_id).base.name.startswith("SAMPLE")


def test_the_sample_has_every_state_that_r1_shows() -> None:
    registry = fake.FakeRegistry()
    states = {v.status for v in registry.versions.values()}
    assert states >= {
        VersionStatus.CANDIDATE,
        VersionStatus.LIVE,
        VersionStatus.ROLLBACK_TARGET,
        VersionStatus.RETIRED,
    }
    assert registry.get(fake.FAILED_RUN_VERSION_ID).origin is VersionOrigin.FAILED_RUN
    assert registry.get(fake.DAMAGED_VERSION_ID).health is Health.DAMAGED


def test_the_sample_versions_can_be_released_or_not() -> None:
    registry = fake.FakeRegistry()
    registry.set_status(
        fake.PASSED_VERSION_ID,
        VersionStatus.LIVE,
        actor=DANA,
        reason="A reason.",
        replaces=fake.LIVE_VERSION_ID,
    )
    with pytest.raises(NotReleasedError):
        registry.set_status(
            fake.FAILED_GATE_VERSION_ID, VersionStatus.LIVE, actor=DANA, reason="A reason."
        )


def test_the_sample_ids_are_the_same_in_the_other_fakes() -> None:
    assert fake.SAMPLE_LINE_ID == projects.CLAIMS_LINE_ID
    assert fake.SAMPLE_PROJECT_ID == projects.CLAIMS_PROJECT_ID
    assert fake.SAMPLE_DATASET_VERSION_ID == datasets.CHAT_VERSION_ID
    assert fake.PASSED_VERSION_ID == evaluation.PASSED_VERSION_ID
    gates = evaluation.FakeEvaluation()
    assert gates.gate(fake.PASSED_VERSION_ID).passed
    assert not gates.gate(fake.FAILED_GATE_VERSION_ID).passed
    rows = list(datasets.FakeDatasets().iter_rows(fake.SAMPLE_DATASET_VERSION_ID))
    cited = {(c.document_id, c.chunk_id) for row in rows for c in row.citations}
    trace = fake.FakeRegistry().trace(
        fake.SAMPLE_DOCUMENT_ID, Direction.FORWARD, only=(NodeKind.CHUNK,)
    )
    assert trace.nodes
    assert all((fake.SAMPLE_DOCUMENT_ID, node.id) in cited for node in trace.nodes)


def test_a_document_leads_forward_to_the_versions_it_touched() -> None:
    registry = fake.FakeRegistry()
    trace = registry.trace(
        fake.SAMPLE_DELETED_DOCUMENT_ID, Direction.FORWARD, only=(NodeKind.VERSION,), limit=200
    )
    assert trace.root.deleted
    touched = {node.id for node in trace.nodes}
    assert touched == set(registry.versions) - {fake.RETIRED_VERSION_ID}


def test_an_import_without_sources_ends_the_trace_and_says_so() -> None:
    trace = fake.FakeRegistry().trace(fake.RETIRED_VERSION_ID, Direction.BACKWARD)
    assert [gap.id for gap in trace.gaps] == [fake.SAMPLE_IMPORTED_DATASET_VERSION_ID]
    assert trace.is_complete


def test_the_pages_of_a_trace_add_up() -> None:
    registry = fake.FakeRegistry()
    whole = registry.trace(fake.LIVE_VERSION_ID, Direction.BACKWARD, limit=200)
    found: list[TraceNode] = []
    cursor = None
    while True:
        page = registry.trace(fake.LIVE_VERSION_ID, Direction.BACKWARD, limit=4, cursor=cursor)
        assert page.groups == whole.groups
        found += page.nodes
        cursor = page.next_cursor
        if cursor is None:
            break
    assert tuple(found) == whole.nodes


def test_one_digest_for_a_model_with_several_files() -> None:
    a, b = "a" * 64, "b" * 64
    assert weights_digest({"1.safetensors": a, "2.safetensors": b}) == weights_digest(
        {"2.safetensors": b, "1.safetensors": a.upper()}
    )
    assert weights_digest({"1.safetensors": a}) != weights_digest({"2.safetensors": a})
    with pytest.raises(ValueError, match="weight file"):
        weights_digest({})
