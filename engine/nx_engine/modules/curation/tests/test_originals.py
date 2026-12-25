"""Originals that the user deletes after redaction (CUR-5). All texts are made up."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.curation import Chunk, DatasetUse, StaleReason
from nx_engine.contracts.sources import (
    DocumentState,
    TextNotAvailableError,
)
from nx_engine.core import jobs
from nx_engine.core.errors import ConflictError
from nx_engine.fakes.sources import FakeSources
from nx_engine.modules.curation.chunks import Waiting
from nx_engine.modules.curation.privacy.rules import PrivacyAction, PrivacyRules
from nx_engine.modules.curation.runs import RunKind
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument, logged
from .test_chunks import chunks_of, cut_all, heading, sort_all, three
from .test_duplicates import words

__all__ = ["three"]
HERE = {"project_id": PROJECT}


def texts(chunks: list[Chunk]) -> list[str]:
    return [chunk.text for chunk in chunks]


@pytest.fixture
def deleted(service: CurationService, three: list[str]) -> list[str]:
    """The documents of `three`, all cut, and then without an original."""
    service.record_use(
        DatasetUse("version-1", "SAMPLE v1", tuple(c.id for c in chunks_of(service)))
    )
    assert service.runs.now(RunKind.ORIGINALS, PROJECT).counts == {"deleted": 3, "changed": 0}
    return three


def test_the_original_goes_and_the_redacted_chunks_stay(
    service: CurationService, sources: FakeSources, three: list[str]
) -> None:
    before = chunks_of(service)
    state = service.originals.state(PROJECT)
    assert (state.kept, state.finished, state.deleted) == (3, 3, 0)

    assert service.runs.now(RunKind.ORIGINALS, PROJECT).counts["deleted"] == 3
    for document_id in three:
        with pytest.raises(TextNotAvailableError):
            sources.get_text(document_id)
    assert chunks_of(service) == before
    assert service.get_stale_chunks([chunk.id for chunk in before]) == {}
    state = service.originals.state(PROJECT)
    assert (state.kept, state.finished, state.deleted) == (0, 0, 3)
    assert [entry.action for entry in logged()].count("curation.original_deleted") == 3


def test_every_other_step_can_run_again(service: CurationService, deleted: list[str]) -> None:
    before = chunks_of(service)
    for kind in (RunKind.PRIVACY, RunKind.CLASSIFY, RunKind.DUPLICATES):
        service.runs.now(kind, PROJECT)
    assert cut_all(service) == {"kept": 3, "chunks": len(before)}
    assert chunks_of(service) == before
    assert service.duplicates.lost(PROJECT) == []


def test_a_new_copy_of_a_deleted_original_is_still_found(
    service: CurationService, add: AddDocument, deleted: list[str]
) -> None:
    again = add("Trips again.pdf", heading("Trains"), "Second class only. " + words(3, 40))
    alike = add("Trips new.pdf", heading("Trains"), "First class too. " + words(3, 40))
    counts = service.runs.now(RunKind.DUPLICATES, PROJECT).counts
    assert (counts["same_text"], counts["near"]) == (2, 1)
    groups = service.get_duplicate_clusters([*deleted, again.id, alike.id])
    assert set(groups) == {deleted[1], deleted[2], again.id, alike.id}
    assert len(set(groups.values())) == 1


def test_only_documents_with_finished_chunks_lose_their_original(
    service: CurationService, add: AddDocument, sources: FakeSources, three: list[str]
) -> None:
    waits = add("New.pdf", words(9, 30))
    sort_all(service, [three[1]], "Travel")  # out of date until the next cut
    assert service.originals.state(PROJECT).finished == 2
    service.runs.now(RunKind.ORIGINALS, PROJECT)
    for document_id in (waits.id, three[1]):
        assert sources.get_document(document_id).state is DocumentState.READY
        assert sources.get_text(document_id).text


def test_a_new_category_goes_to_chunks_that_nobody_can_cut_again(
    service: CurationService, deleted: list[str]
) -> None:
    before = chunks_of(service)
    category = service.categories.active(PROJECT)[0]
    service.categories.change(category.id, "House rules", "")
    assert chunks_of(service) == []
    assert cut_all(service)["kept"] == 3
    after = chunks_of(service)
    assert texts(after) == texts(before)
    assert service.chunks.state(PROJECT).no_original == 3
    assert {chunk.category_name for chunk in after} == {"House rules"}
    assert not {chunk.id for chunk in after} & {chunk.id for chunk in before}
    service.categories.change(category.id, "Rules", "")
    cut_all(service)
    assert chunks_of(service) == before


def test_new_rules_or_sizes_leave_nothing_to_cut(
    service: CurationService, deleted: list[str]
) -> None:
    old = chunks_of(service)
    counts = cut_all(service, size=50, overlap=0)
    assert counts[Waiting.ORIGINAL_DELETED] == 3
    assert chunks_of(service) == []
    assert service.chunks.state(PROJECT).waiting == {Waiting.ORIGINAL_DELETED: 3}
    # With the sizes of before, the chunks of before are there again.
    cut_all(service, size=60, overlap=0)
    assert chunks_of(service) == old

    # Rules that may find more: chunks that were never checked with them are not used.
    rules = PrivacyRules(actions={"email": PrivacyAction.HOLD})
    service.screening.save_rules(PROJECT, rules, based_on=0)
    assert chunks_of(service) == []
    stale = service.get_stale_chunks([old[0].id])
    assert stale == {old[0].id: (StaleReason.REDACTION_RULES_CHANGED,)}
    service.runs.now(RunKind.PRIVACY, PROJECT)
    assert service.screening.totals(PROJECT).outdated == 0
    assert cut_all(service)[Waiting.ORIGINAL_DELETED] == 3


def test_a_document_that_is_kept_out_stays_out(
    service: CurationService, deleted: list[str]
) -> None:
    before = {chunk.document_id for chunk in chunks_of(service)}
    service.screening.decide(deleted[0], release=False, seen=[])
    assert {chunk.document_id for chunk in chunks_of(service)} == before - {deleted[0]}
    cut_all(service)
    service.screening.decide(deleted[0], release=True, seen=[])
    cut_all(service)
    assert {chunk.document_id for chunk in chunks_of(service)} == before


def test_the_kept_copy_without_an_original_is_not_lost(
    service: CurationService, three: list[str]
) -> None:
    service.duplicates.remove_suggested(PROJECT, service.duplicates.state(PROJECT))
    cut_all(service)
    # The removed copy keeps its original, so that the removal can be taken back.
    assert service.runs.now(RunKind.ORIGINALS, PROJECT).counts["deleted"] == 2
    assert service.originals.state(PROJECT).kept == 1
    assert service.duplicates.lost(PROJECT) == []


def test_a_file_that_is_gone_at_its_source_can_still_be_deleted(
    service: CurationService, sources: FakeSources, three: list[str]
) -> None:
    """The app keeps every version of such a document, so nobody may believe that nothing is left."""
    gone, other, _ = three
    chunks = [chunk.id for chunk in chunks_of(service, gone)]
    sources.set_state(gone, DocumentState.DELETED, "Gone at the source.")
    state = service.originals.state(PROJECT)
    assert (state.kept, state.finished, state.deleted) == (3, 3, 0)

    service.originals.delete(PROJECT, gone)
    document = sources.get_document(gone)
    with pytest.raises(TextNotAvailableError):
        sources.get_text(gone, version=document.version, allow_unchecked=True)
    state = service.originals.state(PROJECT)
    assert (state.kept, state.finished, state.deleted) == (2, 2, 1)
    stale = service.get_stale_chunks(chunks)
    assert set(stale) == set(chunks), "its chunks do not come back into use"
    with pytest.raises(ConflictError):
        service.originals.delete(PROJECT, gone)

    sources.set_state(other, DocumentState.EXCLUDED, "Somebody left it out.")
    service.originals.delete(PROJECT, other)
    assert service.originals.state(PROJECT).deleted == 2


def test_all_originals_of_files_that_are_gone_go_together(
    service: CurationService, sources: FakeSources, three: list[str]
) -> None:
    for document_id in three[:2]:
        sources.set_state(document_id, DocumentState.DELETED, "Gone at the source.")
    assert service.runs.now(RunKind.ORIGINALS, PROJECT).counts == {"deleted": 3, "changed": 0}
    state = service.originals.state(PROJECT)
    assert (state.kept, state.deleted) == (0, 3)


def test_routes(service: CurationService, client: TestClient, three: list[str]) -> None:
    place = "/api/v1/curation/privacy"
    state = client.get(f"{place}/originals", params=HERE).json()
    assert state == {"kept": 3, "finished": 3, "deleted": 0, "run": None}

    one = client.delete(f"{place}/documents/{three[0]}/original").json()
    assert one["original_deleted"] is True
    again = client.delete(f"{place}/documents/{three[0]}/original")
    assert (again.status_code, again.json()["code"]) == (409, "curation.no_original")
    seen = client.get(f"{place}/documents/{three[0]}").json()
    assert (seen["segments"], seen["document"]["original_deleted"]) == ([], True)
    chunk = chunks_of(service, three[0])[0]
    assert client.get(f"/api/v1/curation/chunks/items/{chunk.id}").status_code == 200

    run = client.post(f"{place}/originals/deletions", json=HERE).json()
    assert jobs.wait(run["id"]).result == {"deleted": 2, "changed": 0}
    assert client.get(f"{place}/originals", params=HERE).json()["deleted"] == 3
    listed = client.get(f"{place}/documents", params=HERE).json()["items"]
    assert [row["original_deleted"] for row in listed] == [True, True, True]
