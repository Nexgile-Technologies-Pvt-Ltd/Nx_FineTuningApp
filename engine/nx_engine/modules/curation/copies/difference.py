"""Shows what two texts do not have in common."""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import StrEnum

from .fingerprint import NEGATIONS, NUMBER_WORDS

#: Characters of equal text that stay on each side of a difference.
AROUND = 120
#: Differences that are shown. Two texts with more have little in common.
MOST = 400

_PIECE = re.compile(r"\w+(?:[.,'\u2019]\w+)*|\s+|[^\w\s]")


class Side(StrEnum):
    BOTH = "both"
    ONE = "one"
    TWO = "two"


@dataclass(frozen=True, slots=True)
class Segment:
    side: Side
    text: str
    #: The difference is a number or a negation, which can turn the meaning around.
    matters: bool = False


def difference(one: Sequence[str], two: Sequence[str]) -> tuple[list[Segment], bool]:
    """Compare two lists of paragraphs. The second value says whether it was cut short."""
    found: list[Segment] = []
    for segment in _joined(_compare(one, two)):
        found.append(segment)
        if len(found) > MOST:
            return found, True
    return [_shorter(segment, place, len(found)) for place, segment in enumerate(found)], False


def changes(one: Sequence[str], two: Sequence[str]) -> list[Segment]:
    """The whole text of both, in pieces such as sentences that have their spaces."""
    return list(_joined(_compare(one, two, end="")))


def _compare(one: Sequence[str], two: Sequence[str], end: str = "\n") -> Iterator[Segment]:
    """First whole paragraphs, then the words of those that changed."""
    matcher = SequenceMatcher(None, one, two, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            yield from _segments(Side.BOTH, one[i1:i2], end)
        elif tag == "replace":
            yield from _words(end.join(one[i1:i2]) + end, end.join(two[j1:j2]) + end)
        else:
            yield from _segments(Side.ONE, one[i1:i2], end)
            yield from _segments(Side.TWO, two[j1:j2], end)


def _segments(side: Side, paragraphs: Sequence[str], end: str) -> Iterator[Segment]:
    if paragraphs:
        text = end.join(paragraphs) + end
        yield Segment(side, text, side is not Side.BOTH and _matters(_PIECE.findall(text)))


def _words(one: str, two: str) -> Iterator[Segment]:
    left, right = _PIECE.findall(one), _PIECE.findall(two)
    if len(left) * len(right) > 40_000_000:
        yield Segment(Side.ONE, one, _matters(left))
        yield Segment(Side.TWO, two, _matters(right))
        return
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            yield Segment(Side.BOTH, "".join(left[i1:i2]))
            continue
        if i2 > i1:
            yield Segment(Side.ONE, "".join(left[i1:i2]), _matters(left[i1:i2]))
        if j2 > j1:
            yield Segment(Side.TWO, "".join(right[j1:j2]), _matters(right[j1:j2]))


def _matters(pieces: Sequence[str]) -> bool:
    return any(
        any(character.isdigit() for character in piece)
        or piece.casefold() in NUMBER_WORDS
        or piece.casefold() in NEGATIONS
        for piece in pieces
    )


def _joined(segments: Iterator[Segment]) -> Iterator[Segment]:
    last: Segment | None = None
    for segment in segments:
        if last is not None and last.side is segment.side:
            last = Segment(last.side, last.text + segment.text, last.matters or segment.matters)
            continue
        if last is not None:
            yield last
        last = segment
    if last is not None:
        yield last


def _shorter(segment: Segment, place: int, count: int) -> Segment:
    text = segment.text
    if segment.side is not Side.BOTH or len(text) <= 2 * AROUND + 20:
        return segment
    before = "" if place == 0 else text[:AROUND]
    after = "" if place == count - 1 else text[-AROUND:]
    if place == 0 and count == 1:
        return segment
    return Segment(Side.BOTH, f"{before} … {after}".strip(" "))
