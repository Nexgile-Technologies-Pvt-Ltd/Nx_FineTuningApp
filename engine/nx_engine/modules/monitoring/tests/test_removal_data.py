"""Everything that a document or a person touched is found, and nothing else."""

from __future__ import annotations

from dataclasses import replace

import pytest

from nx_engine.contracts.evaluation import Subject
from nx_engine.core.types import utc_now
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.modules.monitoring.names import SpellingKind
from nx_engine.modules.monitoring.ports import LiveTrace
from nx_engine.modules.monitoring.removal_data import Found, TouchedKind

from .estate import DANA, LETTER_LINES, PERSON, Estate


@pytest.fixture
def estate() -> Estate:
    return Estate()


def ids(found: Found, kind: TouchedKind) -> set[str]:
    return {it.id for it in found.of(kind)}


def test_a_document_leads_to_every_dataset_and_version_and_to_no_other(estate: Estate) -> None:
    found = estate.data.find(estate.subject(estate.letter))
    assert ids(found, TouchedKind.DOCUMENT) == {estate.letter.id}
    assert ids(found, TouchedKind.DATASET) == {
        estate.claims_1.id,
        estate.claims_2.id,
        estate.notes.id,
        estate.answers.id,
    }
    assert ids(found, TouchedKind.VERSION) == {
        it.id for it in (estate.v1, estate.v2, estate.v3, estate.v5, estate.s1, estate.s2)
    }
    assert [it.what for it in found.notes] == ["Test results"]


def test_stored_requests_can_quote_a_document(estate: Estate) -> None:
    estate.traces.add(
        LiveTrace(id="t-1", at=utc_now(), task=None, version_id=None, messages=(), answer="Sample")
    )
    notes = {it.what: it.why for it in estate.data.find(estate.subject(estate.letter)).notes}
    assert notes["Captured requests"].startswith("1 request of daily use and the answers were not")


def test_each_thing_says_why_it_is_in_the_list(estate: Estate) -> None:
    found = estate.data.find(estate.subject(estate.letter))
    why = {it.id: it.why for it in found.items}
    assert why[estate.letter.id] == "It was withdrawn."
    assert why[estate.claims_1.id] == "2 rows made from the documents."
    assert why[estate.answers.id] == "1 row written by an affected model."
    assert why[estate.v1.id] == "It was trained on “Claims”, version 1."
    assert why[estate.v3.id] == "It went on from v1."
    assert why[estate.v5.id] == "It was trained on Old notes 1. That was deleted before."
    assert why[estate.s1.id] == "It learned from an affected model, with “Answers”, version 1."
    assert why[estate.s2.id] == "It went on from v1."  # each model line counts from 1
    [dataset] = [it for it in found.items if it.id == estate.claims_1.id]
    assert (dataset.count, dataset.total, dataset.is_gone) == (2, 3, False)
    [gone] = [it for it in found.items if it.id == estate.notes.id]
    assert gone.is_gone


def test_what_answers_users_is_marked(estate: Estate) -> None:
    found = estate.data.find(estate.subject(estate.letter))
    busy = {it.id for it in found.of(TouchedKind.VERSION) if it.is_in_service}
    assert busy == {estate.v1.id, estate.v2.id, estate.s1.id}


def test_test_cases_are_counted_and_blind_ones_not_shown(estate: Estate) -> None:
    [tests] = estate.data.find(estate.subject(estate.letter)).of(TouchedKind.TEST_SET)
    assert (tests.count, tests.blind, tests.keys) == (1, 1, ("case-0", "case-1"))
    assert tests.why == "1 case made from the documents, 1 blind case made from the documents."


def test_exports_by_people_are_listed(estate: Estate) -> None:
    run = estate.evaluation.run(CLAIMS_TEST_SET_ID, Subject.version(estate.v2.id))
    for id in (run.id, "a-deleted-run"):
        estate.security.audit.record(
            "evaluation.run_exported",
            "evaluation_run",
            id,
            project_id=estate.letter.project_id,
            actor=DANA,
        )
    copies = estate.data.find(estate.subject(estate.letter)).of(TouchedKind.COPY)
    assert {(it.name, it.why) for it in copies} == {
        ("“Claims”, version 1", "Rows of a dataset. Sample Dana exported it."),
        (
            f"{estate.projects.get_line(estate.v2.line_id).name}, v2",
            "A model with everything that belongs to it. Sample Dana exported it.",
        ),
        (
            estate.evaluation.get_test_set(CLAIMS_TEST_SET_ID).name,
            "The cases, answers and results of a test. Sample Dana exported it.",
        ),
    }
    assert all(it.since for it in copies)


def test_a_hold_is_shown_with_its_words(estate: Estate) -> None:
    estate.security.retention.holds[estate.letter.id] = estate.letter.project_id
    found = estate.data.find(estate.subject(estate.letter))
    held = {it.id: it.held for it in found.items if it.held}
    assert held == {estate.letter.id: "A legal hold protects this, so nobody can delete it."}


def test_a_document_that_nobody_used_touches_only_itself(estate: Estate) -> None:
    alone = estate.document("Nobody read this.pdf", ["Sample text."])
    found = estate.data.find(estate.subject(alone))
    assert [it.id for it in found.items] == [alone.id]


def test_a_document_that_is_gone_already_still_shows_what_it_touched(estate: Estate) -> None:
    estate.sources.drop_original(estate.letter.id, reason="It was withdrawn.")
    found = estate.data.find(estate.subject(estate.letter))
    [document] = found.of(TouchedKind.DOCUMENT)
    assert document.is_gone
    assert estate.v2.id in ids(found, TouchedKind.VERSION)


def test_a_person_is_found_under_every_spelling_with_its_place(estate: Estate) -> None:
    book = estate.data.look_for(estate.letter.project_id, [PERSON])
    there = {it.text: it for it in book.spellings()}
    assert set(there) == {"Anna Müller", "Müller, Anna", "A. Müller", "Müller"}
    assert there["Anna Müller"].kind is SpellingKind.SAME
    assert there["Anna Müller"].documents == (estate.letter.id,)
    assert there["Anna Müller"].in_rows == 1
    assert there["Anna Müller"].example == LETTER_LINES[0] or "claim 4711" in (
        there["Anna Müller"].example
    )
    assert there["A. Müller"].documents == (estate.handbook.id,)
    assert there["Müller, Anna"].in_cases == 1


def test_a_confirmed_name_takes_its_rows_and_cases_too(estate: Estate) -> None:
    spellings = ("Anna Müller", "Müller, Anna")
    documents = estate.data.documents_with(estate.letter.project_id, spellings)
    assert [it.id for it in documents] == [estate.letter.id]
    found = estate.data.find(estate.subject(estate.letter, spellings=spellings))
    assert estate.typed.id in ids(found, TouchedKind.DATASET)
    assert estate.s4.id in ids(found, TouchedKind.VERSION)
    assert not {estate.rules.id} & ids(found, TouchedKind.DATASET)
    assert not {estate.v4.id, estate.s3.id} & ids(found, TouchedKind.VERSION)
    [tests] = found.of(TouchedKind.TEST_SET)
    assert tests.keys == ("case-0", "case-1", "case-3")
    blind = next(it for it in found.notes if it.what == "Blind test cases")
    assert "only for the spellings that somebody confirmed" in blind.why


def test_cases_of_earlier_versions_and_blind_ones_are_found_by_name(estate: Estate) -> None:
    sourced = estate.evaluation.sourced
    estate.evaluation.earlier["case-3"] = replace(sourced.pop("case-3"), in_use=False)
    sourced["case-1"] = replace(sourced["case-1"], question="What did Müller, Anna want?")
    sourced["case-2"] = replace(sourced["case-2"], question="Who is Müller, Annabell?")
    found = estate.data.find(estate.subject(spellings=("Müller, Anna",)))
    [tests] = found.of(TouchedKind.TEST_SET)
    assert tests.keys == ("case-1", "case-3"), "Annabell is somebody else"
    assert tests.why == (
        "1 case with the name in the text, "
        "1 blind case with the name, or with a longer word that begins with it."
    )
    texts, reason = estate.evaluation.looks[-1]
    assert texts == ("Müller, Anna",)
    assert "Müller" not in reason


def test_only_the_name_without_a_document(estate: Estate) -> None:
    found = estate.data.find(estate.subject(spellings=("Anna Müller",)))
    assert ids(found, TouchedKind.DATASET) == {estate.typed.id}
    assert ids(found, TouchedKind.VERSION) == {estate.s4.id}
    assert found.of(TouchedKind.DOCUMENT) == []


def test_exact_copies_at_another_place_are_known(estate: Estate) -> None:
    copy = estate.document("Copy of the letter.pdf", LETTER_LINES)
    estate.also_at(estate.letter, copy)
    found = estate.data.copies_of(estate.letter.project_id, [estate.letter.id])
    assert [it.id for it in found] == [copy.id]
    assert estate.data.copies_of(estate.letter.project_id, [estate.letter.id, copy.id]) == []
