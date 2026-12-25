"""Find numbers, dates and names in an answer that its passages do not have (DAT-3).

These are simple rules that need no model. They compare values and not spellings, so
"5,000", "5.000" and "five thousand" are the same, and so are "2026-12-25" and
"25 December 2026". What the rules cannot read, they leave to the judge.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum


class FactKind(StrEnum):
    NUMBER = "number"
    DATE = "date"
    NAME = "name"


class FactState(StrEnum):
    """Where a fact of the answer comes from, when no passage has it."""

    MISSING = "missing"
    IN_QUESTION = "in_question"
    CALCULATED = "calculated"
    """It could be calculated from the numbers of the passage."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    kind: FactKind
    text: str
    state: FactState
    # How it could have been calculated, for example "14 / 7".
    how: str | None = None


# Words

_UNITS = {
    "en": "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen",
    "de": "null eins zwei drei vier fünf sechs sieben acht neun zehn elf zwölf dreizehn vierzehn "
    "fünfzehn sechzehn siebzehn achtzehn neunzehn",
    "fr": "zéro un deux trois quatre cinq six sept huit neuf dix onze douze treize quatorze "
    "quinze seize",
    # "once" is a word in English too, so 11 is left out in Spanish.
    "es": "cero uno dos tres cuatro cinco seis siete ocho nueve diez - doce trece catorce quince",
}
_TENS = {
    "en": "twenty thirty forty fifty sixty seventy eighty ninety",
    "de": "zwanzig dreißig vierzig fünfzig sechzig siebzig achtzig neunzig",
    "fr": "vingt trente quarante cinquante soixante",
    "es": "veinte treinta cuarenta cincuenta sesenta setenta ochenta noventa",
}


def _number_words() -> dict[str, int]:
    words: dict[str, int] = {}
    for line in _UNITS.values():
        words |= {word: value for value, word in enumerate(line.split()) if word != "-"}
    for line in _TENS.values():
        words |= {word: 20 + 10 * i for i, word in enumerate(line.split())}
    # German writes 25 as one word: "fünfundzwanzig".
    units = ["ein", *_UNITS["de"].split()[2:10]]
    for i, ten in enumerate(_TENS["de"].split()):
        words |= {f"{unit}und{ten}": 21 + 10 * i + u for u, unit in enumerate(units)}
    return words


NUMBER_WORDS = _number_words()
_TIMES = {
    100: "hundred hundert",
    1_000: "thousand tausend tsd k",
    100_000: "lakh lakhs",
    1_000_000: "million millions millionen mio millón millones",
    10_000_000: "crore crores",
    1_000_000_000: "billion bn milliarde milliarden mrd milliard milliards",
}
MULTIPLIERS = {word: times for times, words in _TIMES.items() for word in words.split()}

_MONTH_NAMES = (
    "january jan januar janvier enero",
    "february feb februar février febrero",
    "march mar märz mär mars marzo",
    "april apr avril abril",
    "may mai mayo",
    "june jun juni juin junio",
    "july jul juli juillet julio",
    "august aug août agosto",
    "september sep sept septembre septiembre",
    "october oct oktober okt octobre octubre",
    "november nov novembre noviembre",
    "december dec dezember dez décembre diciembre",
)
MONTHS = {word: i for i, names in enumerate(_MONTH_NAMES, start=1) for word in names.split()}
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))


def plain(text: str) -> str:
    """The same text with the digits 0 to 9, whatever script it uses."""
    return "".join(
        str(unicodedata.decimal(c)) if c.isdecimal() and not c.isascii() else c
        for c in unicodedata.normalize("NFC", text)
    )


# Dates

# Year, month and day. A part that is not given is None.
type Day = tuple[int | None, int | None, int | None]

_YEAR_FIRST = r"(?P<y{0}>\d{{4}})[-/.](?P<m{0}>\d{{1,2}})[-/.](?P<d{0}>\d{{1,2}})(?!\d)"
_DATES = re.compile(
    r"(?<![\w.,/-])(?:"
    + _YEAR_FIRST.format(1)
    + r"|(?P<a2>\d{1,2})(?P<sep>[./-])(?P<b2>\d{1,2})(?P=sep)(?P<y2>\d{4}|\d{2})(?!\d)"
    + rf"|(?P<d3>\d{{1,2}})(?:st|nd|rd|th|\.|º)?\s+(?:of\s+|de\s+)?(?P<m3>{_MONTH})\b\.?"
    + r"(?:,?\s+(?:de\s+)?(?P<y3>\d{4})\b)?"
    + rf"|(?P<m4>{_MONTH})\b\.?\s+(?P<d4>\d{{1,2}})(?:st|nd|rd|th)?\b(?!\s*[.,]?\d)(?:,?\s+(?P<y4>\d{{4}})\b)?"
    + rf"|(?P<m5>{_MONTH})\b\.?\s+(?:de\s+)?(?P<y5>\d{{4}})\b"
    + r"|(?P<y6>\d{4})\s*年\s*(?P<m6>\d{1,2})\s*月(?:\s*(?P<d6>\d{1,2})\s*日)?"
    + r")",
    re.IGNORECASE,
)


def _valid(y: int | None, m: int | None, d: int | None) -> bool:
    return (m is None or 1 <= m <= 12) and (d is None or 1 <= d <= 31) and (y is None or y > 0)


def _days(match: re.Match[str]) -> tuple[Day, ...]:
    """Every way to read a date. "03/04/2026" can be in March or in April."""
    part = match.groupdict()
    for i in "13456":
        if part.get(f"y{i}") is None and part.get(f"m{i}") is None:
            continue
        year, month, day = (part.get(f"{name}{i}") for name in "ymd")
        number = MONTHS.get((month or "").casefold()) or (month and int(month)) or None
        found = (year and int(year)) or None, number, (day and int(day)) or None
        return (found,) if _valid(*found) else ()
    a, b, year = int(part["a2"]), int(part["b2"]), int(part["y2"])
    year += 2000 if year < 100 else 0
    readings: list[Day] = [(year, b, a)]
    if part["sep"] != ".":
        readings.append((year, a, b))
    return tuple(r for r in readings if _valid(*r))


def dates(text: str) -> Iterator[tuple[str, int, int, tuple[Day, ...]]]:
    """Each date with its place and the ways to read it."""
    for match in _DATES.finditer(text):
        # "5 may be paid" is no date.
        if "may" in (match["m3"], match["m4"]) or not (days := _days(match)):
            continue
        yield match[0].rstrip(". "), match.start(), match.end(), days


def _covers(known: Day, asked: Day) -> bool:
    """Whether a date of the passage says everything that a date of the answer says."""
    return all(a is None or a == k for k, a in zip(known, asked, strict=True))


# Numbers

_NUMBERS = re.compile(
    r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d+)?(?![\d])"
    r"|\d+(?:[.,'’]\d+)*"
)
_WORDS = re.compile(r"[^\W\d_]+")
# A number at the start of a line that only counts the steps of a list.
_LIST_MARK = re.compile(r"^[ \t]*\(?\d{1,2}[.)](?=\s)", re.MULTILINE)
# Written directly in front of a number. Other letters there make a name, such as "A17".
_CURRENCIES = {"eur", "usd", "gbp", "chf", "inr", "rs", "jpy", "cny", "sek", "nok", "dkk", "pln"}


def number_value(written: str) -> Decimal | None:
    """The value, or None for something like a section number "3.2.1"."""
    text = re.sub(r"[ \u00a0\u202f'’]", "", written)
    marks = [c for c in text if c in ".,"]
    # In India, "1,00,000" is one lakh.
    if not marks or re.fullmatch(r"\d{1,2}(,\d{2})+,\d{3}", text):
        return Decimal(text.replace(",", ""))
    last = marks[-1]
    whole, _, rest = text.rpartition(last)
    groups = re.split(r"[.,]", whole)
    grouped = len(groups[0]) <= 3 and all(len(g) == 3 for g in groups[1:])
    if marks.count(last) == 1 and (len(marks) > 1 or len(rest) != 3 or groups == ["0"]):
        # The last mark is the decimal mark: "5,000.50", "3,5", "0.125".
        if len(marks) > 1 and not grouped:
            return None
        return Decimal("".join(groups) + "." + rest)
    if grouped and len(rest) == 3 and len(set(marks)) == 1:
        return Decimal("".join(groups) + rest)
    return None


@dataclass(frozen=True, slots=True)
class Number:
    text: str
    # A decimal, or the text itself when it is not a plain number, such as "A17" or "3.2.1".
    value: Decimal | str
    spelled: bool = False


def _word_numbers(text: str) -> Iterator[tuple[int, Number]]:
    """Numbers in words, such as "twenty-five" or "three hundred and ten"."""
    words = [(m.start(), m.end(), m[0]) for m in _WORDS.finditer(text)]
    index = 0
    while index < len(words):
        start, end, word = words[index]
        if word.casefold() not in NUMBER_WORDS:
            index += 1
            continue
        total, part = 0, NUMBER_WORDS[word.casefold()]
        index += 1
        while index < len(words):
            begin, stop, following = words[index]
            low, between = following.casefold(), text[end:begin]
            if between.strip(" -\u00a0"):
                break
            if low in MULTIPLIERS and low != "k":
                times = MULTIPLIERS[low]
                if times == 100:
                    part *= times
                else:
                    total, part = total + part * times, 0
            elif low in NUMBER_WORDS and (
                (part and part % 100 == 0) or (part % 100 >= 20 and part % 10 == 0)
            ):
                part += NUMBER_WORDS[low]
            elif not (
                low in {"and", "und"}
                and (total or part >= 100)
                and index + 1 < len(words)
                and words[index + 1][2].casefold() in NUMBER_WORDS
            ):
                break
            end = stop
            index += 1
        yield start, Number(text[start:end], Decimal(total + part), spelled=True)


def numbers(text: str) -> list[Number]:
    """Every number in a text, in its order. Dates count with each of their parts."""
    text = _LIST_MARK.sub(lambda m: " " * len(m[0]), text)
    found = list(_word_numbers(text))
    for match in _NUMBERS.finditer(text):
        letters = re.search(r"[^\W\d_]+-?$", text[max(0, match.start() - 12) : match.start()])
        after = re.match(r"\s?([^\W\d_]+)", text[match.end() :])
        value = number_value(match[0])
        if letters and letters[0].casefold() not in _CURRENCIES and letters[0].isupper():
            # A name such as "A17" or "COVID-19".
            name = letters[0] + match[0]
            found.append((match.start(), Number(name, name.casefold())))
        elif value is None:
            found.append((match.start(), Number(match[0], match[0])))
        elif after and (times := MULTIPLIERS.get(after[1].casefold())):
            whole = text[match.start() : match.end() + after.end()]
            found.append((match.start(), Number(whole, value * times)))
        else:
            found.append((match.start(), Number(match[0], value)))
    return [number for _, number in sorted(found, key=lambda f: f[0])]


# Sums that people do in their head. The left side is always a number of the passage.
_MANY = 60
# Days in a week, months in a year, hours in a day, minutes in an hour.
_TIME = tuple(Decimal(n) for n in (7, 12, 24, 60))


def _steps(a: Decimal, mine: Sequence[Decimal]) -> Iterator[tuple[Decimal, str]]:
    for b in mine:
        if a != b:
            yield a + b, f"{a:f} + {b:f}"
        yield a - b, f"{a:f} − {b:f}"
        yield a * b, f"{a:f} × {b:f}"
        yield a * b / 100, f"{b:f}% of {a:f}"
        yield a * (100 - b) / 100, f"{a:f} less {b:f}%"
        yield a * (100 + b) / 100, f"{a:f} plus {b:f}%"
        if b:
            yield a / b, f"{a:f} / {b:f}"
    for unit in _TIME:
        if a <= 100:
            yield a * unit, f"{a:f} × {unit:f}"
        if a % unit == 0:
            yield a / unit, f"{a:f} / {unit:f}"
    # Such as 0.5 and 50%, or 2 kg and 2,000 g.
    for unit in (Decimal(100), Decimal(1000)):
        yield a * unit, f"{a:f} × {unit:f}"
        yield a / unit, f"{a:f} / {unit:f}"


def calculation(wanted: Decimal, known: Sequence[Decimal]) -> str | None:
    """How `wanted` could come from the known numbers with one step, if at all."""
    mine = sorted(set(known))[:_MANY]
    for a in mine:
        for value, words in _steps(a, mine):
            if value and abs(value - wanted) <= abs(wanted) / 1000:
                return words
    if len(mine) > 2 and sum(mine) == wanted:
        return " + ".join(f"{n:f}" for n in mine)
    return None


def _date_calculation(
    wanted: Sequence[Day], known: Sequence[Day], amounts: Sequence[Decimal]
) -> str | None:
    """A date that lies some days, weeks or months after or before one of the passage."""
    for y, m, d in known:
        if m is None or d is None:
            continue
        for amount in amounts:
            if amount != int(amount) or not 0 < amount <= 3660:
                continue
            count = int(amount)
            for sign, word in ((1, "after"), (-1, "before")):
                for days, unit in ((count, "days"), (7 * count, "weeks")):
                    try:
                        found = date(y or 2001, m, d) + timedelta(days=sign * days)
                    except (ValueError, OverflowError):
                        continue
                    day = (found.year if y else None, found.month, found.day)
                    if any(_covers(day, w) for w in wanted):
                        return f"{count} {unit} {word} {_show((y, m, d))}"
                total = (y or 2001) * 12 + m - 1 + sign * count
                month = (total // 12 if y else None, total % 12 + 1, d)
                if any(_covers(month, w) for w in wanted):
                    return f"{count} months {word} {_show((y, m, d))}"
    return None


def _show(day: Day) -> str:
    return "-".join(f"{part:02d}" for part in day if part is not None)


# Names

_TOKEN = re.compile(r"[^\W_][\w’'-]*")
# In German every noun starts with a capital letter, so there it says nothing about names.
_MANY_CAPITALS = 0.2


def _capitals(text: str) -> list[tuple[str, int, int, bool]]:
    """Each word with its place, and whether it stands at the start of a sentence."""
    out = []
    end = 0
    for match in _TOKEN.finditer(text):
        between = text[end : match.start()]
        starts = end == 0 or bool(re.search(r"[.!?:;…。\n\"“„«*•]|-\s|–\s", between))
        out.append((match[0], match.start(), match.end(), starts))
        end = match.end()
    return out


def names(text: str, *, context: str = "") -> list[str]:
    """Words in the middle of a sentence that start with a capital letter, and short forms."""
    words = _capitals(text)
    inner = [
        w for w, _, _, starts in (*words, *_capitals(context)) if not starts and w[0].isalpha()
    ]
    many = sum(w[0].isupper() for w in inner) > _MANY_CAPITALS * len(inner) and len(inner) > 20
    found: list[tuple[int, int]] = []
    for word, start, end, starts in words:
        short = len(word) >= 2 and word.isupper() and word.isalpha()
        capital = word[0].isupper() and len(word) > 1 and not starts and not many
        # A name with digits, such as "A17", is one of the numbers.
        if (short or capital) and not any(c.isdigit() for c in word):
            if found and text[found[-1][1] : start] in {" ", "\u00a0"}:
                found[-1] = (found[-1][0], end)
            else:
                found.append((start, end))
    return [text[a:b] for a, b in found]


def _name_words(name: str) -> list[str]:
    return [re.sub(r"['’]s?$", "", w).casefold() for w in _TOKEN.findall(name)]


# All together


def check_facts(question: str, answer: str, passages: Sequence[str]) -> tuple[Finding, ...]:
    """Everything in the answer that no passage has. An empty result is a good sign, not proof."""
    question, answer = plain(question), plain(answer)
    source = plain("\n\n".join(passages))
    findings: list[Finding] = []

    known_days = [day for *_, days in dates(source) for day in days]
    asked_days = [day for *_, days in dates(question) for day in days]
    known = [n.value for n in numbers(source)]
    asked = [n.value for n in numbers(question)]
    amounts = [n for n in known if isinstance(n, Decimal)]
    all_amounts = [*amounts, *(n for n in asked if isinstance(n, Decimal))]

    rest = answer
    for text, start, end, days in dates(answer):
        rest = rest[:start] + " " * (end - start) + rest[end:]
        if any(_covers(k, day) for k in known_days for day in days):
            continue
        how = None
        if any(_covers(k, day) for k in asked_days for day in days):
            state = FactState.IN_QUESTION
        elif how := _date_calculation(days, [*known_days, *asked_days], all_amounts):
            state = FactState.CALCULATED
        else:
            state = FactState.MISSING
        findings.append(Finding(kind=FactKind.DATE, text=text, state=state, how=how))

    for number in numbers(rest):
        # "One of them" is hardly ever a fact.
        if number.value in known or (number.spelled and Decimal(number.value) < 2):
            continue
        how = None
        if number.value in asked:
            state = FactState.IN_QUESTION
        elif isinstance(number.value, Decimal) and (
            how := calculation(number.value, amounts) or calculation(number.value, all_amounts)
        ):
            state = FactState.CALCULATED
        else:
            state = FactState.MISSING
        findings.append(Finding(kind=FactKind.NUMBER, text=number.text, state=state, how=how))

    low, low_question = source.casefold(), question.casefold()
    known_months = {m for _, m, _ in known_days}
    for name in names(rest, context=source):
        parts = _name_words(name)
        missing = [w for w in parts if w not in low and MONTHS.get(w) not in known_months]
        # A name that the question brings in is no claim of the answer.
        if any(w not in low_question for w in missing) and not _is_short_for(name, source):
            findings.append(Finding(kind=FactKind.NAME, text=name, state=FactState.MISSING))
    return tuple(dict.fromkeys(findings))


def _is_short_for(name: str, source: str) -> bool:
    """Whether the first letters of words that follow each other in the source give this name."""
    if not name.isupper() or not name.isalpha():
        return False
    first = "".join(w[0] for w in _TOKEN.findall(source)).casefold()
    return name.casefold() in first
