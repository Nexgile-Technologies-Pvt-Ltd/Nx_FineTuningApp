"""Chunks that a person splits, joins, changes and drops (CUR-8). All texts are made up."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from nx_engine.contracts.curation import Chunk, ChunkFlag, DatasetUse, StaleReason
from nx_engine.contracts.datasets import (
    Citation,
    Datasets,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
)
from nx_engine.core import registry
from nx_engine.core.errors import AppError, ConflictError, InvalidError
from nx_engine.core.types import PageRequest, utc_now
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.sources import FakeSources, Line
from nx_engine.modules.curation.by_hand.replay import ChunkEditState, adds_words, own_text
from nx_engine.modules.curation.chunking.cut import CutMethod
from nx_engine.modules.curation.chunks import Waiting
from nx_engine.modules.curation.copies.difference import Side
from nx_engine.modules.curation.edits import ChunkEdit, ChunkNotInUseError
from nx_engine.modules.curation.models import ChunkRow
from nx_engine.modules.curation.privacy.rules import PrivacyAction, PrivacyRules
from nx_engine.modules.curation.runs import RunKind
from nx_engine.modules.curation.service import CurationService
from nx_engine.modules.curation.time_limits import DocumentKeeper

from .conftest import PROJECT, AddDocument, logged
from .test_chunks import chunks_of, cut_all, heading, sort_all
from .test_duplicates import words
from .test_time_limits import let_go, tables_with

ONE = "Claims up to 500 euros are paid at once. The team lead signs larger claims."
TWO = "Send the form within 30 days. Later claims need a reason."
THREE = "Write to Ms Anna Beispiel at anna@example.com when a claim is late."


@pytest.fixture
def guide(service: CurationService, add: AddDocument) -> str:
    """Three sections on three pages, each one a chunk."""
    document = add(
        "Guide.pdf",
        heading("Limits"),
        ONE,
        heading("Forms", page=2),
        Line(TWO, page=2),
        heading("Contact", page=3),
        Line(THREE, page=3),
    )
    sort_all(service, [document.id])
    cut_all(service, size=60, overlap=0, smallest=0)
    assert [chunk.heading_path for chunk in chunks_of(service)] == [
        ("Limits",),
        ("Forms",),
        ("Contact",),
    ]
    return document.id


def own(chunk: Chunk) -> str:
    return chunk.text[chunk.repeated_chars :]


def edits(service: CurationService, state: ChunkEditState | None = None) -> list[ChunkEdit]:
    return list(service.edits.page_of(PROJECT, PageRequest(), state=state).items)


# ---- Split, join, change, drop ------------------------------------------------------------


def test_split_gives_two_chunks_with_their_own_places(
    service: CurationService, sources: FakeSources, guide: str
) -> None:
    [limits, forms, contact] = chunks_of(service)
    [_, (at, _)] = service.edits.places_to_split(limits.id)
    assert own(limits)[at:].startswith("The team lead")
    [first, second] = service.edits.split(PROJECT, limits.id, at)
    assert own(first).endswith("paid at once.")
    assert own(second) == "The team lead signs larger claims."
    source = sources.get_text(guide).text
    places = [source[it.position.start : it.position.end] for it in (first, second)]
    assert places[0].endswith("paid at once.") and places[1] == "The team lead signs larger claims."
    assert [it.id for it in chunks_of(service)] == [first.id, second.id, forms.id, contact.id]
    assert first.flags == second.flags == (ChunkFlag.EDITED_BY_HAND,)
    assert (first.ordinal, second.ordinal, forms.ordinal) == (0, 0, 1)
    assert first.token_count + second.token_count <= limits.token_count + 1
    # A part can be split again, and a list read in pages keeps the order.
    [a, b] = service.edits.split(PROJECT, second.id, own(second).index("signs"))
    assert [own(a), own(b)] == ["The team lead", "signs larger claims."]
    assert [it.id for it in chunks_of(service)] == [first.id, a.id, b.id, forms.id, contact.id]


def test_two_parts_from_different_pages_are_joined_and_both_places_stay(
    service: CurationService, sources: FakeSources, guide: str
) -> None:
    [limits, forms, contact] = chunks_of(service)
    [joined] = service.edits.join(PROJECT, [limits.id, forms.id])
    assert own(joined) == f"{own(limits)}\n\n{own(forms)}"
    assert joined.places == (limits.position, forms.position)
    assert (joined.position.first_page, joined.position.last_page) == (1, 2)
    source = sources.get_text(guide).text
    assert [source[it.start : it.end].split()[-1] for it in joined.places] == ["claims.", "reason."]
    assert ChunkFlag.CONTAINS_ADDED_TEXT not in joined.flags
    assert chunks_of(service) == [joined, contact]
    # Split at the same place again: each part has its own page.
    parts = service.edits.split(PROJECT, joined.id, own(joined).index("Forms"))
    assert [it.position.first_page for it in parts] == [1, 2]
    assert [it.position for it in parts] == [limits.position, forms.position]


def test_a_changed_chunk_opens_its_passage_and_shows_what_was_changed(
    service: CurationService, sources: FakeSources, guide: str
) -> None:
    [limits, *_] = chunks_of(service)
    text = own(limits).replace("The team lead signs larger claims.", "").strip()
    [shorter] = service.edits.change(PROJECT, limits.id, text)
    assert shorter.flags == (ChunkFlag.EDITED_BY_HAND,), "leaving words out adds nothing"
    assert shorter.position == limits.position
    chunk, before, after = service.chunks.context(shorter.id)
    assert (chunk, before) == (shorter, "")
    assert after.strip().startswith("Forms")
    beside = service.edits.beside(shorter.id)
    assert beside is not None
    assert [it.text for it in beside.originals] == [limits.text]
    assert [it.text.strip() for it in beside.changes if it.side is Side.ONE] == [
        "The team lead signs larger claims."
    ]
    assert not [it for it in beside.changes if it.side is Side.TWO]
    assert (beside.edit.kind, beside.edit.made_by) == ("change", beside.edit.made_by)
    assert service.edits.beside(limits.id) is None


def test_a_typed_fact_is_marked_as_added_text(service: CurationService, guide: str) -> None:
    [limits, forms, _] = chunks_of(service)
    [typed] = service.edits.change(PROJECT, limits.id, own(limits).replace("500", "900"))
    assert ChunkFlag.CONTAINS_ADDED_TEXT in typed.flags
    beside = service.edits.beside(typed.id)
    assert beside is not None
    assert [(it.text, it.matters) for it in beside.changes if it.side is Side.TWO] == [
        ("900", True)
    ]
    # The mark goes with the words, also after a join and a split.
    [joined] = service.edits.join(PROJECT, [typed.id, forms.id])
    assert ChunkFlag.CONTAINS_ADDED_TEXT in joined.flags
    [first, second] = service.edits.split(PROJECT, joined.id, own(joined).index("Forms"))
    assert ChunkFlag.CONTAINS_ADDED_TEXT in first.flags
    assert ChunkFlag.CONTAINS_ADDED_TEXT not in second.flags
    [back] = service.edits.change(PROJECT, first.id, own(first).replace("900", "500"))
    assert ChunkFlag.CONTAINS_ADDED_TEXT not in back.flags


@pytest.mark.parametrize(
    ("text", "adds"),
    [
        ("Claims are paid.", False),
        ("claims up to 500 euros are paid at once", False),
        ("Claims up to 5,000 euros are paid at once.", True),
        ("Claims up to 500 euros are not paid at once.", True),
        ("Paid at once are claims up to 500 euros.", True),
        ("", False),
    ],
)
def test_what_counts_as_added(text: str, adds: bool) -> None:
    assert adds_words(text, ONE) is adds
    assert adds_words("支払いは30日以内です。", "支払いは10日以内です。") is True
    assert adds_words("支払いは以内です。", "支払いは10日以内です。") is False


def test_typed_personal_data_is_redacted_or_refused(service: CurationService, guide: str) -> None:
    [_, forms, contact] = chunks_of(service)
    [typed] = service.edits.change(PROJECT, forms.id, own(forms) + " Ask ben@example.com first.")
    assert "ben@example.com" not in typed.text and "Ask [EMAIL] first." in typed.text
    assert typed.redactions == {"email": 1}
    # What the document has already, stays as it was decided there.
    [shorter] = service.edits.change(PROJECT, contact.id, "Write to [EMAIL] when a claim is late.")
    assert shorter.redactions == {"email": 1}
    assert ChunkFlag.CONTAINS_ADDED_TEXT not in shorter.flags

    rules = PrivacyRules(actions={"bank_account": PrivacyAction.HOLD})
    service.screening.save_rules(PROJECT, rules, based_on=0)
    cut_all(service)
    [_, forms, _] = chunks_of(service)
    with pytest.raises(InvalidError, match="bank account"):
        service.edits.change(PROJECT, forms.id, "Pay to DE89 3704 0044 0532 0130 00.")


def test_a_document_whose_chunks_are_all_dropped_is_marked_as_unused(
    service: CurationService, guide: str
) -> None:
    ids = [chunk.id for chunk in chunks_of(service)]
    service.edits.drop(PROJECT, ids[:2])
    assert [chunk.id for chunk in chunks_of(service)] == ids[2:]
    assert service.chunks.state(PROJECT).waiting == {}
    service.edits.drop(PROJECT, ids[2:])
    assert chunks_of(service) == []
    state = service.chunks.state(PROJECT)
    assert (state.waiting, state.documents, state.to_cut) == ({Waiting.DROPPED: 1}, 0, 0)
    counts = cut_all(service)
    assert (counts["dropped"], counts["chunks"]) == (1, 0)
    # Taking back one of them is enough to use the document again.
    service.edits.undo(PROJECT, edits(service)[1].row.id)
    assert [chunk.id for chunk in chunks_of(service)] == [ids[1]]


# ---- Take back ----------------------------------------------------------------------------


def test_every_change_can_be_taken_back_in_the_right_order(
    service: CurationService, guide: str
) -> None:
    before = chunks_of(service)
    [limits, forms, contact] = before
    [first, second] = service.edits.split(PROJECT, limits.id, own(limits).index("The team"))
    [joined] = service.edits.join(PROJECT, [second.id, forms.id])
    service.edits.drop(PROJECT, [contact.id])
    after = chunks_of(service)
    assert after == [first, joined]
    [drop, join, split] = edits(service)
    with pytest.raises(ConflictError, match="later"):
        service.edits.undo(PROJECT, split.row.id)
    assert chunks_of(service) == after, "a refused undo changes nothing"
    assert [it.row.state for it in edits(service)] == ["applied"] * 3

    service.edits.undo(PROJECT, join.row.id)
    assert [it.id for it in chunks_of(service)] == [first.id, second.id, forms.id]
    service.edits.undo(PROJECT, split.row.id)
    service.edits.undo(PROJECT, drop.row.id)
    assert chunks_of(service) == before
    with pytest.raises(ConflictError, match="taken back already"):
        service.edits.undo(PROJECT, drop.row.id)
    # The same change again gives the same chunks.
    assert service.edits.split(PROJECT, limits.id, own(limits).index("The team")) == [first, second]
    actions = [entry.action for entry in logged() if entry.object_type == "chunk_edit"]
    assert actions.count("curation.chunks_changed") == 4
    assert actions.count("curation.chunk_change_undone") == 3


def test_what_is_not_possible_says_why(
    service: CurationService, add: AddDocument, guide: str
) -> None:
    other = add("Other.pdf", heading("Other"), words(5, 20)).id
    sort_all(service, [other])
    cut_all(service)
    [limits, forms, contact] = chunks_of(service, guide)
    [far] = chunks_of(service, other)
    for wrong in (
        lambda: service.edits.split(PROJECT, limits.id, 0),
        lambda: service.edits.split(PROJECT, limits.id, len(own(limits))),
        lambda: service.edits.join(PROJECT, [limits.id]),
        lambda: service.edits.join(PROJECT, [limits.id, contact.id]),
        lambda: service.edits.join(PROJECT, [contact.id, far.id]),
        lambda: service.edits.change(PROJECT, limits.id, "  "),
        lambda: service.edits.change(PROJECT, limits.id, own(limits)),
        lambda: service.edits.change(PROJECT, limits.id, words(1, 9000)),
        lambda: service.edits.drop("another project", [limits.id]),
        lambda: service.edits.undo("another project", "no edit"),
    ):
        with pytest.raises(AppError) as refused:
            wrong()
        assert refused.value.next_step
    service.edits.drop(PROJECT, [limits.id])
    with pytest.raises(ChunkNotInUseError):
        service.edits.drop(PROJECT, [limits.id])
    # The document waits for a new cut, so nobody can change its old chunks.
    service.categories.change(service.categories.active(PROJECT)[0].id, "House rules", "")
    with pytest.raises(ChunkNotInUseError):
        service.edits.drop(PROJECT, [forms.id])


# ---- Cut again ------------------------------------------------------------------------------


def test_changes_are_kept_when_the_document_is_cut_again(
    service: CurationService, guide: str
) -> None:
    [limits, forms, contact] = chunks_of(service)
    [typed] = service.edits.change(PROJECT, limits.id, own(limits).replace("500", "900"))
    service.edits.drop(PROJECT, [contact.id])
    service.categories.change(service.categories.active(PROJECT)[0].id, "House rules", "")
    assert chunks_of(service) == []
    cut_all(service)
    now = chunks_of(service)
    assert [it.text for it in now] == [typed.text, forms.text]
    assert {it.category_name for it in now} == {"House rules"}
    assert {it.row.state for it in edits(service)} == {"applied"}
    # Also when nobody can read the document any more.
    service.runs.now(RunKind.ORIGINALS, PROJECT)
    service.categories.change(service.categories.active(PROJECT)[0].id, "Rules", "")
    cut_all(service)
    assert [it.text for it in chunks_of(service)] == [typed.text, forms.text]
    [first, second] = service.edits.split(PROJECT, chunks_of(service)[1].id, 7)
    assert first.position == second.position == forms.position, "nobody can look where it begins"


def test_a_change_goes_with_its_passage_to_a_new_version(
    service: CurationService, add: AddDocument, guide: str
) -> None:
    forms = chunks_of(service)[1]
    [typed] = service.edits.change(PROJECT, forms.id, own(forms).replace("30", "14"))
    add(
        "Guide.pdf",
        heading("New"),
        Line(words(7, 20)),
        heading("Limits"),
        Line("Claims up to 700 euros are paid at once."),
        heading("Forms", page=3),
        Line(TWO, page=3),
        document_id=guide,
    )
    cut_all(service)
    now = chunks_of(service)
    assert own(now[2]) == own(typed)
    assert (now[2].position.first_page, now[2].document_version) == (3, "2")
    assert edits(service)[0].row.state == "applied"


def test_a_change_of_a_passage_that_is_different_now_is_a_conflict(
    service: CurationService, add: AddDocument, guide: str
) -> None:
    [limits, forms, contact] = chunks_of(service)
    mine = own(limits).replace("at once", "within a week")
    service.edits.change(PROJECT, limits.id, mine)
    service.edits.drop(PROJECT, [forms.id])
    service.edits.join(PROJECT, [chunks_of(service)[0].id, contact.id])
    add(
        "Guide.pdf",
        heading("Limits"),
        Line(ONE.replace("500", "700")),
        heading("Forms"),
        Line(TWO.replace("30", "20")),
        heading("Contact"),
        Line(THREE),
        document_id=guide,
    )
    cut_all(service)
    assert all(it.flags == () for it in chunks_of(service)), "the new text is in use as it is"
    [join, drop, change] = edits(service, ChunkEditState.CONFLICT)
    assert (change.before, change.after) == ((own(limits),), (mine,))
    assert change.document_name == "Guide.pdf"

    # The change is shown against the new text, and a person decides.
    near = service.edits.closest(change.row, change.before)
    assert near is not None and "700 euros" in near.text
    newer = mine.replace("500", "700")
    [solved] = service.edits.use_here(PROJECT, change.row.id, near.id, newer)
    assert own(solved) == newer
    near = service.edits.closest(drop.row, drop.before)
    assert near is not None and "20 days" in near.text
    assert service.edits.use_here(PROJECT, drop.row.id, near.id) == []
    with pytest.raises(ConflictError, match="cannot be made here"):
        service.edits.use_here(PROJECT, join.row.id, solved.id)
    service.edits.undo(PROJECT, join.row.id)
    assert edits(service, ChunkEditState.CONFLICT) == []
    assert [own(it).split()[0] for it in chunks_of(service)] == ["Limits", "Contact"]
    # And it stays like this.
    before = chunks_of(service)
    cut_all(service)
    assert chunks_of(service) == before


def test_other_sizes_make_conflicts_and_the_old_sizes_solve_them(
    service: CurationService, guide: str
) -> None:
    [limits, *_] = chunks_of(service)
    [typed] = service.edits.change(PROJECT, limits.id, own(limits).replace("500", "900"))
    before = chunks_of(service)
    cut_all(service, method=CutMethod.WINDOW, size=50, overlap=0)
    assert [it.row.state for it in edits(service)] == ["conflict"]
    assert not any(it.flags for it in chunks_of(service))
    cut_all(service, method=CutMethod.HEADINGS, size=60, overlap=0, smallest=0)
    assert chunks_of(service) == before
    # Given up while other sizes are in use, it is also gone from the first set.
    cut_all(service, method=CutMethod.WINDOW, size=50, overlap=0)
    service.edits.undo(PROJECT, edits(service)[0].row.id)
    cut_all(service, method=CutMethod.HEADINGS, size=60, overlap=0, smallest=0)
    assert typed.id not in {it.id for it in chunks_of(service)}
    assert chunks_of(service)[0] == limits


def test_the_sizes_of_the_set_follow_the_changes(service: CurationService, guide: str) -> None:
    def sizes() -> tuple[dict[int, int], dict[int, int]]:
        [row, *_] = service.chunks.sets(PROJECT)
        now: dict[int, int] = {}
        for chunk in chunks_of(service):
            now[chunk.token_count] = now.get(chunk.token_count, 0) + 1
        return {size: count for size, count in row.sizes}, now

    [limits, forms, _] = chunks_of(service)
    service.edits.join(PROJECT, [limits.id, forms.id])
    kept, counted = sizes()
    assert kept == counted
    service.edits.undo(PROJECT, edits(service)[0].row.id)
    kept, counted = sizes()
    assert kept == counted and service.chunks.state(PROJECT).chunks == 3


# ---- Pairs --------------------------------------------------------------------------------


@pytest.fixture
def datasets(service: CurationService) -> FakeDatasets:
    made_up = FakeDatasets()
    registry.current().provide(Datasets, made_up)
    return made_up


def pair(chunk: Chunk, question: str, answer: str) -> NewRow:
    citation = Citation(
        chunk_id=chunk.id,
        chunk_digest="",
        document_id=chunk.document_id,
        document_name=chunk.document_name,
        document_version=chunk.document_version,
        document_digest="",
        folder="",
    )
    return NewRow(
        kind=RowKind.CHAT,
        messages=(
            Message(role="user", content=question),
            Message(role="assistant", content=answer),
        ),
        origin=RowOrigin.TEACHER,
        citations=(citation,),
    )


def test_pairs_that_cite_a_changed_chunk_are_flagged(
    service: CurationService, datasets: FakeDatasets, guide: str
) -> None:
    [limits, forms, contact] = chunks_of(service)
    draft = datasets.create_draft(project_id=PROJECT, name="SAMPLE Claims")
    datasets.add_rows(
        draft.id,
        [pair(limits, "What is the limit?", "500 euros."), pair(forms, "When?", "30 days.")],
    )
    frozen = datasets.freeze(draft.id)
    service.record_use(DatasetUse(frozen.id, "SAMPLE Claims v1", (limits.id, forms.id)))
    [found], more = service.pairs.using(PROJECT, limits.id)
    assert (found.question, found.answer, more) == ("What is the limit?", "500 euros.", False)
    assert service.pairs.flagged(PROJECT) == ([], False)

    [typed] = service.edits.change(PROJECT, limits.id, own(limits).replace("500", "900"))
    service.edits.drop(PROJECT, [contact.id])
    assert service.get_stale_chunks([limits.id, forms.id, typed.id]) == {
        limits.id: (StaleReason.EDITED_BY_HAND,)
    }
    [affected] = service.chunks.datasets(PROJECT)
    assert affected.stale == {StaleReason.EDITED_BY_HAND: 1}
    [flagged], _ = service.pairs.flagged(PROJECT)
    assert (flagged.question, flagged.version.id) == ("What is the limit?", frozen.id)
    assert service.edits.instead_of(limits.id) == [typed]
    assert service.edits.instead_of(contact.id) == []

    # In the next version, the same row is flagged once, with the newest version.
    newer = datasets.create_draft(project_id=PROJECT, parent_version_id=frozen.id)
    [flagged], _ = service.pairs.flagged(PROJECT)
    assert flagged.version.id == newer.id

    assert service.pairs.still_right(PROJECT, flagged.row_id, limits.id) == 1
    assert service.pairs.flagged(PROJECT) == ([], False)
    assert service.pairs.still_right(PROJECT, flagged.row_id, limits.id) == 0
    [entry] = [it for it in logged() if it.action == "curation.pair_checked_again"]
    assert entry.object_id == flagged.row_id

    # Taking the change back makes the old chunk right again, and flags what was made from the new one.
    datasets.add_rows(newer.id, [pair(typed, "And now?", "900 euros.")])
    service.edits.undo(PROJECT, edits(service)[1].row.id)
    [flagged], _ = service.pairs.flagged(PROJECT)
    assert flagged.question == "And now?"


def test_a_pair_that_a_person_corrected_after_the_change_is_done(
    service: CurationService, datasets: FakeDatasets, guide: str
) -> None:
    [limits, *_] = chunks_of(service)
    draft = datasets.create_draft(project_id=PROJECT, name="SAMPLE Claims")
    datasets.add_rows(draft.id, [pair(limits, "What is the limit?", "500 euros.")])
    service.edits.change(PROJECT, limits.id, own(limits).replace("500", "900"))
    [row] = datasets.rows[draft.id]
    for days, flagged in ((-1, 1), (1, 0)):
        when = utc_now() + timedelta(days=days)
        datasets.rows[draft.id] = [replace(row, written_by="Sample Owner", written_at=when)]
        assert len(service.pairs.flagged(PROJECT)[0]) == flagged


def test_a_project_and_a_deleted_document_take_their_changes_with_them(
    service: CurationService, guide: str
) -> None:
    [limits, *_] = chunks_of(service)
    service.edits.change(PROJECT, limits.id, "Zeppelin")
    assert tables_with("Zeppelin") == {"curation_chunks", "curation_chunk_edits"}
    let_go(DocumentKeeper(service.duplicates, service.map_look), [guide])
    assert tables_with("Zeppelin") == set()


def test_own_text_is_without_what_repeats() -> None:
    assert own_text(ChunkRow(text="Limits\n\nPay.", repeated_chars=8)) == "Pay."
