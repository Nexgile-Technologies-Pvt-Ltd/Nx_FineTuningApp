"""Read numbers and dates as people and programs write them.

Nothing is guessed in silence. A text that can mean two things is reported as such, and the user
decides before the import (``mapping.py``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from functools import lru_cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from nx_engine.contracts.fit import FitError


class DecimalMark(StrEnum):
    POINT = "point"  # 1,234.56
    COMMA = "comma"  # 1.234,56


class DateOrder(StrEnum):
    DAY_FIRST = "day_first"  # 31/12/2026
    MONTH_FIRST = "month_first"  # 12/31/2026


class UnreadableError(ValueError):
    """A cell that cannot be read. ``code`` is one of the reasons in ``interpret.REASONS``."""


# --------------------------------------------------------------------------- numbers

_MISSING = frozenset({"", "-", "–", "—", "n/a", "na", "null", "none", "nan"})
_AROUND = re.compile(r"^(?:[A-Z]{3}\s?)?[$€£¥₹]?\s?|\s?[$€£¥₹]?(?:\s?[A-Z]{3})?$")
_BLANKS = str.maketrans("", "", " \u00a0\u202f\u2009'’")
_SIGN = r"(?P<sign>[-+]?)"
#: Groups of three digits, or of two as in India: 12,34,567
_PATTERNS = {
    DecimalMark.POINT: re.compile(
        _SIGN
        + r"(?P<whole>\d+|\d{1,3}(?:,\d{2,3})*,\d{3})?(?:\.(?P<rest>\d*))?(?P<power>[eE][-+]?\d+)?"
    ),
    DecimalMark.COMMA: re.compile(
        _SIGN + r"(?P<whole>\d+|\d{1,3}(?:\.\d{3})+)?(?:,(?P<rest>\d*))?(?P<power>[eE][-+]?\d+)?"
    ),
}


def is_missing(value: object) -> bool:
    return value is None or (isinstance(value, str) and value.strip().lower() in _MISSING)


def readings(text: str) -> dict[DecimalMark, Decimal]:
    """Every way to read this number, such as 1.234 as "one and a bit" or as "1,234"."""
    found: dict[DecimalMark, Decimal] = {}
    bare = text.strip()
    negative = bare.startswith("(") and bare.endswith(")")  # how accountants write a credit
    if negative:
        bare = bare[1:-1]
    minus = bare.startswith("-")
    bare = _AROUND.sub("", bare.removeprefix("-")).translate(_BLANKS)
    if minus:
        bare = f"-{bare}"
    for mark, pattern in _PATTERNS.items():
        match = pattern.fullmatch(bare)
        if match is None or not (match["whole"] or match["rest"]):
            continue
        whole = re.sub(r"[.,]", "", match["whole"] or "0")
        value = Decimal(f"{match['sign']}{whole}.{match['rest'] or '0'}{match['power'] or ''}")
        found[mark] = -value if negative else value
    return found


def read_number(value: object, mark: DecimalMark | None) -> Decimal | None:
    """The number, or None when the cell is empty. Without a mark, 1,234 is refused as unclear."""
    if is_missing(value):
        return None
    if isinstance(value, bool):
        raise UnreadableError("number_not_understood")
    if isinstance(value, (int, Decimal)):
        number = Decimal(value)
    else:
        number = _number_from_text(str(value), mark)
    if not number.is_finite() or number.adjusted() > 17:
        raise UnreadableError("number_not_understood")
    return number


@lru_cache(maxsize=50_000)
def _number_from_text(text: str, mark: DecimalMark | None) -> Decimal:
    try:
        found = readings(text)
    except InvalidOperation:
        found = {}
    if mark is None and len(set(found.values())) > 1:
        raise UnreadableError("number_mark_open")
    value = found.get(mark) if mark else next(iter(found.values()), None)
    if value is None:
        raise UnreadableError("number_not_understood")
    return value


def read_count(value: object, mark: DecimalMark | None) -> int | None:
    """A number of tokens or requests: whole, and not below zero."""
    if type(value) is int:  # by far the most frequent case in JSONL
        number: Decimal | int = value
    else:
        found = read_number(value, mark)
        if found is None:
            return None
        if found != found.to_integral_value():
            raise UnreadableError("count_not_whole")
        number = found
    if number < 0:
        raise UnreadableError("count_negative")
    if number > 10**15:
        raise UnreadableError("number_not_understood")
    return int(number)


# --------------------------------------------------------------------------- dates


@dataclass(frozen=True, slots=True)
class Moment:
    """What a date in the file means."""

    day: date
    """The day in UTC, on which it counts."""
    at: datetime | None
    """The time in UTC. None when the file gives a day only."""
    zone_assumed: bool = False
    """True when the text has a time without a zone, so the zone of the import was used."""


_CLOCK = (
    r"(?:[T,\s]+(?P<hour>\d{1,2}):(?P<minute>\d{2})(?::(?P<second>\d{2})(?:[.,](?P<part>\d+))?)?"
    r"\s*(?P<half>[AaPp]\.?[Mm]\.?)?\s*(?P<zone>Z|UTC|GMT|[-+]\d{2}(?::?\d{2})?)?)?"
)
_YEAR_FIRST = re.compile(r"(?P<year>\d{4})([-/.])(?P<month>\d{1,2})\2(?P<day>\d{1,2})" + _CLOCK)
_NUMBERS = re.compile(r"(?P<one>\d{1,2})([-/.])(?P<two>\d{1,2})\2(?P<year>\d{4}|\d{2})" + _CLOCK)
_DAY_MONTH = re.compile(
    r"(?P<day>\d{1,2})[\s\-./]+(?P<name>[A-Za-z]{3,9})\.?[\s\-./,]+(?P<year>\d{4})" + _CLOCK
)
_MONTH_DAY = re.compile(
    r"(?P<name>[A-Za-z]{3,9})\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<year>\d{4})" + _CLOCK
)
_MONTH_ONLY = re.compile(r"(?P<year>\d{4})-(?P<month>\d{2})")
_WEEKDAY = re.compile(r"^(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+", re.IGNORECASE)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_FIRST_YEAR = 2015
_UNIX_DIGITS = {10: 1, 13: 10**3, 16: 10**6, 19: 10**9}


def day_and_month(text: str) -> tuple[int, int] | None:
    """The first two numbers of a date such as 03/04/2026, where the order is open."""
    match = _NUMBERS.fullmatch(text.strip())
    return (int(match["one"]), int(match["two"])) if match else None


def zone_named(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise FitError(
            "time_zone_unknown",
            f"The app does not know the time zone “{name}”.",
            "Choose one from the list, such as Asia/Kolkata or UTC.",
        ) from None


def read_moment(value: object, order: DateOrder | None, zone: str) -> Moment:
    """The day on which a line counts. Raises ``UnreadableError`` with the reason."""
    if is_missing(value):
        raise UnreadableError("no_date")
    if isinstance(value, bool):
        raise UnreadableError("date_not_understood")
    if isinstance(value, (int, Decimal)):
        value = format(value, "f") if isinstance(value, Decimal) else str(value)
    return _moment_from_text(str(value).strip(), order, zone)


@lru_cache(maxsize=100_000)
def _moment_from_text(text: str, order: DateOrder | None, zone: str) -> Moment:
    try:
        moment = _unix(text) or _calendar(text, order, zone)
    except (ValueError, OverflowError) as error:
        code = error.args[0] if isinstance(error, UnreadableError) else "date_not_understood"
        raise UnreadableError(code) from None
    if moment.day.year < _FIRST_YEAR:
        raise UnreadableError("date_out_of_range")
    return moment


def _unix(text: str) -> Moment | None:
    whole, _, rest = text.partition(".")
    if not whole.isdecimal() or (rest and not rest.isdecimal()):
        return None
    if len(whole) == 8 and not rest:  # 20261231
        return Moment(date(int(whole[:4]), int(whole[4:6]), int(whole[6:])), None)
    parts = _UNIX_DIGITS.get(len(whole))
    if parts is None:
        raise UnreadableError("date_not_understood")
    at = datetime.fromtimestamp(int(whole) // parts, UTC)
    return Moment(at.date(), at)


def _calendar(text: str, order: DateOrder | None, zone: str) -> Moment:
    text = _WEEKDAY.sub("", text)
    if match := _YEAR_FIRST.fullmatch(text):
        day = date(int(match["year"]), int(match["month"]), int(match["day"]))
    elif match := _NUMBERS.fullmatch(text):
        year = int(match["year"]) + (2000 if len(match["year"]) == 2 else 0)
        one, two = int(match["one"]), int(match["two"])
        if order is None and one != two and one <= 12 and two <= 12:
            raise UnreadableError("date_order_open")
        month_first = order is DateOrder.MONTH_FIRST or (order is None and two > 12)
        day = date(year, *((one, two) if month_first else (two, one)))
    elif match := _DAY_MONTH.fullmatch(text) or _MONTH_DAY.fullmatch(text):
        month = _MONTHS.index(match["name"][:3].lower()) + 1
        day = date(int(match["year"]), month, int(match["day"]))
    elif match := _MONTH_ONLY.fullmatch(text):
        return Moment(date(int(match["year"]), int(match["month"]), 1), None)
    else:
        raise UnreadableError("date_not_understood")
    return _with_clock(day, match, zone)


def _with_clock(day: date, match: re.Match[str], zone: str) -> Moment:
    if match["hour"] is None:
        return Moment(day, None)
    hour = int(match["hour"])
    if match["half"]:
        if not 1 <= hour <= 12:
            raise UnreadableError("date_not_understood")
        hour = hour % 12 + (12 if match["half"][0] in "pP" else 0)
    written = match["zone"]
    local = datetime(
        day.year,
        day.month,
        day.day,
        hour,
        int(match["minute"]),
        int(match["second"] or 0),
        tzinfo=_offset(written) if written else zone_named(zone),
    )
    at = local.astimezone(UTC)
    return Moment(at.date(), at, zone_assumed=not written)


def _offset(text: str) -> timezone:
    if text in ("Z", "UTC", "GMT"):
        return UTC
    digits = text[1:].replace(":", "").ljust(4, "0")
    distance = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return timezone(-distance if text[0] == "-" else distance)
