"""What a document says about itself, and which version applies. Nothing here needs a workspace."""

from __future__ import annotations

from datetime import date

import pytest

from nx_engine.modules.curation.versions import reading, regions
from nx_engine.modules.curation.versions.order import (
    Judgement,
    Standing,
    Version,
    VersionQuestionKind,
    judge,
)
from nx_engine.modules.curation.versions.reading import DateProblem
from nx_engine.modules.curation.versions.regions import Cover

TODAY = date(2026, 12, 25)


def read(text: str, name: str = "Rules.pdf", language: str = "en") -> reading.Facts:
    return reading.read(name, "", "", text, language)


@pytest.mark.parametrize(
    ("text", "language", "day"),
    [
        ("Effective date: 2026-03-01", "en", date(2026, 3, 1)),
        ("Effective date | 2026-03-01 |", "en", date(2026, 3, 1)),
        ("Effective from 1 March 2026.", "en", date(2026, 3, 1)),
        ("Effective March 1st, 2026", "en", date(2026, 3, 1)),
        ("These rules came into force on 1 March 2026.", "en", date(2026, 3, 1)),
        ("Valid from 13/04/2026", "en", date(2026, 4, 13)),
        ("Valid from 04/13/2026", "en", date(2026, 4, 13)),
        ("Gültig ab 01.03.2026", "de", date(2026, 3, 1)),
        ("Sie tritt am 1. März 2026 in Kraft.", "de", date(2026, 3, 1)),
        ("En vigueur à compter du 1er mars 2026", "fr", date(2026, 3, 1)),
        ("Date d’effet : 03/04/2026", "fr", date(2026, 4, 3)),
        ("Vigente desde el 1 de marzo de 2026", "es", date(2026, 3, 1)),
        ("Entra en vigor el 3/4/2026", "es", date(2026, 4, 3)),
    ],
)
def test_a_date_of_effect_is_read_with_its_words(text: str, language: str, day: date) -> None:
    facts = read(text, language=language)
    assert (facts.effective_from, facts.date_problem) == (day, None)
    (quote,) = facts.date_quotes
    assert quote in text


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("Berlin, 1 March 2026. Dear colleagues,", DateProblem.MISSING),
        ("Last changed on 2026-03-01", DateProblem.MISSING),
        ("Valid from the date of signature.", DateProblem.MISSING),
        ("A cost-effective 2026 plan", DateProblem.MISSING),
        ("Effective from 03/04/2026", DateProblem.UNCLEAR),
        ("Effective March 2026", DateProblem.UNCLEAR),
        ("Effective from 1.3.26", DateProblem.UNCLEAR),
        ("Effective from 31 February 2026", DateProblem.UNCLEAR),
        ("Valid from 1 March 2026. For drivers valid from 1 May 2026.", DateProblem.SEVERAL),
    ],
)
def test_the_app_does_not_guess_a_date(text: str, problem: DateProblem) -> None:
    facts = read(text)
    assert (facts.effective_from, facts.date_problem) == (None, problem)


def test_a_date_in_the_middle_is_about_one_rule_and_not_about_the_document() -> None:
    filler = "Everybody wears a helmet. " * 200
    rule = "The new helmets are valid from 1 March 2026. "
    assert read(filler + rule + filler).date_problem is DateProblem.MISSING
    assert read(filler + rule).effective_from == date(2026, 3, 1)
    assert read(rule + filler).effective_from == date(2026, 3, 1)


@pytest.mark.parametrize(
    ("name", "text", "version"),
    [
        ("Rules v2.pdf", "", "2"),
        ("Rules_V2.10_final.docx", "", "2.10"),
        ("Regeln Fassung 3.pdf", "", "3"),
        ("Rules v2.pdf", "Version 1", "2"),
        ("Rules.pdf", "Version: 4.1", "4.1"),
        # A table with the history of a document says nothing about which one this is.
        ("Rules.pdf", "Version 1.0 first text\nVersion 2.0 new prices", None),
        ("Rules (2).pdf", "", None),
        ("Level 3 rules.pdf", "", None),
    ],
)
def test_a_version_number(name: str, text: str, version: str | None) -> None:
    assert read(text, name).version == version


def test_versions_compare_as_numbers() -> None:
    assert reading.order_of("2.10") > reading.order_of("2.9") > reading.order_of("2")
    assert reading.order_of("2.0") == reading.order_of("2")


@pytest.mark.parametrize(
    ("name", "text", "areas"),
    [
        ("Rules Germany.pdf", "", ["Germany"]),
        ("rules_united-kingdom_v2.pdf", "", ["United Kingdom"]),
        ("Rules.pdf", "Applies to all employees in Germany, Austria and Switzerland.", None),
        ("Rules.pdf", "Geltungsbereich: Deutschland, Österreich, Schweiz", None),
        ("Rules.pdf", "Scope: worldwide. Applies to trips to France.", []),
        ("Rules.pdf", "Applies worldwide except in France.", []),
        ("Rules.pdf", "The country manager in Germany decides.", []),
        # They can be the language of the text, and IT is a department.
        ("IT rules DE.pdf", "", []),
        ("Rules.pdf", "Applies to visitors from Northern Ireland.", []),
    ],
)
def test_an_area(name: str, text: str, areas: list[str] | None) -> None:
    expected = ["Germany", "Austria", "Switzerland"] if areas is None else areas
    assert regions.names(read(text, name).regions) == expected


def test_a_quote_holds_only_the_words_about_the_area() -> None:
    facts = read("Applies to Ms Erika Muster and her team in Germany and Austria")
    assert facts.region_quotes == ("Applies to: Germany, Austria",)


def test_areas_cover_each_other() -> None:
    def cover(new: list[str], old: list[str]) -> Cover:
        return regions.cover(regions.read(new), regions.read(old))

    assert cover(["EU"], ["Germany"]) is Cover.ALL
    assert cover(["germany", "Austria", "Schweiz"], ["DACH"]) is Cover.ALL
    assert cover(["Germany"], ["European Union"]) is Cover.PART
    assert cover(["Germany"], ["Everywhere"]) is Cover.PART
    assert cover(["Germany"], ["France"]) is Cover.NONE
    assert cover([], []) is Cover.ALL
    assert cover(["Germany"], []) is Cover.UNKNOWN
    assert cover(["Plant Cologne"], ["plant  cologne"]) is Cover.ALL
    assert cover(["Plant Cologne"], ["Germany"]) is Cover.UNKNOWN


@pytest.mark.parametrize(
    ("name", "folder", "key"),
    [
        ("Travel policy v1.pdf", "Old", "travel policy"),
        ("Travel_Policy_Germany_2024-01-01_final.docx", "New", "travel policy"),
        ("Travel policy valid from 2026-04-01.pdf", "", "travel policy"),
        # A draft replaces nothing, and one word needs the folder.
        ("Travel policy v3 draft.pdf", "", "travel policy draft"),
        ("Policy.pdf", "HR/2024", "hr / policy"),
        ("Policy.pdf", "IT", "it / policy"),
        ("2024-01-01.pdf", "", ""),
    ],
)
def test_what_a_name_is_about(name: str, folder: str, key: str) -> None:
    assert reading.key_of(name, folder) == key


def version(
    key: str,
    day: str | None = None,
    number: str | None = None,
    *areas: str,
    text: str | None = None,
    problem: DateProblem = DateProblem.MISSING,
) -> Version:
    return Version(
        key,
        date.fromisoformat(day) if day else None,
        None if day else problem,
        number,
        regions.read(areas),
        text=text or key,
    )


def test_the_next_version_takes_the_place_and_not_the_last_one() -> None:
    found = judge(
        [version("c", "2027-03-01"), version("a", "2024-01-01"), version("b", "2025-01-01")], TODAY
    )
    assert found["a"] == Judgement(Standing.REPLACED, "b", date(2025, 1, 1))
    assert found["b"] == Judgement(Standing.REPLACED_LATER, "c", date(2027, 3, 1))
    assert found["c"] == Judgement(Standing.STARTS_LATER)
    assert judge([version("a", "2024-01-01")], TODAY)["a"] == Judgement(Standing.IN_FORCE)


def test_on_its_first_day_the_new_version_applies() -> None:
    pair = [version("a", "2024-01-01"), version("b", "2027-03-01")]
    assert judge(pair, date(2027, 2, 28))["a"].standing is Standing.REPLACED_LATER
    assert judge(pair, date(2027, 3, 1))["a"].standing is Standing.REPLACED


def test_numbers_give_the_order_and_the_new_one_still_needs_a_date() -> None:
    found = judge([version("a", None, "1"), version("b", "2026-01-01", "2")], TODAY)
    assert found["a"] == Judgement(Standing.REPLACED, "b", date(2026, 1, 1))
    found = judge([version("a", "2024-01-01", "1"), version("b", None, "2")], TODAY)
    assert found["a"] == Judgement(Standing.IN_FORCE)
    assert found["b"] == Judgement(Standing.ASK, questions=(VersionQuestionKind.DATE_MISSING,))


def test_without_dates_and_numbers_there_is_only_a_question() -> None:
    found = judge([version("a"), version("b", problem=DateProblem.UNCLEAR)], TODAY)
    assert found["a"] == Judgement(Standing.ASK, questions=(VersionQuestionKind.DATE_MISSING,))
    assert found["b"] == Judgement(Standing.ASK, questions=(VersionQuestionKind.DATE_UNCLEAR,))


def test_a_contradiction_is_a_question() -> None:
    found = judge([version("a", "2024-01-01", "3"), version("b", "2026-01-01", "2")], TODAY)
    assert {item.questions for item in found.values()} == {(VersionQuestionKind.ORDER,)}
    found = judge([version("a", "2024-01-01"), version("b", "2024-01-01")], TODAY)
    assert {item.questions for item in found.values()} == {(VersionQuestionKind.SAME_DATE,)}
    # Two copies of one version contradict nobody.
    found = judge(
        [version("a", "2024-01-01", text="x"), version("b", "2024-01-01", text="x")], TODAY
    )
    assert {item.standing for item in found.values()} == {Standing.IN_FORCE}


def test_two_areas_both_stay() -> None:
    found = judge(
        [version("a", "2024-01-01", "1", "Germany"), version("b", "2026-01-01", "2", "France")],
        TODAY,
    )
    assert found["a"] == Judgement(Standing.IN_FORCE, elsewhere=("b",))
    assert found["b"] == Judgement(Standing.IN_FORCE, elsewhere=("a",))


def test_a_smaller_area_never_replaces_a_larger_one() -> None:
    old, part = version("a", "2024-01-01", "1", "EU"), version("b", "2026-01-01", "2", "Germany")
    assert judge([old, part], TODAY)["a"] == Judgement(Standing.IN_FORCE, partly_replaced_by=("b",))
    whole = version("c", "2026-06-01", "3", "Everywhere")
    found = judge([old, part, whole], TODAY)["a"]
    assert (found.successor_id, found.partly_replaced_by) == ("c", ("b",))


def test_an_area_that_only_one_names_is_a_question() -> None:
    found = judge([version("a", "2024-01-01", None, "Germany"), version("b", "2026-01-01")], TODAY)
    assert found["a"].questions == (VersionQuestionKind.AREA_MISSING,)
    found = judge(
        [version("a", "2024-01-01", None, "Germany"), version("b", "2026-01-01", None, "Plant 4")],
        TODAY,
    )
    assert found["a"].questions == (VersionQuestionKind.AREAS_NOT_COMPARED,)
