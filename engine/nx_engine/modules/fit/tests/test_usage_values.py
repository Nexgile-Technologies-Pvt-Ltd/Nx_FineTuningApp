"""How numbers and dates in a file are read."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from nx_engine.contracts.fit import FitError
from nx_engine.modules.fit.usage.interpret import decide_mark, decide_order
from nx_engine.modules.fit.usage.values import (
    DateOrder,
    DecimalMark,
    UnreadableError,
    read_count,
    read_moment,
    read_number,
)

POINT, COMMA = DecimalMark.POINT, DecimalMark.COMMA


@pytest.mark.parametrize(
    ("text", "mark", "expected"),
    [
        ("1234.56", POINT, "1234.56"),
        ("1,234.56", POINT, "1234.56"),
        ("1.234,56", COMMA, "1234.56"),
        ("1234,56", COMMA, "1234.56"),
        ("12,34,567.50", POINT, "1234567.50"),  # groups as in India
        ("1 234,5", COMMA, "1234.5"),
        ("1\u202f234,5", COMMA, "1234.5"),
        ("1'234.50", POINT, "1234.50"),
        ("$1,234.50", POINT, "1234.50"),
        ("-$5.00", POINT, "-5.00"),
        ("(5.00)", POINT, "-5.00"),
        ("1.50 EUR", POINT, "1.50"),
        ("₹ 2,500", POINT, "2500"),
        (".5", POINT, "0.5"),
        ("1.2e-5", POINT, "0.000012"),
        (Decimal("0.0000001"), COMMA, "0.0000001"),
        (7, COMMA, "7"),
    ],
)
def test_numbers(text: object, mark: DecimalMark, expected: str) -> None:
    assert read_number(text, mark) == Decimal(expected)


@pytest.mark.parametrize("text", ["", "  ", "-", "n/a", None, "NULL"])
def test_an_empty_cell_is_unknown_and_not_zero(text: object) -> None:
    assert read_number(text, POINT) is None
    assert read_count(text, POINT) is None


@pytest.mark.parametrize(
    ("text", "mark", "code"),
    [
        ("12 apples", POINT, "number_not_understood"),
        ("1.234.567", POINT, "number_not_understood"),
        ("1,234,567", COMMA, "number_not_understood"),
        ("1,23,4", POINT, "number_not_understood"),
        ("1,234", None, "number_mark_open"),
        (True, POINT, "number_not_understood"),
        ("9e99", POINT, "number_not_understood"),
    ],
)
def test_a_number_that_is_not_clear_is_refused(
    text: object, mark: DecimalMark | None, code: str
) -> None:
    with pytest.raises(UnreadableError, match=code):
        read_number(text, mark)


def test_tokens_are_whole_and_not_negative() -> None:
    assert read_count("1,200", POINT) == 1200
    assert read_count("1200.0", POINT) == 1200
    with pytest.raises(UnreadableError, match="count_not_whole"):
        read_count("12.5", POINT)
    with pytest.raises(UnreadableError, match="count_negative"):
        read_count(-3, POINT)


@pytest.mark.parametrize(
    ("text", "day", "at"),
    [
        ("2026-12-01", date(2026, 12, 1), None),
        ("2026/12/1", date(2026, 12, 1), None),
        ("20261201", date(2026, 12, 1), None),
        ("2026-12", date(2026, 12, 1), None),
        ("1 Dec 2026", date(2026, 12, 1), None),
        ("Dec 1st, 2026", date(2026, 12, 1), None),
        ("31.12.2025", date(2025, 12, 31), None),
        ("12/31/25", date(2025, 12, 31), None),
        ("2026-12-01T23:30:00Z", date(2026, 12, 1), datetime(2026, 12, 1, 23, 30, tzinfo=UTC)),
        ("2026-12-01T23:30:00-05:00", date(2026, 12, 2), datetime(2026, 12, 2, 4, 30, tzinfo=UTC)),
        (
            "2026-12-01 23:30:00.123456+0530",
            date(2026, 12, 1),
            datetime(2026, 12, 1, 18, 0, tzinfo=UTC),
        ),
        ("Tue, 01 Dec 2026 10:00:00 GMT", date(2026, 12, 1), datetime(2026, 12, 1, 10, tzinfo=UTC)),
        ("12/31/2025 11:05 PM UTC", date(2025, 12, 31), datetime(2025, 12, 31, 23, 5, tzinfo=UTC)),
        (1796083200, date(2026, 12, 1), datetime(2026, 12, 1, tzinfo=UTC)),
        ("1796083200123", date(2026, 12, 1), datetime(2026, 12, 1, tzinfo=UTC)),
        (Decimal("1796083200.5"), date(2026, 12, 1), datetime(2026, 12, 1, tzinfo=UTC)),
    ],
)
def test_dates_in_many_formats(text: object, day: date, at: datetime | None) -> None:
    moment = read_moment(text, None, "UTC")
    assert (moment.day, moment.at, moment.zone_assumed) == (day, at, False)


def test_a_time_without_a_zone_uses_the_chosen_one() -> None:
    moment = read_moment("2026-12-02 02:30", None, "Asia/Kolkata")
    assert moment.at == datetime(2026, 12, 1, 21, 0, tzinfo=UTC)
    assert moment.day == date(2026, 12, 1)
    assert moment.zone_assumed


def test_the_order_of_day_and_month_is_never_guessed() -> None:
    with pytest.raises(UnreadableError, match="date_order_open"):
        read_moment("03/04/2026", None, "UTC")
    assert read_moment("03/04/2026", DateOrder.DAY_FIRST, "UTC").day == date(2026, 4, 3)
    assert read_moment("03/04/2026", DateOrder.MONTH_FIRST, "UTC").day == date(2026, 3, 4)
    assert read_moment("04/04/2026", None, "UTC").day == date(2026, 4, 4)
    with pytest.raises(UnreadableError, match="date_not_understood"):
        read_moment("13/04/2026", DateOrder.MONTH_FIRST, "UTC")


@pytest.mark.parametrize(
    "text", ["yesterday", "2026-13-01", "2026-12-01 25:00", "123", "31.02.2026"]
)
def test_a_date_that_cannot_be_read(text: str) -> None:
    with pytest.raises(UnreadableError, match="date_not_understood"):
        read_moment(text, None, "UTC")


def test_an_old_date_and_an_unknown_zone() -> None:
    with pytest.raises(UnreadableError, match="date_out_of_range"):
        read_moment("1999-01-01", None, "UTC")
    with pytest.raises(FitError, match="Mars/Base"):
        read_moment("2026-12-01 10:00", None, "Mars/Base")


def test_the_sample_shows_the_decimal_mark() -> None:
    assert decide_mark(["1.000"], ["12,5"]).choice is COMMA
    assert decide_mark(["1,000"], ["12.5"]).choice is POINT
    # A token count is whole, so 1,000 can only be one thousand.
    assert decide_mark(["1,000"], []).choice is POINT
    unclear = decide_mark([], ["1,234", "2,345"])
    assert (unclear.choice, unclear.ask, unclear.examples) == (None, True, ("1,234", "2,345"))
    mixed = decide_mark([], ["1.234,5", "1,234.5"])
    assert (mixed.choice, mixed.ask, mixed.mixed) == (None, True, True)
    assert decide_mark([12, "15"], ["7", ""]).ask is False


def test_the_sample_shows_the_order_of_the_date() -> None:
    assert decide_order(["03/04/2026", "25/04/2026"]).choice is DateOrder.DAY_FIRST
    assert decide_order(["03/04/2026", "04/25/2026"]).choice is DateOrder.MONTH_FIRST
    assert decide_order(["03/04/2026"]).ask
    assert decide_order(["25/04/2026", "04/25/2026"]).mixed
    assert not decide_order(["2026-04-03", 1796083200]).ask
