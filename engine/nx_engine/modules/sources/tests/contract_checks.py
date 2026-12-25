"""Checks that every implementation of the ``sources`` contract has to pass.

``test_contract.py`` runs them against the fake and against the real module.
"""

from __future__ import annotations

import pytest

from nx_engine.contracts.sources import (
    AccessState,
    DocumentFilter,
    DocumentNotFoundError,
    DocumentState,
    InvalidCursorError,
    PageNotFoundError,
    Sources,
    TextNotAvailableError,
    iter_documents,
    locate,
)

EVERY_STATE = DocumentFilter(states=())


def check_interface(sources: Sources) -> None:
    assert isinstance(sources, Sources)


def check_only_ready_by_default(sources: Sources) -> None:
    everything = list(iter_documents(sources, EVERY_STATE))
    ready = list(iter_documents(sources))
    assert {doc.state for doc in ready} == {DocumentState.READY}
    assert len(everything) > len(ready)
    for doc in everything:
        assert doc.state is DocumentState.READY or doc.state_reason


def check_paging(sources: Sources) -> None:
    expected = [doc.id for doc in iter_documents(sources, EVERY_STATE)]
    seen: list[str] = []
    cursor = None
    while True:
        batch = sources.list_documents(EVERY_STATE, cursor=cursor, limit=2)
        assert 1 <= len(batch.items) <= 2
        seen += [doc.id for doc in batch.items]
        cursor = batch.next_cursor
        if cursor is None:
            break
    assert seen == expected
    assert len(set(seen)) == len(seen)
    with pytest.raises(InvalidCursorError):
        sources.list_documents(cursor="not a cursor")
    for limit in (0, 201):
        with pytest.raises(ValueError, match="limit"):
            sources.list_documents(limit=limit)


def check_text_and_positions(sources: Sources) -> None:
    for doc in iter_documents(sources):
        text = sources.get_text(doc.id)
        assert (text.document_id, text.version, text.digest) == (doc.id, doc.version, doc.digest)
        last_end = 0
        for index, passage in enumerate(text.passages):
            assert passage.index == index
            assert text.text[passage.start : passage.end] == passage.text
            assert text.text[last_end : passage.start].strip() == "", "text outside all passages"
            assert passage.positions, "a passage without a place on a page"
            assert passage.positions[0].start == passage.start
            assert passage.positions[-1].end == passage.end
            for position in passage.positions:
                assert 1 <= position.page <= text.page_count
                if position.box is not None:
                    box = position.box
                    assert 0 <= box.left <= box.right <= 1
                    assert 0 <= box.top <= box.bottom <= 1
            last_end = passage.end
        assert text.text[last_end:].strip() == ""
        assert len({passage.id for passage in text.passages}) == len(text.passages)
        assert sources.get_text(doc.id) == text, "the same call has to give the same text"


def check_locate(sources: Sources) -> None:
    doc = sources.list_documents().items[0]
    text = sources.get_text(doc.id)
    passage = text.passages[1]
    places = locate(text, passage.start + 1, passage.end)
    assert [place.page for place in places] == [p.page for p in passage.positions]
    assert places[0].start == passage.start + 1
    assert locate(text, passage.start, passage.start) == ()
    with pytest.raises(ValueError, match="outside"):
        locate(text, 0, len(text.text) + 1)


def check_pages(sources: Sources) -> None:
    for doc in iter_documents(sources):
        text = sources.get_text(doc.id)
        on_pages: set[str] = set()
        for number in range(1, text.page_count + 1):
            page = sources.get_page(doc.id, number)
            assert (page.number, page.page_count) == (number, text.page_count)
            assert page.width > 0
            assert page.height > 0
            on_pages |= {passage.id for passage in page.passages}
        assert on_pages == {passage.id for passage in text.passages}
        for number in (0, text.page_count + 1):
            with pytest.raises(PageNotFoundError):
                sources.get_page(doc.id, number)


def check_page_images(sources: Sources) -> None:
    with_picture = 0
    for doc in iter_documents(sources):
        has_layout = any(
            position.box
            for passage in sources.get_text(doc.id).passages
            for position in passage.positions
        )
        image = sources.get_page_image(doc.id, 1, width=200)
        assert (image is not None) or not has_layout
        if image is not None:
            with_picture += 1
            assert image.media_type in ("image/png", "image/jpeg", "image/webp")
            assert image.data
            assert abs(image.width - 200) <= 1
    assert with_picture


def check_not_ready_is_refused(sources: Sources) -> None:
    states = (DocumentState.NEEDS_REVIEW, DocumentState.SKIPPED, DocumentState.DELETED)
    for state in states:
        documents = list(iter_documents(sources, DocumentFilter(states=(state,))))
        assert documents, f"the test data has no document that is {state}"
        for doc in documents:
            with pytest.raises(TextNotAvailableError) as caught:
                sources.get_text(doc.id)
            assert caught.value.state is state
            assert caught.value.next_step
            with pytest.raises(TextNotAvailableError):
                sources.get_page(doc.id, 1)
    doubtful = sources.list_documents(DocumentFilter(states=(DocumentState.NEEDS_REVIEW,)))
    assert sources.get_text(doubtful.items[0].id, allow_unchecked=True).text


def check_deleted_version_stays_readable(sources: Sources) -> None:
    deleted = sources.list_documents(DocumentFilter(states=(DocumentState.DELETED,))).items[0]
    assert sources.get_text(deleted.id, version=deleted.version).text


def check_a_dropped_original_is_gone(sources: Sources) -> None:
    doc = next(doc for doc in iter_documents(sources) if doc.also_at)
    copy = doc.also_at[0]
    sources.drop_original(doc.id, reason="Its redacted copy is enough.")
    after = sources.get_document(doc.id)
    assert after.state is DocumentState.EXCLUDED
    assert after.state_reason == "Its redacted copy is enough."
    assert (after.name, after.original_dropped) == (doc.name, True)
    for version in (None, doc.version):
        with pytest.raises(TextNotAvailableError):
            sources.get_text(doc.id, version=version, allow_unchecked=True)
        with pytest.raises(TextNotAvailableError):
            sources.get_page(doc.id, 1, version=version, allow_unchecked=True)
    assert sources.get_text(copy.document_id).text, "the copy is another document"
    assert not sources.get_document(copy.document_id).original_dropped


def check_a_name_can_be_forgotten_too(sources: Sources) -> None:
    first, second = [doc for doc in iter_documents(sources) if not doc.also_at][:2]
    sources.drop_original(first.id, reason="A person asked for it.", forget_name=True)
    sources.drop_original(second.id, reason="Its redacted copy is enough.")
    sources.drop_original(second.id, reason="A person asked for it.", forget_name=True)
    for doc in (first, second):
        after = sources.get_document(doc.id)
        assert (after.name, after.path, after.folder) == (
            "Removed document",
            "Removed document",
            "",
        )
        assert (after.author, after.original_dropped) == (None, True)
        assert after.state_reason == "A person asked for it."


def check_a_document_goes_back_to_the_queue(sources: Sources) -> None:
    doc = next(iter_documents(sources))
    for reason in ("Page 1 says 350 euros. Made up.", "It waits already."):
        sources.send_to_review(doc.id, reason)
        after = sources.get_document(doc.id)
        assert after.state is DocumentState.NEEDS_REVIEW
        assert "Page 1 says 350 euros. Made up." in (after.state_reason or "")
    with pytest.raises(TextNotAvailableError):
        sources.get_text(doc.id)
    deleted = sources.list_documents(DocumentFilter(states=(DocumentState.DELETED,))).items[0]
    with pytest.raises(TextNotAvailableError):
        sources.send_to_review(deleted.id, "Too late.")
    with pytest.raises(DocumentNotFoundError):
        sources.send_to_review("01900000-0000-7000-8000-ffffffffffff", "Who?")


def check_unknown_ids(sources: Sources) -> None:
    doc = sources.list_documents().items[0]
    with pytest.raises(DocumentNotFoundError) as caught:
        sources.get_document("01900000-0000-7000-8000-ffffffffffff")
    assert caught.value.code == "sources.document_not_found"
    for version in (0, doc.version + 1):
        with pytest.raises(DocumentNotFoundError):
            sources.get_text(doc.id, version=version)


def check_same_content_in_two_places(sources: Sources) -> None:
    shared = [doc for doc in iter_documents(sources) if doc.also_at]
    assert len(shared) >= 2
    for doc in shared:
        for place in doc.also_at:
            other = sources.get_document(place.document_id)
            assert other.digest == doc.digest
            assert other.path == place.path
            assert doc.id in {back.document_id for back in other.also_at}


def check_filters(sources: Sources) -> None:
    doc = next(doc for doc in iter_documents(sources) if doc.folder)

    def found(**conditions: object) -> list[str]:
        wanted = DocumentFilter(**conditions)  # type: ignore[arg-type]
        return [match.id for match in iter_documents(sources, wanted)]

    assert doc.id in found(project_id=doc.project_id)
    assert doc.id in found(folder=doc.folder)
    assert doc.id not in found(folder=doc.folder[:-1]), "a folder is not a text prefix"
    assert doc.id in found(source_ids=(doc.source_id,))
    assert found(document_ids=(doc.id,)) == [doc.id]
    assert doc.id in found(digest=doc.digest)
    assert doc.id in found(name_contains=doc.name[1:6].upper())
    assert found(media_types=("application/x-none",)) == []


def check_access(sources: Sources) -> None:
    ids = [doc.id for doc in iter_documents(sources)]
    access = sources.get_access(ids)
    assert set(access) == set(ids)
    for id_, found in access.items():
        assert found.document_id == id_
        if found.state is AccessState.UNKNOWN:
            assert found.gates == (), "nobody may conclude anything from it"
            assert found.note
        else:
            assert found.gates
    assert sources.get_access([]) == {}
    with pytest.raises(DocumentNotFoundError):
        sources.get_access([ids[0], "01900000-0000-7000-8000-ffffffffffff"])


CONTRACT_CHECKS = [
    check_interface,
    check_only_ready_by_default,
    check_paging,
    check_text_and_positions,
    check_locate,
    check_pages,
    check_page_images,
    check_not_ready_is_refused,
    check_deleted_version_stays_readable,
    check_a_dropped_original_is_gone,
    check_a_name_can_be_forgotten_too,
    check_a_document_goes_back_to_the_queue,
    check_unknown_ids,
    check_same_content_in_two_places,
    check_filters,
    check_access,
]
