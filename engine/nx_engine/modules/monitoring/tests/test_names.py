"""The spellings of a name. All names here are made up."""

from __future__ import annotations

import time

import pytest

from nx_engine.modules.monitoring.names import (
    NameSearch,
    SpellingBook,
    SpellingKind,
    alike,
    pattern,
)

K = SpellingKind


def found(text: str, *names: str) -> list[tuple[str, SpellingKind]]:
    return [(it.text, it.kind) for it in NameSearch(names).places(text)]


@pytest.mark.parametrize(
    ("text", "spelling", "kind"),
    [
        ("The claim of Anna Müller was paid.", "Anna Müller", K.SAME),
        ("ANNA MÜLLER signed it.", "ANNA MÜLLER", K.SAME),
        ("Müller, Anna: open", "Müller, Anna", K.ORDER),
        ("Name: Müller Anna", "Müller Anna", K.ORDER),
        ("Anna Mueller called.", "Anna Mueller", K.SIMILAR),
        ("Anna Muller called.", "Anna Muller", K.SIMILAR),
        ("Anna Mülller called.", "Anna Mülller", K.SIMILAR),
        ("Ana Müller called.", "Ana Müller", K.ALONE),
        ("Anna M. Müller called.", "Anna M. Müller", K.SIMILAR),
        ("Signed by A. Müller.", "A. Müller", K.INITIAL),
        ("Dear Ms Müller, thank you.", "Müller", K.ALONE),
        ("Dear Anna\nMüller", "Anna Müller", K.SAME),
        ("Write to anna.mueller@example.com today.", "anna.mueller@example.com", K.MAIL),
        ("Write to a_muller@example.com today.", "a_muller@example.com", K.MAIL),
    ],
)
def test_each_way_to_write_the_name_is_found(text: str, spelling: str, kind: SpellingKind) -> None:
    [(there, what)] = found(text, "Anna Müller")
    if spelling == "Ana Müller":  # three letters are too few to call it a mistake
        spelling = "Müller"
    assert (there, what) == (spelling, kind)


def test_other_people_are_not_taken_for_this_one() -> None:
    assert found("Peter Mahler and Anna Maier met.", "Anna Müller") == []
    assert found("Müllerstraße 5", "Anna Müller") == []
    assert found("peter.mueller@example.com", "Anna Müller") == []
    # A family name alone can be somebody else, so it is only suggested, as what it is.
    assert found("Peter Müller called.", "Anna Müller") == [("Müller", K.ALONE)]
    assert found("Müllers Antrag", "Anna Müller") == [("Müllers", K.ALONE)]


def test_names_with_several_words_and_other_names_of_the_person() -> None:
    text = "Jan van der Berg, once Jan Smit, and Berg alone. Customer 4711-22."
    assert found(text, "Jan van der Berg", "Jan Smit", "4711-22") == [
        ("Jan van der Berg", K.SAME),
        ("Jan Smit", K.SAME),
        ("4711-22", K.SAME),
    ]


def test_the_book_counts_and_shows_one_place() -> None:
    book = SpellingBook(NameSearch(["Anna Müller"]))
    assert book.in_document("d1", "Anna Müller and Anna Müller. " + "word " * 40)
    assert book.in_document("d2", "Letter to Anna Müller")
    assert not book.in_document("d3", "Nobody is here.")
    assert book.in_row("Who is Anna Müller? Anna Müller is a customer.")
    assert book.in_case("What did Müller buy?")
    first, second = book.spellings()
    assert (first.text, first.count, first.documents) == ("Anna Müller", 5, ("d1", "d2"))
    assert (first.in_rows, first.in_cases) == (1, 0)
    assert first.example.startswith("Anna Müller and Anna")
    assert first.example.endswith("…")
    assert (second.text, second.kind, second.in_cases) == ("Müller", K.ALONE, 1)


def test_a_confirmed_spelling_is_found_as_whole_words() -> None:
    confirmed = pattern(["Anna Müller", "Müller, Anna"])
    assert confirmed.search("to anna \n müller.")
    assert confirmed.search("Müller, Anna")
    assert not confirmed.search("Joanna Müller")
    assert not confirmed.search("Anna Müllerin")


@pytest.mark.parametrize(
    ("one", "other", "is_alike"),
    [
        ("Straße", "Strasse", True),
        ("René", "Rene", True),
        ("Schmidt", "Schmitd", True),
        ("Schmidt", "Schmid", True),
        ("Schmidt", "Schmitz", False),
        ("Lee", "Lea", False),
        ("Maier", "Baier", False),
    ],
)
def test_words_that_are_alike(one: str, other: str, is_alike: bool) -> None:
    assert alike(one, other) is is_alike


def test_a_long_text_is_read_quickly() -> None:
    text = ("The insured person sends the claim to the office in Munich. " * 40 + "\n") * 500
    start = time.perf_counter()
    assert found(text + "Anna Müller", "Anna Müller") == [("Anna Müller", K.SAME)]
    assert time.perf_counter() - start < 2
