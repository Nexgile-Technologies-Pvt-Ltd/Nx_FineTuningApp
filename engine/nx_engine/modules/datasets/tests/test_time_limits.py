"""What is left of a version when its time is over (ADM-10). All texts are made up."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
import sqlalchemy as sa
from nx_engine.contracts.datasets import (
    ExportFormat,
    VersionInUseError,
    VersionNotFoundError,
)
from nx_engine.contracts.registry import NodeKind, TraceNode, VersionStatus
from nx_engine.contracts.security import DataKind, Security, StillInUseError, StoredItem
from nx_engine.core import artifacts, db, registry
from nx_engine.fakes.registry import FakeRegistry
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.datasets import service as service_module
from nx_engine.modules.datasets.models import Base, VersionRecord
from nx_engine.modules.datasets.review import NewDecision, ReviewDecision
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.test_versions import PROJECT, chat, draft, row_ids
from nx_engine.modules.datasets.time_limits import VersionKeeper

TOMORROW = timedelta(days=1)
SECRET = "SAMPLE zeppelin"
RUN = "Sample run"


@pytest.fixture
def models() -> FakeRegistry:
    return FakeRegistry()


@pytest.fixture
def keeper(world: World, models: FakeRegistry) -> VersionKeeper:
    return VersionKeeper(world.service, models=lambda: models)


def due(keeper: VersionKeeper, moment: datetime | None = None) -> Sequence[StoredItem]:
    moment = moment or datetime.now(UTC) + TOMORROW
    return list(keeper.older_than(DataKind.DATASET, moment, project_id=PROJECT))


def tables_with(text: str) -> set[str]:
    with db.read_session() as session:
        return {
            table.name
            for table in Base.metadata.sorted_tables
            if any(text in str(tuple(row)) for row in session.execute(sa.select(table)))
        }


def frozen(world: World, rows: int = 3) -> str:
    version = draft(world, *(chat(f"{SECRET} {i}?", f"{SECRET} answer {i}.") for i in range(rows)))
    world.freeze(version)
    return version


def in_use(world: World, version: str) -> None:
    world.service.record_use(version, user_kind="run", user_id="run-1", user_name=RUN)


def test_the_module_registers_its_keeper(world: World) -> None:
    security = FakeSecurity()
    registry.current().provide(Security, security)
    service_module.start()
    service_module.stop()
    assert isinstance(security.retention.keepers["datasets"], VersionKeeper)


def test_the_time_begins_with_the_freeze_and_a_draft_does_not_count(
    world: World, keeper: VersionKeeper
) -> None:
    version = frozen(world)
    draft(world, chat())
    (item,) = due(keeper)
    of_version = world.service.get_version(version)
    assert (item.id, item.since, item.digest) == (version, of_version.frozen_at, of_version.digest)
    assert item.name == "Sample, version 1"
    assert not due(keeper, item.since)
    assert not list(keeper.older_than(DataKind.DATASET, item.since + TOMORROW, project_id=None))


def test_nothing_of_a_version_is_left(world: World, keeper: VersionKeeper) -> None:
    version = frozen(world)
    (file,) = world.service.export(version, ExportFormat.CHAT).files
    assert tables_with(SECRET)
    (item,) = due(keeper)
    keeper.delete(item)

    assert not keeper.left_of(item)
    assert not tables_with(SECRET)
    # The store would keep an unused file for some days more.
    assert not artifacts.exists(file.digest)
    with pytest.raises(VersionNotFoundError):
        world.service.get_version(version)
    assert not due(keeper)
    keeper.delete(item)
    assert not keeper.left_of(item)


def test_what_uses_a_version_is_named_before_a_person_decides(
    world: World, keeper: VersionKeeper, models: FakeRegistry
) -> None:
    version = frozen(world)
    in_use(world, version)
    live = next(v for v in models.versions.values() if v.status is VersionStatus.LIVE)
    idle = next(v for v in models.versions.values() if v.status is not VersionStatus.LIVE)
    data = TraceNode(kind=NodeKind.DATASET_VERSION, id=version, label="Sample, version 1")
    for model in (live, idle):
        models.link(data, TraceNode(kind=NodeKind.VERSION, id=model.id, label=model.name))
    (item,) = due(keeper)
    with pytest.raises(StillInUseError) as refused:
        keeper.delete(item)
    assert RUN in refused.value.detail
    assert f"{live.name}” was trained on it and answers requests now." in refused.value.detail
    assert f"{idle.name}”" not in refused.value.detail
    assert world.service.get_version(version).row_count == 3
    assert keeper.left_of(item) == ["The version with its rows."]


def test_a_person_can_delete_a_version_that_is_in_use(world: World, keeper: VersionKeeper) -> None:
    version = frozen(world)
    in_use(world, version)
    digest = world.service.get_version(version).digest
    (item,) = due(keeper)
    keeper.delete(item, although_in_use=True)

    assert not keeper.left_of(item)
    assert not tables_with(SECRET)
    # A model can still say where it comes from.
    with world.session() as session:
        record = session.scalars(sa.select(VersionRecord)).one()
        assert (record.id, record.number, record.digest) == (version, 1, digest)
    assert tables_with(RUN) == {"datasets_use"}
    entry = world.audit.entries[-1]
    assert (entry.action, entry.details["used_by_count"]) == ("datasets.version_deleted", 1)
    assert entry.details["used_by"] == "run run-1"


def test_the_user_alone_can_still_not_delete_it(world: World) -> None:
    version = frozen(world)
    in_use(world, version)
    with pytest.raises(VersionInUseError, match=RUN):
        world.service.delete_version(version)


def test_a_clean_next_version_does_not_keep_what_was_taken_out(world: World) -> None:
    """How a document is withdrawn (MON-9): first a clean version, and then the old one goes."""
    first = draft(world, chat(f"{SECRET}?", "Sample."), chat("What stays?", "This one."))
    out, stays = row_ids(world, first)
    # An earlier wording and a decision hold the text, too.
    world.service.edit_row(first, out, category="Edited")
    world.service.reviews.decide(
        first, out, NewDecision(decision=ReviewDecision.REJECT, comment=SECRET, seconds=5)
    )
    world.service.put_back(first, [out])
    world.freeze(first)
    in_use(world, first)
    clean = world.service.create_draft(
        project_id=PROJECT, parent_version_id=first, without_rows=[out]
    ).id
    assert row_ids(world, clean) == [stays]
    assert tables_with(SECRET)

    world.service.delete_version(first, although_in_use=True)
    assert not tables_with(SECRET)
    assert row_ids(world, clean) == [stays]


def test_the_rows_of_other_versions_stay_and_the_certificate_says_so(
    world: World, keeper: VersionKeeper
) -> None:
    first = frozen(world)
    second = world.service.create_draft(project_id=PROJECT, parent_version_id=first).id
    ids = row_ids(world, second)
    # Its earlier wording stays as the history of the row.
    world.service.edit_row(second, ids[0], category="Edited")
    world.service.edit_row(second, ids[0], category="Edited again")
    third = world.service.create_draft(project_id=PROJECT, parent_version_id=first).id
    (item,) = due(keeper)
    keeper.delete(item)
    left = [
        "3 of its rows are also in “Sample”, version 2, and stay there.",
        "3 of its rows are also in “Sample”, version 3, and stay there.",
    ]
    assert keeper.left_of(item) == left
    assert row_ids(world, second) == ids

    world.service.delete_version(third)
    assert keeper.left_of(item) == left[:1]
    world.service.delete_version(second)
    assert not keeper.left_of(item)
    assert not tables_with(SECRET)


def test_it_goes_on_after_a_stop(world: World, keeper: VersionKeeper) -> None:
    version = frozen(world)
    (item,) = due(keeper)
    stopped = patch.object(world.service, "clean_up", side_effect=KeyboardInterrupt)
    with stopped, pytest.raises(KeyboardInterrupt):
        keeper.delete(item)
    assert keeper.left_of(item)[0] == "3 rows."
    keeper.delete(item)
    assert not keeper.left_of(item)
    assert not tables_with(version) - {"datasets_version", "datasets_use"}


def test_a_file_that_something_else_needs_stays_and_is_named(
    world: World, keeper: VersionKeeper
) -> None:
    version = frozen(world)
    (file,) = world.service.export(version, ExportFormat.CHAT).files
    artifacts.use(file.digest, "sample.object", "1", label="A made-up object")
    (item,) = due(keeper)
    keeper.delete(item)
    assert keeper.left_of(item) == [
        "The exported file “train.jsonl” is still there, because this needs it: A made-up object."
    ]


def test_a_comparison_with_a_deleted_version_goes_too(world: World, keeper: VersionKeeper) -> None:
    first = frozen(world)
    second = world.service.create_draft(project_id=PROJECT, parent_version_id=first).id
    world.service.edit_row(second, row_ids(world, second)[0], category="Edited")
    world.service.comparisons.compare(first, second)
    assert tables_with("changed") & {"datasets_comparison_item"}
    (item,) = due(keeper)
    keeper.delete(item)
    assert not tables_with("changed") & {"datasets_comparison_item"}
