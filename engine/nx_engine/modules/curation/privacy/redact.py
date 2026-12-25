"""Removes finds from a text and keeps the way back to the original positions."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import unicodedata
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from .rules import PrivacyAction, PrivacyRules
from .types import CUSTOM_PREFIX, DataType, Finding
from .wordlists import fold, words

_TITLE_WORDS = words(
    """
    dame don dona dr frau herr herrn ing jur lady lord m madame mademoiselle mag med miss
    mlle mme monsieur mr mrs ms mx prof professor senor senora senorita sir sr sra srta
    """
)


@dataclass(frozen=True, slots=True)
class Replacement:
    """One redacted value: where it stood, and where its label stands now."""

    source_start: int
    source_end: int
    start: int
    end: int
    type: str


@dataclass(frozen=True, slots=True)
class RedactedText:
    text: str
    replacements: tuple[Replacement, ...] = ()
    #: Types with the action "hold" that were found. The document must wait when set.
    hold_for: tuple[str, ...] = ()
    #: Finds that the user chose to keep, by type.
    kept: Mapping[str, int] = field(default_factory=dict)

    @property
    def counts(self) -> dict[str, int]:
        return dict(sorted(Counter(item.type for item in self.replacements).items()))

    def to_source(self, start: int, end: int) -> tuple[int, int]:
        """The range in the original text that this range of the redacted text came from.

        A range that touches a label covers the whole value behind it.
        """
        return self._source(start, at_end=False), self._source(end, at_end=True)

    def from_source(self, position: int) -> int:
        """Where a position of the original text stands in the redacted text.

        A position inside a removed value gives the place behind its label.
        """
        index = bisect_right([r.source_start for r in self.replacements], position) - 1
        if index < 0:
            return position
        item = self.replacements[index]
        if position < item.source_end:
            return item.start if position == item.source_start else item.end
        return position + item.end - item.source_end

    def _source(self, position: int, *, at_end: bool) -> int:
        index = bisect_right([r.start for r in self.replacements], position) - 1
        if at_end and index >= 0 and self.replacements[index].start == position:
            index -= 1
        if index < 0:
            return position
        item = self.replacements[index]
        if position < item.end or (at_end and position == item.end):
            return item.source_end if at_end else item.source_start
        return position + item.source_end - item.end


def redact(
    text: str, found: Sequence[Finding], rules: PrivacyRules, stand_in_key: bytes = b""
) -> RedactedText:
    """Replace each find as the rules say.

    ``stand_in_key`` is the secret of the project. The same value and key always give
    the same stand-in, and nobody can compute a value from a stand-in without the key.
    """
    people = _People(text, found)
    parts: list[str] = []
    done: list[Replacement] = []
    hold: dict[str, None] = {}
    kept: Counter[str] = Counter()
    position = length = 0
    for item in found:
        action = rules.action(item.type)
        if action is PrivacyAction.KEEP:
            kept[item.type] += 1
            continue
        if action is PrivacyAction.HOLD:
            hold[item.type] = None
        code = ""
        if action is PrivacyAction.STAND_IN:
            if len(stand_in_key) < 16:
                raise ValueError("Stand-ins need the secret key of the project.")
            value = text[item.start : item.end]
            same = people.same_person(value) if item.type == DataType.PERSON else _same(value)
            code = _code(stand_in_key, item.type, same)
        label = label_of(item.type, code)
        parts += [text[position : item.start], label]
        length += item.start - position
        done.append(Replacement(item.start, item.end, length, length + len(label), item.type))
        length += len(label)
        position = item.end
    parts.append(text[position:])
    return RedactedText("".join(parts), tuple(done), tuple(hold), dict(sorted(kept.items())))


def label_of(type: str, code: str = "") -> str:
    """What stands in the place of a value."""
    name = type.removeprefix(CUSTOM_PREFIX).upper()
    name = re.sub(r"[^\w]+", "_", name).strip("_") or "REDACTED"
    return f"[{name} {code}]" if code else f"[{name}]"


def _code(key: bytes, type: str, value: str) -> str:
    """Eight signs, 40 bits. Among 100,000 people two share a code in 1 of 200 projects."""
    digest = hmac.new(key, f"{type}\x1f{value}".encode(), hashlib.sha256).digest()
    return base64.b32encode(digest[:5]).decode()


def _same(value: str) -> str:
    """One spelling for values that differ only in spaces, signs or letter case."""
    folded = unicodedata.normalize("NFKC", value).casefold()
    plain = "".join(char for char in folded if char.isalnum())
    return plain or folded


class _People:
    """Decides which names in one document stand for the same person.

    "Mara Example", "Example, Mara" and "Dr. Mara Example" are the same. "Ms Example"
    or "Mara" alone is the same person when only one full name in the document fits.
    """

    def __init__(self, text: str, found: Sequence[Finding]) -> None:
        self._full: set[tuple[str, ...]] = set()
        for item in found:
            if item.type == DataType.PERSON:
                words = self._words(text[item.start : item.end])
                if len(words) > 1:
                    self._full.add(words)

    def same_person(self, value: str) -> str:
        words = self._words(value)
        if len(words) == 1:
            fits = [full for full in self._full if words[0] in full]
            if len(fits) == 1:
                words = fits[0]
        return " ".join(words) or _same(value)

    @staticmethod
    def _words(value: str) -> tuple[str, ...]:
        head, comma, tail = value.partition(",")
        ordered = f"{tail} {head}" if comma else value
        words = [fold(word) for word in re.findall(r"[^\W\d_]+(?:['-][^\W\d_]+)*", ordered)]
        return tuple(word for word in words if word not in _TITLE_WORDS)


_SENTENCE = re.compile(r"[^.!?。！？\n]+(?:[.!?。！？]+(?!\S)|[。！？]|\n|$|[.!?]+)")
_LABEL_IN_TEXT = re.compile(r"\[[^\[\]\n]+\]")
_WORD = re.compile(r"[^\W\d_]{3,}")

#: A sentence with fewer other words than this per redacted value has lost its meaning
#: (proposed).
WORDS_PER_VALUE = 2


def harmed_ranges(redacted: RedactedText) -> tuple[tuple[int, int], ...]:
    """Sentences in the redacted text that say little without the removed values.

    For example "Call [PERSON], [PHONE], or [PERSON], [PHONE]."
    """
    harmed = []
    labels = [(item.start, item.end) for item in redacted.replacements]
    if not labels:
        return ()
    starts = [start for start, _ in labels]
    for start, end in _sentences(redacted.text, labels):
        first = bisect_right(starts, start - 1)
        inside = [label for label in labels[first:] if label[0] < end]
        if not inside:
            continue
        rest = _LABEL_IN_TEXT.sub(" ", redacted.text[start:end])
        if len(_WORD.findall(rest)) < WORDS_PER_VALUE * len(inside):
            harmed.append((start, end))
    return tuple(harmed)


def _sentences(text: str, labels: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sentence ranges, never cut inside a label."""
    ranges: list[tuple[int, int]] = []
    for match in _SENTENCE.finditer(text):
        start, end = match.span()
        if ranges and any(a < start < b for a, b in labels):
            ranges[-1] = (ranges[-1][0], end)
        else:
            ranges.append((start, end))
    return ranges


def labels_in(text: str, types: Iterable[str]) -> RedactedText:
    """Read the labels of a text that was redacted before, such as one that a person changed."""
    known = {label_of(type)[1:-1]: type for type in types}
    found = []
    for match in _LABEL_IN_TEXT.finditer(text):
        name = match.group()[1:-1]
        type = known.get(name) or known.get(name.rsplit(" ", 1)[0])
        if type is not None:
            found.append(Replacement(0, 0, match.start(), match.end(), type))
    return RedactedText(text, tuple(found))
