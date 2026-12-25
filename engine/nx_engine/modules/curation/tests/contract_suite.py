"""One set of checks that the fake and the real module both have to pass.

Subclass ``CurationContractSuite`` and provide the ``curation`` and ``project_id``
fixtures. The project needs at least three chunks in at least two documents.
"""

from __future__ import annotations

import dataclasses

import pytest

from nx_engine.contracts.curation import (
    MAX_PAGE_SIZE,
    Chunk,
    ChunkFilter,
    ChunkNotFoundError,
    ConceptMap,
    Curation,
    DatasetUse,
    InvalidFilterError,
)


def read_all(curation: Curation, filter: ChunkFilter) -> list[Chunk]:
    chunks: list[Chunk] = []
    while True:
        page = curation.list_chunks(filter)
        chunks.extend(page.items)
        if page.next_cursor is None:
            return chunks
        filter = dataclasses.replace(filter, cursor=page.next_cursor)


class CurationContractSuite:
    def test_offers_every_call(self, curation: Curation) -> None:
        assert isinstance(curation, Curation)

    def test_paging_gives_every_chunk_once_in_order(
        self, curation: Curation, project_id: str
    ) -> None:
        whole = read_all(curation, ChunkFilter(project_id, limit=MAX_PAGE_SIZE))
        assert len(whole) >= 3
        for limit in (1, 2, len(whole)):
            assert read_all(curation, ChunkFilter(project_id, limit=limit)) == whole
        places = [(chunk.document_id, chunk.ordinal) for chunk in whole]
        assert places == sorted(places)
        assert len(set(places)) == len(places)

    def test_lists_one_chunk_set_only(self, curation: Curation, project_id: str) -> None:
        chunks = read_all(curation, ChunkFilter(project_id))
        assert len({chunk.chunk_set_id for chunk in chunks}) == 1

    def test_get_returns_what_list_returned(self, curation: Curation, project_id: str) -> None:
        for chunk in read_all(curation, ChunkFilter(project_id)):
            assert curation.get_chunk(chunk.id) == chunk

    def test_every_chunk_points_to_its_source(self, curation: Curation, project_id: str) -> None:
        for chunk in read_all(curation, ChunkFilter(project_id)):
            assert chunk.document_id
            assert chunk.document_version
            assert chunk.document_name
            assert 0 <= chunk.position.start < chunk.position.end
            assert 0 <= chunk.repeated_chars < len(chunk.text)
            assert chunk.token_count > 0
            assert chunk.redaction_version

    def test_document_filter(self, curation: Curation, project_id: str) -> None:
        chunks = read_all(curation, ChunkFilter(project_id))
        wanted = chunks[0].document_id
        filtered = read_all(curation, ChunkFilter(project_id, document_ids=(wanted,)))
        assert filtered == [chunk for chunk in chunks if chunk.document_id == wanted]
        assert len(filtered) < len(chunks)

    def test_category_filter(self, curation: Curation, project_id: str) -> None:
        chunks = read_all(curation, ChunkFilter(project_id))
        wanted = chunks[0].category_id
        assert wanted is not None
        filtered = read_all(curation, ChunkFilter(project_id, category_ids=(wanted,)))
        assert filtered == [chunk for chunk in chunks if chunk.category_id == wanted]

    def test_unknown_project_is_empty(self, curation: Curation) -> None:
        page = curation.list_chunks(ChunkFilter("no-such-project"))
        assert page.items == ()
        assert page.next_cursor is None

    @pytest.mark.parametrize("limit", [0, -1, MAX_PAGE_SIZE + 1])
    def test_refuses_a_bad_limit(self, curation: Curation, project_id: str, limit: int) -> None:
        with pytest.raises(InvalidFilterError) as error:
            curation.list_chunks(ChunkFilter(project_id, limit=limit))
        assert error.value.detail
        assert error.value.next_step

    @pytest.mark.parametrize("cursor", ["", "nonsense", "ZmFrZTotMQ==", "é"])
    def test_refuses_a_foreign_cursor(
        self, curation: Curation, project_id: str, cursor: str
    ) -> None:
        with pytest.raises(InvalidFilterError):
            curation.list_chunks(ChunkFilter(project_id, cursor=cursor))

    def test_unknown_chunk_says_what_to_do(self, curation: Curation) -> None:
        with pytest.raises(ChunkNotFoundError) as error:
            curation.get_chunk("no-such-chunk")
        assert error.value.code == "curation.chunk_not_found"
        assert error.value.next_step

    def test_clusters_match_the_chunks(self, curation: Curation, project_id: str) -> None:
        chunks = read_all(curation, ChunkFilter(project_id))
        clusters = curation.get_duplicate_clusters([chunk.document_id for chunk in chunks])
        for chunk in chunks:
            assert clusters.get(chunk.document_id) == chunk.duplicate_cluster_id
        assert curation.get_duplicate_clusters([]) == {}
        assert curation.get_duplicate_clusters(["no-such-document"]) == {}

    def test_fresh_chunks_are_not_stale(self, curation: Curation, project_id: str) -> None:
        chunks = read_all(curation, ChunkFilter(project_id))
        assert curation.get_stale_chunks([chunk.id for chunk in chunks]) == {}
        with pytest.raises(ChunkNotFoundError):
            curation.get_stale_chunks(["no-such-chunk"])

    def test_records_the_use_by_a_dataset(self, curation: Curation, project_id: str) -> None:
        chunk = read_all(curation, ChunkFilter(project_id))[0]
        use = DatasetUse("dataset-version-1", "SAMPLE dataset v1", (chunk.id,))
        curation.record_use(use)
        curation.record_use(use)
        with pytest.raises(ChunkNotFoundError):
            curation.record_use(DatasetUse("dataset-version-2", "SAMPLE", ("no-such-chunk",)))

    def test_a_concept_map_fits_together(self, curation: Curation, project_id: str) -> None:
        found = curation.get_concept_map(project_id)
        assert found.project_id == project_id
        terms = {term.id: term for term in found.terms}
        assert len(terms) == len(found.terms)
        for term in found.terms:
            assert term.label and term.label not in term.synonyms
            for chunk_id in term.chunk_ids:
                assert curation.get_chunk(chunk_id).project_id == project_id
        for link in found.links:
            assert link.source_id in terms and link.target_id in terms
            assert link.source_id != link.target_id

    def test_a_project_without_a_map_has_an_empty_one(self, curation: Curation) -> None:
        assert curation.get_concept_map("no-such-project") == ConceptMap("no-such-project")
