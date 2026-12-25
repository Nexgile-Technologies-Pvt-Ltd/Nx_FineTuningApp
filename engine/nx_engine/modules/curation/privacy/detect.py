"""Runs all detectors over a text and joins their finds."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace

from . import identifiers, names
from .rules import CustomPattern, PrivacyRules, compile_pattern
from .secrets import find_secrets
from .types import CUSTOM_PREFIX, DataType, Finding
from .view import View, make_view

# When two finds overlap, the first type in this list names the joined find.
_PRIORITY = [
    DataType.PRIVATE_KEY,
    DataType.ACCESS_KEY,
    DataType.PASSWORD,
    DataType.EMAIL,
    DataType.BANK_ACCOUNT,
    DataType.PAYMENT_CARD,
    DataType.ID_NUMBER,
    DataType.DATE_OF_BIRTH,
    DataType.IP_ADDRESS,
    DataType.PHONE,
    DataType.ADDRESS,
    DataType.PERSON,
]

_TOKEN_CHARS = r"[^\s|<>\"']"
_BROKEN_LINE = re.compile(rf"({_TOKEN_CHARS}{{2,200}})\n[ \t]*({_TOKEN_CHARS}{{1,200}})")


@dataclass(frozen=True, slots=True)
class Hint:
    """A place that the structure of a document marks as holding a type.

    For example a table cell under the header "Employee", or the value of a form field
    named "Phone".
    """

    start: int
    end: int
    label: str


class Detector:
    """All detectors for one version of the rules. Safe to use from several threads."""

    def __init__(self, rules: PrivacyRules) -> None:
        self.rules = rules
        self._patterns = [(CUSTOM_PREFIX + p.name, compile_pattern(p)) for p in rules.patterns]
        self._lists = [
            (words.type or CUSTOM_PREFIX + words.name, _word_pattern(words.words))
            for words in rules.word_lists
        ]
        self._exceptions = [
            (exception.type, _word_pattern((exception.text,)))
            for exception in rules.exceptions
            if exception.text.strip()
        ]

    def find(self, text: str, hints: Iterable[Hint] = ()) -> tuple[Finding, ...]:
        """Every find in the text, in order and without overlaps.

        Finds of types that the user chose to keep are part of the result, so that the
        report can count them.
        """
        view = make_view(text)
        found = list(self._in_view(view))
        found += self._from_hints(text, hints)
        return tuple(join_overlaps(self._without_exceptions(text, found)))

    def _in_view(self, view: View) -> Iterator[Finding]:
        text = view.text
        found = list(_all_forms(text))
        found += _across_lines(text)
        pairs = {
            pair
            for item in found
            if item.type == DataType.EMAIL
            and (pair := names.names_in_email(text[item.start : item.end]))
        }
        found += names.find_names(text, pairs, [(item.start, item.end) for item in found])
        own: list[tuple[str, Iterator[re.Match[str]]]] = [
            (type, pattern.finditer(text)) for type, pattern in self._patterns
        ]
        own += [(type, pattern.finditer(text)) for type, pattern in self._lists]
        for type, matches in own:
            for match in matches:
                if match.end() > match.start():
                    found.append(Finding(match.start(), match.end(), type, "customer_rule"))
        for item in found:
            start, end = view.source_range(item.start, item.end)
            yield replace(item, start=start, end=end)

    def _from_hints(self, text: str, hints: Iterable[Hint]) -> Iterator[Finding]:
        for hint in hints:
            value = text[hint.start : hint.end]
            start = hint.start + len(value) - len(value.lstrip())
            end = start + len(value.strip())
            if end > start and names.is_person_column(hint.label):
                if names.looks_like_a_name(value):
                    yield Finding(start, end, DataType.PERSON, "column_or_field")
            elif end > start:
                # Read the value as "label: value", so that the named rules see it.
                prefix = f"{hint.label}: "
                for item in _all_forms(prefix + value.strip()):
                    if item.start >= len(prefix):
                        shift = start - len(prefix)
                        yield Finding(
                            item.start + shift, item.end + shift, item.type, f"{item.rule}:field"
                        )

    def _without_exceptions(self, text: str, found: Iterable[Finding]) -> Iterator[Finding]:
        """Leave out finds that lie completely inside a value the user excepted."""
        allowed = [
            (match.start(), match.end(), type)
            for type, pattern in self._exceptions
            for match in pattern.finditer(text)
        ]
        for item in found:
            if not any(
                start <= item.start and item.end <= end and type in (None, item.type)
                for start, end, type in allowed
            ):
                yield item


def join_overlaps(found: Iterable[Finding]) -> Iterator[Finding]:
    """Join finds that overlap, so that no part of any of them is left in the text."""
    current: Finding | None = None
    for item in sorted(found):
        if current is None or item.start >= current.end:
            if current is not None:
                yield current
            current = item
            continue
        leader = min(current, item, key=_rank)
        current = replace(leader, start=current.start, end=max(current.end, item.end))
    if current is not None:
        yield current


def _rank(item: Finding) -> int:
    if item.type.startswith(CUSTOM_PREFIX):
        return -1  # what the customer named comes first
    return _PRIORITY.index(DataType(item.type))


def _all_forms(text: str) -> Iterator[Finding]:
    yield from find_secrets(text)
    yield from identifiers.find_emails(text)
    yield from identifiers.find_accounts(text)
    yield from identifiers.find_id_numbers(text)
    yield from identifiers.find_birth_dates(text)
    yield from identifiers.find_ip_addresses(text)
    yield from identifiers.find_phones(text)
    yield from identifiers.find_addresses(text)


_ONE_PIECE = frozenset({DataType.EMAIL, DataType.ACCESS_KEY, DataType.PASSWORD})


def _across_lines(text: str) -> Iterator[Finding]:
    """Emails and keys that a line break cuts into two parts.

    Joins the last word of a line with the first word of the next one. The find counts
    only when it reaches over the join and neither part is a find of its own.
    """
    position = 0
    while match := _BROKEN_LINE.search(text, position):
        position = match.start(2)
        left, right = match.groups()
        if not re.search(r"[@_\d.-]", left + right):
            continue
        for cut in dict.fromkeys((left, left.removesuffix("-"))):
            joined = cut + right
            for item in (*identifiers.find_emails(joined), *find_secrets(joined)):
                if item.type not in _ONE_PIECE or not item.start < len(cut) < item.end:
                    continue
                if len(cut) == len(left) and (_stands_alone(left) or _stands_alone(right)):
                    continue  # "write to\nmara@example.com" is one address, not two parts
                yield Finding(
                    match.start(1) + item.start,
                    match.start(2) + item.end - len(cut),
                    item.type,
                    f"{item.rule}:two_lines",
                )


def _stands_alone(part: str) -> bool:
    found = (*identifiers.find_emails(part), *find_secrets(part))
    return any(item.type in _ONE_PIECE for item in found)


def _word_pattern(words: Sequence[str]) -> re.Pattern[str]:
    # Plain words only, so the standard library is safe here. Longest first, so that
    # "Mara Example" wins over "Mara".
    cleaned = sorted({" ".join(word.split()) for word in words if word.strip()}, key=len)
    parts = [r"\s+".join(map(re.escape, word.split(" "))) for word in reversed(cleaned)]
    return re.compile(rf"(?<!\w)(?:{'|'.join(parts)})(?!\w)", re.IGNORECASE)


def try_pattern(rule: CustomPattern, sample: str) -> tuple[tuple[int, int], ...]:
    """Show a user what a new pattern finds in a sample text, before it is saved."""
    return tuple(
        (match.start(), match.end())
        for match in compile_pattern(rule).finditer(sample)
        if match.end() > match.start()
    )
