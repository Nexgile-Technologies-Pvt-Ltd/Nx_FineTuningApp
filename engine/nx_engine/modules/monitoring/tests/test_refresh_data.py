"""Which rows a changed document takes out, and which ones a refresh trains on."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

import pytest

from nx_engine.contracts.datasets import NewRow, Split, TestCase
from nx_engine.contracts.monitoring import DocumentEffect
from nx_engine.contracts.sources import DocumentState
from nx_engine.fakes.datasets import CHAT_VERSION_ID, SAMPLE_LINE_ID
from nx_engine.fakes.evaluation import FakeEvaluation
from nx_engine.fakes.registry import LIVE_VERSION_ID, FakeRegistry, sample_new_version
from nx_engine.modules.monitoring.refresh_data import Choice, DataParts, RefreshData

from .library import Library


class Desk:
    def __init__(self) -> None:
        self.registry = FakeRegistry()
        self.library = Library(self.registry)
        self.evaluation = FakeEvaluation()

    @property
    def data(self) -> RefreshData:
        return RefreshData(
            DataParts(
                registry=self.registry,
                datasets=self.library.datasets,
                curation=self.library.curation,
                sources=self.library.sources,
                evaluation=self.evaluation,
            )
        )

    def choose(self, *without: str, version_id: str = LIVE_VERSION_ID) -> Choice:
        return self.data.choose(self.registry.get(version_id), seed="one", without=without)

    def rows(self, choice: Choice, percent: int = 20) -> list[NewRow]:
        return [row for _, row in self.data.rows(choice, percent)]


@pytest.fixture
def desk() -> Desk:
    return Desk()


def cited(rows: list[NewRow]) -> Counter[str]:
    return Counter(it.document_name for row in rows for it in row.citations)


def test_without_a_change_there_is_nothing_new(desk: Desk) -> None:
    choice = desk.choose()
    assert choice.documents == ()
    assert not choice.is_something_new
    assert (choice.rows_total, choice.rows_out) == (110, 0), "the rows for testing do not count"


def test_one_changed_passage_takes_out_one_row(desk: Desk) -> None:
    """MON-4: only the affected data."""
    desk.library.change(3, p4="The limit is 40 days now.")
    desk.library.cut()
    choice = desk.choose()
    assert [(it.name, it.effect, it.rows) for it in choice.documents] == [
        ("Sample guide 3.pdf", DocumentEffect.CHANGED, 10)
    ]
    assert choice.documents[0].detail == "Version 1 is now version 2."
    assert (choice.rows_of_changed, choice.rows_out) == (10, 1)
    assert [it.text for it in choice.passages] == ["The limit is 40 days now."]
    assert choice.documents_total == 11, "the twelfth is only behind rows for testing"


def test_a_changed_document_without_new_passages_says_so(desk: Desk) -> None:
    desk.library.change(3, p4="The limit is 40 days now.")
    choice = desk.choose()
    assert choice.uncut == (desk.library.id_of(3),)
    assert choice.passages == ()
    assert choice.rows_out == 10, "nobody knows yet which of them still hold"


def test_a_document_that_only_moved_its_text_affects_nothing(desk: Desk) -> None:
    desk.library.write(3, list(reversed(desk.library.passages(3))))
    desk.library.cut()
    choice = desk.choose()
    assert len(choice.documents) == 1
    assert not choice.is_something_new
    assert choice.rows_out == 0


def test_a_passage_that_never_had_a_row_is_not_new(desk: Desk) -> None:
    more = [*desk.library.passages(3), "Nobody asked about this."]
    desk.library.write(3, more)
    desk.library.cut()
    rows = desk.library.datasets.rows[CHAT_VERSION_ID]
    # The live version has learnt from the version with this passage, and has no row for it.
    desk.library.datasets.rows[CHAT_VERSION_ID] = [
        replace(row, citations=tuple(replace(it, document_version="2") for it in row.citations))
        if row.citations[0].document_id == desk.library.id_of(3)
        else row
        for row in rows
    ]
    desk.library.write(3, [*more, "This one is new."])
    desk.library.cut()
    assert [it.text for it in desk.choose().passages] == ["This one is new."]


def test_rows_of_a_deleted_document_leave_the_sample(desk: Desk) -> None:
    desk.library.delete(3)
    desk.library.add_rows(5, 1)
    choice = desk.choose()
    assert [(it.effect, it.detail) for it in choice.documents] == [
        (DocumentEffect.GONE, "Deleted at its source.")
    ]
    assert choice.rows_out == 10
    assert "Sample guide 3.pdf" not in cited(desk.rows(choice, 100))


def test_a_new_version_that_cannot_be_read_says_why(desk: Desk) -> None:
    desk.library.change(3, p4="?")
    desk.library.sources.set_state(
        desk.library.id_of(3), DocumentState.NEEDS_REVIEW, "The scan is hard to read."
    )
    (document,) = desk.choose().documents
    assert document.effect is DocumentEffect.NOT_READABLE
    assert document.detail == "Version 2 cannot be used yet. The scan is hard to read."


def test_the_sample_has_a_fifth_of_each_category(desk: Desk) -> None:
    """MON-8. Ten rows for training from most guides, and two topics have fewer rows."""
    new = desk.library.add_rows(3, 1, 2)
    choice = desk.choose()
    rows = desk.rows(choice)
    assert choice.rows_new == 2
    assert choice.kept(20) == len(rows) - 2
    before = Counter(
        (it.category, it.split)
        for it in desk.library.datasets.rows[CHAT_VERSION_ID]
        if it.split is not Split.TEST
    )
    after = Counter((it.category, it.split) for it in rows if "new passage" not in answer_of(it))
    assert after == {group: -(-count // 5) for group, count in before.items()}
    assert new.id not in {it.dataset_version_id for it in choice.version.datasets}


def test_the_same_sample_comes_each_time_and_another_one_next_time(desk: Desk) -> None:
    desk.library.add_rows(3, 1)
    first, again = desk.rows(desk.choose()), desk.rows(desk.choose())
    assert first == again
    other = desk.data.choose(desk.registry.get(LIVE_VERSION_ID), seed="two")
    assert desk.rows(other) != first


def test_all_rows_that_hold_are_there_for_a_start_from_the_base_model(desk: Desk) -> None:
    desk.library.change(3, p4="The limit is 40 days now.")
    desk.library.cut()
    assert len(desk.rows(desk.choose(), 100)) == 109


def test_rows_of_a_document_that_a_person_leaves_out(desk: Desk) -> None:
    out = desk.library.id_of(4)
    choice = desk.choose(out)
    assert [(it.id, it.detail) for it in choice.documents] == [(out, "Left out for this refresh.")]
    assert "Sample guide 4.pdf" not in cited(desk.rows(choice, 100))


def test_a_row_that_somebody_took_out_of_the_dataset_does_not_come_back(desk: Desk) -> None:
    datasets = desk.library.datasets
    parent = desk.library.add_rows(3, 1, parent=CHAT_VERSION_ID)
    wrong = datasets.rows[parent.id][0]
    datasets.rows[parent.id] = datasets.rows[parent.id][1:]
    choice = desk.choose()
    assert (choice.rows_new, choice.rows_out) == (1, 1)
    assert wrong.messages not in [it.messages for it in desk.rows(choice, 100)]


def test_the_rows_of_the_version_it_went_on_from_count_as_well(desk: Desk) -> None:
    more = desk.library.add_rows(3, 1, 2)
    child = desk.registry.register(
        replace(sample_new_version("refreshed"), parent_version_id=LIVE_VERSION_ID)
    )
    desk.library.learnt_from(more.id, version_id=child.id)
    choice = desk.choose(version_id=child.id)
    assert (choice.rows_total, choice.rows_new) == (112, 0)


def test_a_row_that_is_a_test_case_by_now_is_left_out(desk: Desk) -> None:
    row = desk.library.datasets.rows[CHAT_VERSION_ID][0]
    question = row.messages[0].content or ""
    case = TestCase(case_id="case", question=question)
    desk.library.datasets.check_overlap(SAMPLE_LINE_ID, [case], test_set_id="tests")
    rows = desk.rows(desk.choose(), 100)
    assert len(rows) == 109
    assert question not in [it.messages[0].content for it in rows]


def test_changes_are_seen_without_reading_a_row(desk: Desk) -> None:
    live = desk.registry.get(LIVE_VERSION_ID)
    assert desk.data.documents_behind(live) == {}
    desk.library.change(3, p4="The limit is 40 days now.")
    desk.library.delete(5)
    desk.library.datasets.rows.clear()
    assert desk.data.documents_behind(live) == {
        desk.library.id_of(3): "ready:2",
        desk.library.id_of(5): "deleted:1",
    }


def answer_of(row: NewRow) -> str:
    return row.messages[-1].content or ""
