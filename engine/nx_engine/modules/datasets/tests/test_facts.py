"""The rules for numbers, dates and names. No model is needed."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st
from nx_engine.modules.datasets.facts import (
    FactKind,
    FactState,
    check_facts,
    dates,
    number_value,
    numbers,
    plain,
)

PASSAGE = (
    "A branch may approve a water damage claim of up to 5,000 euros. A larger claim goes to the "
    "regional office within 14 days of 1 March 2026. The excess is 250 euros. Ask Kim Weber."
)


@pytest.mark.parametrize(
    ("written", "value"),
    [
        ("5,000", "5000"),
        ("5.000", "5000"),
        ("5'000", "5000"),
        ("5\u202f000", "5000"),
        ("1.000.000", "1000000"),
        ("1,00,000", "100000"),
        ("5,000.50", "5000.50"),
        ("5.000,50", "5000.50"),
        ("3,5", "3.5"),
        ("0.125", "0.125"),
    ],
)
def test_the_same_number_in_many_spellings(written: str, value: str) -> None:
    assert number_value(written) == Decimal(value)


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("twenty-five days", ["25"]),
        ("three hundred and ten euros", ["310"]),
        ("fünfundzwanzig Tage und zwei Tausend Euro", ["25", "2000"]),
        ("quinze jours, doce meses", ["15", "12"]),
        ("1.5 million euros, 5k and 3 Mio.", ["1500000", "5000", "3000000"]),
        ("5 lakh rupees", ["500000"]),
        ("٢٥ يوما", ["25"]),
        ("1. Open the form.\n2. Send it.", []),
        ("no number at all", []),
    ],
)
def test_numbers_in_words_and_other_scripts(text: str, values: list[str]) -> None:
    assert [n.value for n in numbers(plain(text))] == [Decimal(v) for v in values]


@pytest.mark.parametrize(
    "written",
    [
        "2026-12-25",
        "25.12.2026",
        "25/12/2026",
        "12/25/2026",
        "25 December 2026",
        "December 25, 2026",
        "25. Dezember 2026",
        "25 décembre 2026",
        "25 de diciembre de 2026",
        "2026年12月25日",
    ],
)
def test_the_same_date_in_many_spellings(written: str) -> None:
    ((_, _, _, days),) = dates(f"It ends on {written}.")
    assert days == ((2026, 12, 25),)
    assert check_facts("", f"It ends on {written}.", ["It ends on 2026-12-25."]) == ()


@pytest.mark.parametrize(
    "answer",
    [
        "Up to 5,000 euros.",
        "Up to €5000, less the excess of 250.",
        "Within fourteen days.",
        "The Regional Office decides.",
        "It starts on 2026-03-01.",
        "It starts in March 2026.",
        "Ask Weber.",
        "One of the branches decides.",
    ],
)
def test_what_the_passage_says_is_not_flagged(answer: str) -> None:
    assert check_facts("What about it?", answer, [PASSAGE]) == ()


@pytest.mark.parametrize(
    ("answer", "kind", "state", "how"),
    [
        ("Up to 6,000 euros.", FactKind.NUMBER, FactState.MISSING, None),
        ("Your 7,000 euros are too much.", FactKind.NUMBER, FactState.IN_QUESTION, None),
        ("You get 4,750 euros.", FactKind.NUMBER, FactState.CALCULATED, "5000 − 250"),
        ("Within 2 weeks.", FactKind.NUMBER, FactState.CALCULATED, "14 / 7"),
        ("Until 15 March 2026.", FactKind.DATE, FactState.CALCULATED, "14 days after 2026-03-01"),
        ("Until 16 March 2026.", FactKind.DATE, FactState.MISSING, None),
        ("Write to Alex Smith.", FactKind.NAME, FactState.MISSING, None),
        ("Use form A17.", FactKind.NUMBER, FactState.MISSING, None),
        ("See section 3.2.1.", FactKind.NUMBER, FactState.MISSING, None),
    ],
)
def test_what_no_passage_says_is_flagged(
    answer: str, kind: FactKind, state: FactState, how: str | None
) -> None:
    (finding,) = check_facts("What about my claim of 7,000 euros?", answer, [PASSAGE])
    assert (finding.kind, finding.state, finding.how) == (kind, state, how)


def test_two_passages_count_together() -> None:
    answer = "Up to 5,000 euros within 14 days."
    first, second = "The limit is 5,000 euros.", "It takes 14 days."
    assert check_facts("", answer, [first, second]) == ()
    assert [f.text for f in check_facts("", answer, [first])] == ["14"]


def test_german_nouns_are_no_names() -> None:
    passage = (
        "Jeder Mitarbeiter hat 28 Tage Urlaub im Jahr. Höchstens fünf Tage können in das nächste "
        "Jahr übertragen werden, wenn die Leitung der Abteilung den Antrag im Januar genehmigt."
    )
    assert check_facts("", "Die Leitung genehmigt den Wunsch im Januar.", [passage]) == ()


def test_a_short_form_of_words_in_the_passage_is_no_new_name() -> None:
    passage = "The General Data Protection Regulation applies."
    assert check_facts("", "Here the GDPR applies.", [passage]) == ()
    assert [f.text for f in check_facts("", "Here the HIPAA applies.", [passage])] == ["HIPAA"]


FORMS = ("{:d}", "{:,d}", "{:d} euros", "about {:,d} days")


@given(
    st.lists(st.integers(2, 2_000_000), min_size=1, max_size=6),
    st.integers(2, 2_000_000),
    st.sampled_from(FORMS),
    st.sampled_from(FORMS),
)
def test_a_number_that_is_not_in_the_passage_is_always_flagged(
    known: list[int], wanted: int, form: str, other: str
) -> None:
    passage = "It says: " + "; ".join(form.format(n) for n in known) + "."
    found = check_facts("How much?", f"It is {other.format(wanted)}.", [passage])
    assert bool(found) == (wanted not in known)


DATE_FORMS = ("%Y-%m-%d", "%d.%m.%Y", "%d %B %Y", "%B %d, %Y")
DAYS = st.dates(date(1950, 1, 1), date(2090, 12, 31))


@given(
    st.lists(DAYS, min_size=1, max_size=4),
    DAYS,
    st.sampled_from(DATE_FORMS),
    st.sampled_from(DATE_FORMS),
)
def test_a_date_that_is_not_in_the_passage_is_always_flagged(
    known: list[date], wanted: date, form: str, other: str
) -> None:
    passage = "It says: " + "; ".join(d.strftime(form) for d in known) + "."
    found = check_facts("When?", f"It is on {wanted.strftime(other)}.", [passage])
    assert bool(found) == (wanted not in known)
