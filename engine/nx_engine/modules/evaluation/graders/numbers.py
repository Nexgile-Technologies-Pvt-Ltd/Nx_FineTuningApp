"""The grader "numeric", and how numbers in a text are read.

"1,000" is one thousand in the United Kingdom and one in Germany, so the region is
a setting. A number that the region cannot read is an honest "cannot read this",
and not a guess.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, localcontext
from typing import ClassVar

from nx_engine.modules.evaluation.graders.base import (
    NO_REFERENCE,
    Grade,
    GraderInput,
    GraderKind,
    Setting,
    error,
    failed,
    passed,
    shorten,
)

_SPACES = " \u00a0\u202f\u2009"


@dataclass(frozen=True, slots=True)
class Region:
    label: str
    group: str
    """The characters that may stand between groups of digits."""
    decimal: str
    indian: bool = False


REGIONS: Mapping[str, Region] = {
    "en": Region("English: 1,000.5", ",", "."),
    "de": Region("German, Spanish, Italian: 1.000,5", ".", ","),
    "fr": Region("French, Swedish, Polish: 1 000,5", _SPACES, ","),
    "ch": Region("Swiss: 1’000.5", "'’", "."),
    "in": Region("Indian: 1,00,000.5", ",", ".", indian=True),
}

_SCALES = {
    "hundred": 100,
    "thousand": 1_000,
    "million": 1_000_000,
    "billion": 1_000_000_000,
    "trillion": 1_000_000_000_000,
    "lakh": 100_000,
    "crore": 10_000_000,
    "tausend": 1_000,
    "million(?:en)?": 1_000_000,
    "milliarde(?:n)?": 1_000_000_000,
    "mille": 1_000,
    "milliard(?:s)?": 1_000_000_000,
}
_UNITS = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_TENS = {
    word: 10 * n
    for n, word in enumerate(
        ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"], 2
    )
}
_SMALL = {word: n for n, word in enumerate(_UNITS)} | _TENS


@dataclass(frozen=True, slots=True)
class Number:
    text: str
    value: Decimal | None
    """None when the region cannot read it."""
    after: str = ""
    """What follows it, for the check of the unit."""


def _pattern(region: Region) -> re.Pattern[str]:
    group = f"[{re.escape(region.group)}]"
    whole = rf"\d{{1,2}}(?:{group}\d{{2}})*{group}\d{{3}}" if region.indian else r"(?!)"
    grouped = rf"\d{{1,3}}(?:{group}\d{{3}})+"
    decimal = rf"(?:{re.escape(region.decimal)}\d+)?"
    return re.compile(
        # A currency code may stand right before the digits: "EUR500".
        r"(?:(?<![\w.,])|(?<=\b[A-Z][A-Z][A-Z]))[-+−–]?"
        rf"(?:(?:{whole}|{grouped}|\d+){decimal}|{re.escape(region.decimal)}\d+)"
        rf"(?:[eE][-+]?\d+)?(?P<rest>[\d.,'’]*\d)?"
    )


_PATTERNS = {name: _pattern(region) for name, region in REGIONS.items()}
_SCALE = re.compile(rf"\s*({'|'.join(_SCALES)})\b", re.IGNORECASE)
_WORD = r"(?:" + "|".join([*sorted(_SMALL, key=len, reverse=True), *list(_SCALES)[:5]]) + r")"
_WORDS = re.compile(rf"\b(?:a )?{_WORD}(?:[\s-]+(?:and\s+)?{_WORD})*\b", re.IGNORECASE)


def find_numbers(text: str, region: str = "en") -> list[Number]:
    """The numbers in digits, or, when there is none, the English number words."""
    found = list(_digits(text, region))
    if found:
        return found
    words = [n for m in _WORDS.finditer(text) if (n := _from_words(m, text)) is not None]
    # "One of the rules" does not name an amount, when another number does.
    return [n for n in words if n.text.lower() != "one"] or words


def _digits(text: str, region: str) -> Iterator[Number]:
    rules = REGIONS[region]
    for match in _PATTERNS[region].finditer(text):
        raw, after = match.group(0), text[match.end() :]
        value: Decimal | None = None
        if not match.group("rest"):
            plain = raw.translate({ord(c): None for c in rules.group})
            plain = plain.replace(rules.decimal, ".").replace("−", "-").replace("–", "-")
            try:
                value = Decimal(plain)
            except InvalidOperation:
                value = None
        if value is not None and (scale := _SCALE.match(after)):
            value *= next(
                size for word, size in _SCALES.items() if re.fullmatch(word, scale[1].lower())
            )
            raw, after = raw + scale.group(0), after[scale.end() :]
        yield Number(raw.strip(), value, after)


def _from_words(match: re.Match[str], text: str) -> Number | None:
    words = [w for w in re.split(r"[\s-]+", match.group(0).lower()) if w not in ("and", "a")]
    if not words:
        return None
    total, part = 0, 0
    for word in words:
        if word in _SMALL:
            part += _SMALL[word]
        elif word == "hundred":
            part = max(part, 1) * 100
        else:
            total += max(part, 1) * _SCALES[word]
            part = 0
    return Number(match.group(0), Decimal(total + part), text[match.end() :])


class NumericGrader:
    about: ClassVar = GraderKind(
        kind="numeric",
        label="Number",
        use_for="Amounts, counts, dates in days and percentages.",
        settings=(
            Setting(
                name="region",
                label="How numbers are written",
                default="en",
                kind="choice",
                choices={name: region.label for name, region in REGIONS.items()},
                help="“1.000” is one in English and one thousand in German.",
            ),
            Setting(
                name="tolerance",
                label="Allowed difference",
                default=0,
                kind="number",
                minimum=0,
            ),
            Setting(
                name="tolerance_percent",
                label="Allowed difference in percent",
                default=0,
                kind="number",
                minimum=0,
                maximum=100,
                help="The larger of the two allowed differences counts.",
            ),
            Setting(
                name="pick",
                label="When the answer has several numbers",
                default="only",
                kind="choice",
                choices={
                    "only": "it is not clear, so it fails",
                    "first": "take the first",
                    "last": "take the last",
                    "any": "one of them has to be right",
                },
            ),
            Setting(
                name="unit",
                label="Unit that has to follow the number",
                default="",
                help="For example “EUR” or “days”. Leave it empty when any unit is fine.",
            ),
        ),
    )

    def __init__(self, settings: Mapping[str, object]) -> None:
        values = self.about.read(settings)
        self._region = str(values["region"])
        self._tolerance = Decimal(str(values["tolerance"]))
        self._percent = Decimal(str(values["tolerance_percent"]))
        self._pick = str(values["pick"])
        self._unit = str(values["unit"]).strip().casefold()

    def grade(self, item: GraderInput) -> Grade:
        if not item.reference:
            return error(NO_REFERENCE)
        wanted = [n for n in find_numbers(item.reference, self._region) if n.value is not None]
        if len({n.value for n in wanted}) != 1:
            return error(
                f"The right answer “{shorten(item.reference)}” does not hold exactly one number "
                f"in the way “{REGIONS[self._region].label}”. Correct the case or the region."
            )
        right = wanted[0].value
        assert right is not None
        numbers = find_numbers(item.answer, self._region)
        if not numbers:
            return failed("The answer has no number.")
        unreadable = [n for n in numbers if n.value is None]
        chosen = self._choose(numbers)
        if chosen is None:
            listed = ", ".join(dict.fromkeys(n.text for n in numbers))
            return failed(
                f"The answer has several numbers ({shorten(listed)}), so it is not clear which "
                "one is meant.",
                suggestion="Choose in the settings which number counts.",
            )
        close = [n for n in chosen if n.value is not None and self._is_close(n.value, right)]
        if close and self._unit:
            with_unit = [n for n in close if _follows(n.after, self._unit)]
            if not with_unit:
                return failed(f"The number is right, but the unit “{self._unit}” does not follow.")
            close = with_unit
        if close:
            return self._good(close[0], right)
        if unreadable:
            return failed(
                f"“{unreadable[0].text}” is not a number in the way "
                f"“{REGIONS[self._region].label}”.",
                suggestion="Check the region in the settings.",
            )
        shown = chosen[0].text
        return failed(f"The answer says {shown}, and {wanted[0].text} is right.")

    def _choose(self, numbers: Sequence[Number]) -> Sequence[Number] | None:
        if self._pick == "first":
            return numbers[:1]
        if self._pick == "last":
            return numbers[-1:]
        if self._pick == "only" and len({n.value for n in numbers}) > 1:
            return None
        return numbers

    def _allowed(self, right: Decimal) -> Decimal:
        return max(self._tolerance, abs(right) * self._percent / 100)

    def _is_close(self, value: Decimal, right: Decimal) -> bool:
        with localcontext() as context:
            context.prec = 60
            return abs(value - right) <= self._allowed(right)

    def _good(self, number: Number, right: Decimal) -> Grade:
        if number.value == right:
            return passed(f"The number {number.text} is right.")
        return passed(
            f"The answer says {number.text}. That is within the allowed difference of "
            f"{self._allowed(right).normalize():f} from {right:f}."
        )


def _follows(after: str, unit: str) -> bool:
    return re.match(rf"[\s\-]*{re.escape(unit)}(?!\w)", after.casefold()) is not None
