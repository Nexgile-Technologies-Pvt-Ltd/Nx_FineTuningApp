"""The real `traces` and the real `datasets` together (TRC-3, TRC-6). A conversation that is for
testing never gets into the rows that a model learns from, and the rows of a deleted trace are
found again. The tests of each module use a stand-in of the other one. ALL DATA IS MADE UP."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from nx_engine.contracts.datasets import Datasets, Message, NewRow, RowKind, RowOrigin, Split
from nx_engine.contracts.traces import CaseSide, Traces
from nx_engine.core import db, registry
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.traces.tests.contract_checks import CAR, PROJECT, ROOF, START, request, take
from nx_engine.modules.traces.tests.standins import World as TracesWorld
from nx_engine.modules.traces.to_dataset import DatasetWish, NothingToAddError

BETTER = "SAMPLE: The claim form, photos and the bill of the roofer."
OTHER = "SAMPLE: Who pays for a rented car?"


class Both:
    def __init__(self, workspace: db.Database, folder: Path) -> None:
        self.rows = World(workspace)
        self.source = TracesWorld.with_agents(folder)
        self.traces = self.source.traces
        self.datasets = self.rows.service
        self.source.datasets = self.datasets  # type: ignore[assignment]
        registry.current().provide(Datasets, self.datasets)
        registry.current().provide(Traces, self.traces)

    def draft(self, *questions: str, split: Split = Split.TRAIN) -> str:
        version = self.datasets.create_draft(name="Sample", project_id=PROJECT).id
        self.datasets.add_rows(version, [typed(it, split) for it in questions])
        return version

    def asked(self, version_id: str) -> set[str | None]:
        return {it.messages[0].content for it in self.datasets.iter_rows(version_id)}


def typed(question: str, split: Split = Split.TRAIN) -> NewRow:
    return NewRow(
        kind=RowKind.CHAT,
        messages=(
            Message(role="user", content=question),
            Message(role="assistant", content="SAMPLE: An answer that somebody typed."),
        ),
        origin=RowOrigin.PERSON,
        split=split,
    )


@pytest.fixture
def both(workspace: db.Database, tmp_path: Path) -> Iterator[Both]:
    found = Both(workspace, tmp_path / "traces")
    yield found
    found.source.database.engine.dispose()


def store(both: Both) -> tuple[str, str]:
    """One conversation about a roof, and one about a car."""
    take(both.traces, request("r1", ROOF), request("r2", CAR, at=START + timedelta(minutes=1)))
    car, roof = both.traces.list_traces().items
    return roof.id, car.id


def test_a_case_for_testing_gets_into_no_training_data(both: Both) -> None:
    roof, _ = store(both)
    both.traces.use_for([roof], CaseSide.TESTING, used_by="Sample test set")

    # Its better answer does not go into a dataset.
    both.traces.better.write(roof, BETTER, accept=True)
    with pytest.raises(NothingToAddError, match="1 for testing"):
        both.traces.to_dataset.add(PROJECT, DatasetWish(kind=RowKind.CHAT, name="Sample"))

    # A copy that somebody types, imports or lets a model write leaves the version at the freeze.
    version = both.draft(f"  {ROOF.upper()}!! ", OTHER)
    assert both.datasets.freeze_or_find(version).for_testing == 1
    assert both.asked(version) == {OTHER}
    # Also when somebody takes it back.
    again = both.datasets.create_draft(project_id=PROJECT, parent_version_id=version).id
    both.datasets.add_rows(again, [typed(ROOF)])
    [out] = [it.row.row_id for it in both.datasets.list_rows(version) if it.left_out]
    both.datasets.put_back(again, [out])
    assert both.datasets.freeze_or_find(again).version.id == version
    assert both.asked(version) == {OTHER}
    # The other conversation is free, so it may be there.
    assert both.datasets.freeze_or_find(both.draft(CAR)).for_testing == 0


def test_the_rows_of_a_deleted_trace_are_found(both: Both) -> None:
    roof, car = store(both)
    for trace_id in (roof, car):
        both.traces.better.write(trace_id, BETTER, accept=True)
    wish = DatasetWish(kind=RowKind.CHAT, name="Sample")
    first = both.traces.to_dataset.add(PROJECT, wish).version_id
    assert both.asked(first) == {ROOF, CAR}
    both.traces.delete_trace(roof)
    [left] = both.traces.to_dataset.left_behind(PROJECT)
    assert (left.version.id, len(left.row_ids)) == (first, 1)

    clean = both.traces.to_dataset.without_deleted(PROJECT, first)
    assert (clean.number, both.asked(clean.id)) == (2, {CAR})
    assert both.asked(first) == {ROOF, CAR}, "only a person decides about the first one"
    both.datasets.delete_version(first)
    assert both.traces.to_dataset.left_behind(PROJECT) == []
    assert both.traces.to_dataset.ready(PROJECT) == 0, "version 2 has the other answer"
