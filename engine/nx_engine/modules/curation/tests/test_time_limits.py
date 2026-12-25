"""What is left of a document when its time is over: nothing (ADM-10). All texts are made up."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
import sqlalchemy as sa

from nx_engine.contracts.curation import DatasetUse
from nx_engine.contracts.security import DataKind, Security, StoredItem
from nx_engine.core import db, registry
from nx_engine.core.types import utc_now
from nx_engine.fakes.security import FakeRetention
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.curation.models import Base
from nx_engine.modules.curation.project import active_jobs
from nx_engine.modules.curation.runs import RunKind
from nx_engine.modules.curation.service import CurationService
from nx_engine.modules.curation.time_limits import DocumentKeeper, StillWorkingError

from .conftest import PROJECT, AddDocument, logged
from .test_chunks import chunks_of, heading, sort_all, three
from .test_duplicates import words

__all__ = ["three"]
TOMORROW = timedelta(days=1)
FOOTER = "SAMPLE Zeppelin Ltd, Sample Street 1, all rights reserved."


@pytest.fixture
def keeper(service: CurationService) -> DocumentKeeper:
    return DocumentKeeper(service.duplicates, service.map_look)


def due(keeper: DocumentKeeper) -> list[StoredItem]:
    moment = utc_now() + TOMORROW
    return list(keeper.older_than(DataKind.DOCUMENT, moment, project_id=PROJECT))


def tables_with(text: str) -> set[str]:
    with db.read_session() as session:
        return {
            table.name
            for table in Base.metadata.sorted_tables
            if any(text in str(tuple(row)) for row in session.execute(sa.select(table)))
        }


def drop(sources: FakeSources, *document_ids: str) -> None:
    for document_id in document_ids:
        sources.drop_original(document_id, reason="Its time was over.")


def let_go(keeper: DocumentKeeper, document_ids: list[str]) -> None:
    items = [item for item in due(keeper) if item.id in document_ids]
    assert len(items) == len(document_ids)
    for item in items:
        keeper.delete(item)


def test_the_module_registers_its_keeper(service: CurationService) -> None:
    retention = registry.get(Security).retention
    if isinstance(retention, FakeRetention):
        assert isinstance(retention.keepers["curation"], DocumentKeeper)


def test_nothing_of_the_document_is_left_and_the_others_stay(
    service: CurationService, keeper: DocumentKeeper, sources: FakeSources, three: list[str]
) -> None:
    guide, trip, copy = three
    service.runs.now(RunKind.VERSIONS, PROJECT)
    service.duplicates.remove_suggested(PROJECT, service.duplicates.state(PROJECT))
    service.samples.draw(PROJECT, 3)
    service.screening.decide(guide, release=False, seen=[])
    service.screening.decide(guide, release=True, seen=[])
    of_guide = [chunk for chunk in chunks_of(service) if chunk.document_id == guide]
    service.record_use(DatasetUse("version-1", "SAMPLE v1", tuple(it.id for it in of_guide)))
    assert {"curation_chunks", "curation_cuts"} <= tables_with("euros") | tables_with(guide)

    item = next(item for item in due(keeper) if item.id == guide)
    drop(sources, guide)
    assert (item.id, item.name, item.project_id) == (guide, "Guide.pdf", PROJECT)
    assert keeper.left_of(item)[0] == f"{len(of_guide)} passages in Curation."

    others = [chunk for chunk in chunks_of(service) if chunk.document_id != guide]
    keeper.delete(item)
    assert keeper.left_of(item) == []
    assert tables_with(guide) == tables_with("euros") == set()
    assert guide not in {it.id for it in due(keeper)}
    assert [it for it in chunks_of(service) if it.document_id != guide] == others
    assert set(service.duplicates.cluster_of([trip, copy])) == {trip, copy}
    entries = [it for it in logged() if it.action == "curation.document_data_deleted"]
    assert [(it.object_id, it.project_id) for it in entries] == [(guide, PROJECT)]

    keeper.delete(item)  # The app may have stopped in the middle.
    assert len([it for it in logged() if it.action == "curation.document_data_deleted"]) == 1


def test_a_passage_goes_also_when_the_user_had_deleted_the_original_before(
    service: CurationService, keeper: DocumentKeeper, three: list[str]
) -> None:
    service.runs.now(RunKind.ORIGINALS, PROJECT)
    assert len(chunks_of(service)) > 0
    for item in due(keeper):
        keeper.delete(item)
    assert chunks_of(service) == []
    assert service.originals.state(PROJECT).deleted == 0


def test_the_rest_of_a_group_is_grouped_again(
    service: CurationService, keeper: DocumentKeeper, sources: FakeSources, add: AddDocument
) -> None:
    same = [add(f"Trip {i}.pdf", "Second class only. " + words(3, 40)).id for i in range(3)]
    other = [add(f"Meal {i}.pdf", "Forty euros a day. " + words(8, 40)).id for i in range(2)]
    sort_all(service, [*same, *other])
    service.runs.now(RunKind.DUPLICATES, PROJECT)
    before = service.duplicates.cluster_of([*same, *other])
    assert len(set(before.values())) == 2

    drop(sources, same[0])
    let_go(keeper, same[:1])
    assert service.duplicates.cluster_of([*same, *other]) == {
        key: value for key, value in before.items() if key != same[0]
    }
    drop(sources, same[1])
    let_go(keeper, same[1:2])
    after = service.duplicates.cluster_of([*same, *other])
    assert set(after) == set(other), "one document is no group"
    assert service.duplicates.totals(PROJECT)["groups"] == 1


def test_a_repeated_paragraph_goes_with_the_last_document_that_has_it(
    service: CurationService, keeper: DocumentKeeper, sources: FakeSources, add: AddDocument
) -> None:
    ids = [add(f"{i}.pdf", words(i, 40), FOOTER).id for i in range(5)]
    service.runs.now(RunKind.DUPLICATES, PROJECT)
    (part,) = service.duplicates.templates(PROJECT)
    typed = "Words that nobody has in a document of this project"
    service.duplicates.ignore_templates(PROJECT, [part.id], [typed])
    service.runs.now(RunKind.DUPLICATES, PROJECT)
    drop(sources, *ids[:4])
    let_go(keeper, ids[:4])
    assert tables_with("Zeppelin") == {"curation_template_parts"}, "one document still has it"
    drop(sources, ids[4])
    let_go(keeper, ids[4:])
    assert tables_with("Zeppelin") == set()
    assert [row.text for row in service.duplicates.templates(PROJECT)] == [typed]


def test_a_decision_about_an_older_version_stays_without_the_words_of_the_new_one(
    service: CurationService, keeper: DocumentKeeper, sources: FakeSources, add: AddDocument
) -> None:
    old = add(
        "Travel 2023.pdf", heading("Travel"), "Effective from 1 January 2023. " + words(1, 40)
    )
    new = add("Travel 2024.pdf", heading("Travel"), "Effective from 1 March 2024. " + words(1, 40))
    service.runs.now(RunKind.VERSIONS, PROJECT)
    service.old_versions.retire(
        PROJECT,
        old.id,
        successor_id=new.id,
        retired_from=date(2024, 3, 1),
        owner_name="Sample Owner",
    )
    assert "curation_version_decisions" in tables_with("1 March 2024")
    drop(sources, new.id)
    let_go(keeper, [new.id])
    assert tables_with("1 March 2024") == set()
    assert old.id in service.old_versions.retired(PROJECT), "the older one does not come back"


def test_a_run_that_may_still_have_the_text_ends_first(
    keeper: DocumentKeeper, three: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = due(keeper)[0]
    with monkeypatch.context() as during:
        during.setattr("nx_engine.modules.curation.time_limits.active_jobs", lambda _: ["a job"])
        assert due(keeper) == []
        with pytest.raises(StillWorkingError):
            keeper.delete(item)
        assert keeper.left_of(item) != []
    assert active_jobs(PROJECT) == []
    assert len(due(keeper)) == len(three)


def test_a_document_that_is_not_old_enough_stays(
    keeper: DocumentKeeper, sources: FakeSources, three: list[str]
) -> None:
    drop(sources, *three)
    long_ago = utc_now() - timedelta(days=36500)
    assert list(keeper.older_than(DataKind.DOCUMENT, long_ago, project_id=PROJECT)) == []
    assert list(keeper.older_than(DataKind.DOCUMENT, utc_now(), project_id=None)) == []
