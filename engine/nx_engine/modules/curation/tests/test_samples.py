"""The sample check: choose, mark by hand, measure."""

from __future__ import annotations

import random

import pytest

from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.core.types import PageRequest
from nx_engine.modules.curation.privacy.measure import Mark
from nx_engine.modules.curation.privacy.rules import PrivacyRules, WordList
from nx_engine.modules.curation.samples import PART_LENGTH, Samples
from nx_engine.modules.curation.service import CurationService

from .conftest import PROJECT, AddDocument

LETTER = "Dear Ms Mara Beispiel, please write to mara.beispiel@example.com about it."


def mark(text: str, value: str, type: str) -> Mark:
    start = text.index(value)
    return Mark(start, start + len(value), type)


@pytest.fixture
def samples(service: CurationService) -> Samples:
    service.samples._random = random.Random(1)
    return service.samples


def test_chooses_documents_by_chance_and_each_one_once(samples: Samples, add: AddDocument) -> None:
    for number in range(6):
        add(f"{number}.pdf", LETTER)
    first = samples.draw(PROJECT, 4)
    rest = samples.draw(PROJECT, 4)
    assert len(first) == 4
    assert len(rest) == 2
    assert len({row.document_id for row in (*first, *rest)}) == 6
    with pytest.raises(ConflictError, match="no document left"):
        samples.draw(PROJECT, 1)
    assert len(samples.list(PROJECT, PageRequest()).items) == 6


def test_a_long_document_gives_a_part_of_whole_passages(samples: Samples, add: AddDocument) -> None:
    paragraphs = [f"Paragraph {n} says that a claim needs a form and a date." for n in range(400)]
    add("Long.pdf", *paragraphs)
    [row] = samples.draw(PROJECT, 1)
    text = samples.view(row.id).text
    assert 0 < len(text) <= PART_LENGTH
    assert text.startswith("Paragraph ")
    assert text.endswith("a date.")


def test_measures_against_the_marks(samples: Samples, add: AddDocument) -> None:
    add("A.pdf", LETTER, "Case Zephyr stays secret, and so does the word Kiosk.")
    [row] = samples.draw(PROJECT, 1)
    with pytest.raises(ConflictError, match="nothing can be measured"):
        samples.measure(PROJECT)

    text = samples.view(row.id).text
    marks = [
        mark(text, "Mara Beispiel", "person"),
        mark(text, "mara.beispiel@example.com", "email"),
        mark(text, "Zephyr", "person"),
    ]
    samples.save_marks(row.id, marks, finished=False)
    with pytest.raises(ConflictError):  # not finished, so it does not count
        samples.measure(PROJECT)
    samples.save_marks(row.id, marks, finished=True)

    report = samples.measure(PROJECT).report
    results = {r["type"]: r for r in report["results"] if r["language"] is None}
    assert (results["email"]["marked"], results["email"]["found"]) == (1, 1)
    assert (results["person"]["marked"], results["person"]["found"]) == (2, 1)
    assert results["phone"]["marked"] == 0
    [missed] = report["misses"]
    assert text[missed[1] : missed[2]] == "Zephyr"
    assert "Zephyr" not in repr(report)
    latest = samples.latest(PROJECT)
    assert latest is not None
    assert latest.report == report


def test_finds_outside_the_part_do_not_count(samples: Samples, add: AddDocument) -> None:
    filler = [f"Paragraph {n} says that a claim needs a form and a date." for n in range(200)]
    add("Long.pdf", LETTER, *filler, LETTER)
    [row] = samples.draw(PROJECT, 1)
    view = samples.view(row.id)
    assert "Beispiel" not in view.text  # with this start of the random numbers
    samples.save_marks(row.id, [], finished=True)
    report = samples.measure(PROJECT).report
    assert report["false_hits"] == []
    assert all(r["marked"] == 0 for r in report["results"])


def test_refuses_marks_that_make_no_sense(samples: Samples, add: AddDocument) -> None:
    add("A.pdf", LETTER)
    [row] = samples.draw(PROJECT, 1)
    for marks in (
        [Mark(0, 5, "person"), Mark(4, 9, "person")],
        [Mark(0, 5000, "person")],
        [Mark(0, 5, "custom:unknown")],
    ):
        with pytest.raises(InvalidError):
            samples.save_marks(row.id, marks, finished=True)


def test_marks_can_use_types_of_the_customer(
    service: CurationService, samples: Samples, add: AddDocument
) -> None:
    rules = PrivacyRules(word_lists=(WordList("project", ("Nordwind",)),))
    service.screening.save_rules(PROJECT, rules, 0)
    add("A.pdf", "Project Nordwind starts in May.")
    [row] = samples.draw(PROJECT, 1)
    text = samples.view(row.id).text
    samples.save_marks(row.id, [mark(text, "Nordwind", "custom:project")], finished=True)
    results = {r["type"]: r for r in samples.measure(PROJECT).report["results"]}
    assert results["custom:project"]["found"] == 1


def test_a_removed_sample_is_gone(samples: Samples, add: AddDocument) -> None:
    add("A.pdf", LETTER)
    [row] = samples.draw(PROJECT, 1)
    samples.remove(row.id)
    with pytest.raises(NotFoundError):
        samples.view(row.id)
