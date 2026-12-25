"""Chunks in the database: the right place, the same IDs, and what is out of date."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import cast

import pytest

from nx_engine.contracts.curation import (
    Chunk,
    ChunkFilter,
    ChunkFlag,
    ChunkKind,
    Curation,
    DatasetUse,
    StaleReason,
)
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.security import Security
from nx_engine.contracts.sources import DocumentState, PassageKind, Sources
from nx_engine.core import registry
from nx_engine.fakes.security import FakeSecurity
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.curation.categories import NewCategory
from nx_engine.modules.curation.chunking.cut import ChunkSettings, CutMethod
from nx_engine.modules.curation.chunks import ChunkSettingsNotValidError, Waiting, read_settings
from nx_engine.modules.curation.privacy.rules import PrivacyAction, PrivacyRules
from nx_engine.modules.curation.runs import RunState
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument
from .contract_suite import CurationContractSuite, read_all
from .test_duplicates import NoEmbeddings, words


def heading(text: str, level: int = 1, page: int = 1) -> Line:
    return Line(text, PassageKind.HEADING, level=level, page=page)


def sort_all(service: CurationService, document_ids: Iterable[str], name: str = "Rules") -> str:
    """Put documents into a category by hand."""
    known = {row.name: row.id for row in service.categories.active(PROJECT)}
    if name not in known:
        service.categories.add(PROJECT, [NewCategory(name)])
        known = {row.name: row.id for row in service.categories.active(PROJECT)}
    service.classification.assign(PROJECT, list(document_ids), known[name])
    return known[name]


def cut_all(service: CurationService, **changes: object) -> Mapping[str, int]:
    if changes:
        service.chunks.save_settings(PROJECT, ChunkSettings(**changes))  # type: ignore[arg-type]
    run = service.runs.wait(service.start_chunks(PROJECT).id, seconds=60)
    assert run.state == RunState.SUCCEEDED, run.error
    return run.result


def chunks_of(service: CurationService, document_id: str | None = None) -> list[Chunk]:
    ids = (document_id,) if document_id else ()
    return read_all(service, ChunkFilter(PROJECT, document_ids=ids))


@pytest.fixture
def three(service: CurationService, add: AddDocument) -> list[str]:
    """Three documents, two of them copies, all in one category and all cut."""
    registry.current().provide(Llm, NoEmbeddings())
    ids = [
        add(
            "Guide.pdf",
            heading("Limits"),
            "Claims up to 500 euros are paid at once. " + words(1, 40),
            heading("Contact", page=2),
            Line("Write to Ms Anna Beispiel at anna@example.com about " + words(2, 40), page=2),
        ).id,
        add("Trips.pdf", heading("Trains"), "Second class only. " + words(3, 40)).id,
        add("Trips (copy).pdf", heading("Trains"), "Second class only. " + words(3, 40)).id,
    ]
    sort_all(service, ids)
    service.runs.wait(service.start_duplicates(PROJECT).id)
    cut_all(service, size=60, overlap=0)
    return ids


class TestTheRealModule(CurationContractSuite):
    """The module keeps the same promises as its fake."""

    @pytest.fixture
    def curation(self, service: CurationService, three: list[str]) -> Curation:
        return cast(Curation, service)

    @pytest.fixture
    def project_id(self) -> str:
        return PROJECT


def test_every_chunk_opens_the_right_place(
    service: CurationService, sources: FakeSources, three: list[str]
) -> None:
    for document_id in three:
        source = sources.get_text(document_id).text
        found = chunks_of(service, document_id)
        assert found
        covered = "".join(source[c.position.start : c.position.end] for c in found)
        assert "".join(covered.split()) == "".join(source.split())
        for chunk in found:
            place = source[chunk.position.start : chunk.position.end]
            if not chunk.redactions:
                assert " ".join(chunk.text[chunk.repeated_chars :].split()) == " ".join(
                    place.split()
                )
    contact = next(c for c in chunks_of(service, three[0]) if c.heading_path == ("Contact",))
    assert (contact.position.first_page, contact.position.last_page) == (2, 2)
    assert contact.redactions == {"email": 1, "person": 1}
    place = sources.get_text(three[0]).text[contact.position.start : contact.position.end]
    assert "anna@example.com" in place
    assert "anna@example.com" not in contact.text and "[EMAIL]" in contact.text


def test_the_same_text_and_settings_give_the_same_ids(
    service: CurationService, three: list[str]
) -> None:
    before = chunks_of(service)
    counts = cut_all(service)
    assert (counts["kept"], counts.get("cut", 0)) == (3, 0)
    assert chunks_of(service) == before

    # Other settings and back again: the first set is used again, with the same chunks.
    cut_all(service, size=50, overlap=0, method=CutMethod.WINDOW)
    others = chunks_of(service)
    assert not {chunk.id for chunk in others} & {chunk.id for chunk in before}
    cut_all(service, size=60, overlap=0)
    assert chunks_of(service) == before


def test_other_settings_make_a_new_set_and_the_old_one_stays(
    service: CurationService, three: list[str]
) -> None:
    old = chunks_of(service)
    service.record_use(DatasetUse("version-1", "SAMPLE v1", tuple(c.id for c in old)))
    cut_all(service, size=50, overlap=10, method=CutMethod.WINDOW)
    sets = service.chunks.sets(PROJECT)
    assert [row.number for row in sets] == [2, 1]
    assert {chunk.chunk_set_id for chunk in chunks_of(service)} == {sets[0].id}
    assert read_all(service, ChunkFilter(PROJECT, chunk_set_id=sets[1].id)) == old
    assert [service.get_chunk(chunk.id) for chunk in old] == old
    # Another way to cut does not make a dataset wrong.
    assert service.get_stale_chunks([chunk.id for chunk in old]) == {}
    assert sum(count for _, count in sets[0].sizes) == len(chunks_of(service))


def test_only_documents_that_may_be_used_give_chunks(
    service: CurationService, add: AddDocument, sources: FakeSources
) -> None:
    registry.current().provide(Llm, NoEmbeddings())
    held = add("Held.pdf", "The card is 4111 1111 1111 1111. " + words(4, 30))
    waits = add("Waits.pdf", words(5, 30))
    empty = add("Empty.pdf", " ")
    copy, kept = add("Plan (copy).pdf", words(6, 40)), add("Plan.pdf", words(6, 40))
    good = add("Good.pdf", words(7, 40))
    sort_all(service, [held.id, empty.id, copy.id, kept.id, good.id])
    rules = PrivacyRules(actions={"payment_card": PrivacyAction.HOLD})
    service.screening.save_rules(PROJECT, rules, based_on=0)
    service.runs.wait(service.start_duplicates(PROJECT).id)
    service.duplicates.remove_suggested(PROJECT, service.duplicates.state(PROJECT))

    counts = cut_all(service)
    assert {str(reason): counts.get(reason, 0) for reason in Waiting} == {
        "held": 1,
        "not_sorted": 1,
        "copy": 1,
        "not_readable": 0,
        "no_text": 1,
    }
    assert {chunk.document_id for chunk in chunks_of(service)} == {kept.id, good.id}
    assert waits.id not in {chunk.document_id for chunk in chunks_of(service)}

    # What a person takes back leaves the list at once, without another run.
    service.screening.decide(good.id, release=False, seen=[])
    assert {chunk.document_id for chunk in chunks_of(service)} == {kept.id}
    sources.set_state(kept.id, DocumentState.EXCLUDED)
    assert chunks_of(service) == []


def test_says_which_datasets_are_out_of_date_and_why(
    service: CurationService, add: AddDocument, sources: FakeSources, three: list[str]
) -> None:
    chunks = chunks_of(service)
    guide = [chunk.id for chunk in chunks if chunk.document_id == three[0]]
    trips = [chunk.id for chunk in chunks if chunk.document_id == three[1]]
    service.record_use(DatasetUse("version-1", "SAMPLE guide v1", tuple(guide)))
    service.record_use(DatasetUse("version-2", "SAMPLE all v1", (*guide, *trips)))
    assert [row.stale for row in service.chunks.datasets(PROJECT)] == [{}, {}]

    # The category gets another name.
    category = service.categories.active(PROJECT)[0]
    service.categories.change(category.id, "House rules", "")
    assert service.get_stale_chunks(guide) == dict.fromkeys(guide, (StaleReason.CATEGORY_CHANGED,))
    assert chunks_of(service) == []
    state = service.chunks.state(PROJECT)
    assert (state.to_cut, state.documents) == (3, 0)
    cut_all(service)
    assert {chunk.category_name for chunk in chunks_of(service)} == {"House rules"}
    service.categories.change(category.id, "Rules", "")
    cut_all(service)
    assert [chunk.id for chunk in chunks_of(service)] == [chunk.id for chunk in chunks]
    assert service.get_stale_chunks(guide) == {}

    # One document gets a new version, and the other one goes away.
    add("Guide.pdf", heading("Limits"), words(9, 40), document_id=three[0])
    sources.set_state(three[1], DocumentState.DELETED)
    first, second = service.chunks.datasets(PROJECT)
    assert (first.name, second.name) == ("SAMPLE all v1", "SAMPLE guide v1")
    assert first.stale == {
        StaleReason.DOCUMENT_CHANGED: len(guide),
        StaleReason.DOCUMENT_WITHDRAWN: len(trips),
    }
    assert second.stale == {StaleReason.DOCUMENT_CHANGED: len(guide)}

    # Then the rules for personal data change.
    service.screening.save_rules(
        PROJECT, PrivacyRules(actions={"email": PrivacyAction.KEEP}), based_on=0
    )
    assert service.get_stale_chunks(guide[:1])[guide[0]] == (
        StaleReason.DOCUMENT_CHANGED,
        StaleReason.REDACTION_RULES_CHANGED,
    )
    # The dataset still reads what it was made from.
    assert service.get_chunk(guide[0]).text == chunks[0].text


def test_new_rules_empty_the_list_until_the_next_run(
    service: CurationService, three: list[str]
) -> None:
    """Text that was cleaned with older rules may hold what the new rules look for."""
    before = chunks_of(service)
    rules = PrivacyRules.from_dict({"patterns": [{"name": "Class", "pattern": "Second class"}]})
    service.screening.save_rules(PROJECT, rules, based_on=0)
    assert chunks_of(service) == []
    cut_all(service)
    after = chunks_of(service)
    assert len(after) == len(before)
    assert not any("Second class" in chunk.text for chunk in after)


def test_flags_and_names(service: CurationService, add: AddDocument) -> None:
    harmed = add("Mr Paul Muster.pdf", "Call Mr Paul Muster, +49 30 5550100. " + words(1, 30))
    unknown = add("規程.pdf", "出張は事前に承認を受けてください。", language="ja")
    secret = add("Notes.pdf", heading("Talk with Mr Paul Muster"), words(3, 30))
    rows = [["Damage", "Days"], ["Water", "10"], ["Fire", "20"]]
    table = add("Table.pdf", heading("Deadlines"), Line("", PassageKind.TABLE, rows=rows))
    sort_all(service, [harmed.id, unknown.id, secret.id, table.id])
    rules = PrivacyRules.from_dict({"unsupported_language": "allow"})
    service.screening.save_rules(PROJECT, rules, based_on=0)
    cut_all(service)

    (first,) = chunks_of(service, harmed.id)
    assert first.flags == (ChunkFlag.REDACTION_HARMS_TEXT, ChunkFlag.NO_HEADINGS)
    assert "Muster" not in first.document_name
    (second,) = chunks_of(service, unknown.id)
    assert second.language == "ja"
    assert ChunkFlag.PERSONAL_DATA_NOT_CHECKED in second.flags
    (third,) = chunks_of(service, secret.id)
    assert third.heading_path == ("Talk with [PERSON]",)
    (fourth,) = chunks_of(service, table.id)
    assert (fourth.kind, fourth.flags) == (ChunkKind.TABLE, ())
    left = read_all(service, ChunkFilter(PROJECT, without_flags=(ChunkFlag.REDACTION_HARMS_TEXT,)))
    assert harmed.id not in {chunk.document_id for chunk in left} and len(left) == 3


def test_preview_stores_nothing(service: CurationService, add: AddDocument) -> None:
    ids = [add(f"{number}.pdf", heading("One"), words(number, 200)).id for number in range(30)]
    sort_all(service, ids)
    preview = service.chunks.preview(PROJECT, ChunkSettings(size=100, overlap=10))
    assert (len(preview.documents), preview.usable) == (20, 30)
    assert preview.sizes.chunks == sum(len(row.sizes) for row in preview.documents)
    assert sum(count for _, _, count in preview.sizes.bars) == preview.sizes.chunks
    assert preview.sizes.smallest <= preview.sizes.median <= preview.sizes.largest
    assert preview.shown_document_id == preview.documents[0].id
    assert len(preview.chunks) == len(preview.documents[0].sizes)
    other = service.chunks.preview(PROJECT, ChunkSettings(), document_id=ids[-1])
    assert other.shown_document_id == ids[-1]
    assert service.chunks.sets(PROJECT) == []
    assert chunks_of(service) == []


def test_refuses_settings_that_cannot_work() -> None:
    with pytest.raises(ChunkSettingsNotValidError) as error:
        read_settings({"method": "window", "size": 100, "overlap": 100, "smallest": None})
    assert "as large as the chunk" in error.value.detail
    assert error.value.next_step


def test_the_activity_log_has_no_text(service: CurationService, three: list[str]) -> None:
    security = cast(FakeSecurity, registry.get(Security))
    chunk = chunks_of(service)[0]
    service.record_use(DatasetUse("version-1", "SAMPLE v1", (chunk.id,)))
    actions = {entry.action for entry in security.audit.entries}
    assert {"curation.chunks_cut", "curation.chunks_used"} <= actions
    assert "Claims up to" not in str(security.audit.entries)


def test_the_samples_belong_to_the_project_that_is_open(service: CurationService) -> None:
    """The made-up documents of `sources` appear in every project, with one name of their own."""
    registry.current().provide(Sources, FakeSources())
    project_id = "01900000-0000-7000-8000-0000000000bb"
    (category,) = service.categories.add(project_id, [NewCategory("Everything")])
    service.categories.set_folder_rules(project_id, [("", category.id)])
    service.runs.wait(service.start_classification(project_id).id)
    service.runs.wait(service.start_chunks(project_id).id)
    chunks = read_all(service, ChunkFilter(project_id))
    assert chunks and {chunk.project_id for chunk in chunks} == {project_id}
    assert service.get_stale_chunks([chunk.id for chunk in chunks]) == {}
