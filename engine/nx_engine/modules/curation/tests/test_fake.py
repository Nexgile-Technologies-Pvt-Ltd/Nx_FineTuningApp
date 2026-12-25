"""The fake passes the same checks as the module, and covers the cases users meet."""

from __future__ import annotations

import dataclasses

import pytest

from nx_engine.contracts.curation import ChunkFilter, ChunkFlag, ChunkKind, StaleReason
from nx_engine.fakes.curation import (
    SAMPLE_CHUNK_SET_ID,
    SAMPLE_OLD_CHUNK_SET_ID,
    SAMPLE_PROJECT_ID,
    FakeCuration,
    make_chunk,
    sample_chunks,
)

from .contract_suite import CurationContractSuite, read_all


class TestFakeCuration(CurationContractSuite):
    @pytest.fixture
    def curation(self) -> FakeCuration:
        return FakeCuration()

    @pytest.fixture
    def project_id(self) -> str:
        return SAMPLE_PROJECT_ID


def test_sample_is_labelled_as_made_up() -> None:
    assert FakeCuration.is_fake
    assert all(chunk.document_name.startswith("SAMPLE") for chunk in sample_chunks())


def test_sample_is_the_same_each_time() -> None:
    assert sample_chunks() == sample_chunks()
    assert len({chunk.id for chunk in sample_chunks()}) == len(sample_chunks())


def test_sample_covers_the_cases_a_user_of_the_contract_meets() -> None:
    chunks = read_all(FakeCuration(), ChunkFilter(SAMPLE_PROJECT_ID))
    assert {chunk.kind for chunk in chunks} == set(ChunkKind)
    assert {flag for chunk in chunks for flag in chunk.flags} == set(ChunkFlag)
    assert {chunk.language for chunk in chunks} == {"en", "ja"}
    assert any(chunk.redactions for chunk in chunks)
    clusters = [c.duplicate_cluster_id for c in chunks if c.duplicate_cluster_id]
    documents = {c.document_id for c in chunks if c.duplicate_cluster_id}
    assert len(set(clusters)) == 1
    assert len(documents) == 2


def test_an_older_set_stays_readable() -> None:
    curation = FakeCuration()
    old = read_all(curation, ChunkFilter(SAMPLE_PROJECT_ID, SAMPLE_OLD_CHUNK_SET_ID))
    new = read_all(curation, ChunkFilter(SAMPLE_PROJECT_ID))
    assert {chunk.chunk_set_id for chunk in new} == {SAMPLE_CHUNK_SET_ID}
    assert not {chunk.id for chunk in old} & {chunk.id for chunk in new}
    assert curation.get_chunk(old[0].id) == old[0]


def test_filters_by_language_kind_and_flag() -> None:
    curation = FakeCuration()
    by_language = read_all(curation, ChunkFilter(SAMPLE_PROJECT_ID, languages=("ja",)))
    assert [chunk.language for chunk in by_language] == ["ja"]
    tables = read_all(curation, ChunkFilter(SAMPLE_PROJECT_ID, kinds=(ChunkKind.TABLE,)))
    assert [chunk.kind for chunk in tables] == [ChunkKind.TABLE]
    clean = read_all(curation, ChunkFilter(SAMPLE_PROJECT_ID, without_flags=tuple(ChunkFlag)))
    assert clean
    assert not any(chunk.flags for chunk in clean)


def test_takes_the_chunks_of_a_test() -> None:
    first = make_chunk("One.", document_id="a")
    second = make_chunk("Two.", document_id="b", ordinal=3)
    curation = FakeCuration([second, first])
    assert read_all(curation, ChunkFilter(SAMPLE_PROJECT_ID, limit=1)) == [first, second]
    with pytest.raises(dataclasses.FrozenInstanceError):
        first.text = "changed"  # type: ignore[misc]


def test_a_test_can_make_a_chunk_stale() -> None:
    chunk = make_chunk("One.")
    curation = FakeCuration([chunk])
    curation.make_stale(chunk.id, StaleReason.CATEGORY_CHANGED)
    assert curation.get_stale_chunks([chunk.id]) == {chunk.id: (StaleReason.CATEGORY_CHANGED,)}


def test_the_sample_map_has_a_passage_for_every_term() -> None:
    curation = FakeCuration()
    found = curation.get_concept_map(SAMPLE_PROJECT_ID)
    assert len(found.terms) > 2 and found.links
    for term in found.terms:
        texts = [curation.get_chunk(chunk_id).text.casefold() for chunk_id in term.chunk_ids]
        assert texts and all(term.label in text for text in texts)
    assert FakeCuration([]).get_concept_map(SAMPLE_PROJECT_ID).terms == ()
