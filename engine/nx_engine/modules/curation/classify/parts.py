"""Chooses what the model reads of a document that is too long to read whole.

Not only the first page: a long document often begins with a cover, a table of contents
and definitions. The model gets three things (sizes proposed):

1. the headings, up to a fifth of the space, evenly from the whole document;
2. the beginning, a fifth of the space;
3. passages from five equal zones of the document, with the rest of the space.

The choice depends on the text alone, so the same text always gives the same parts.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from nx_engine.contracts.sources import Passage, PassageKind

from ..chunking.tokens import estimate_tokens
from ..privacy.redact import RedactedText

ZONES = 5
#: Longer passages are cut, so that one table cannot fill the space.
PASSAGE_TOKENS = 220

_HEADINGS = (PassageKind.TITLE, PassageKind.HEADING)


@dataclass(frozen=True, slots=True)
class Part:
    """A passage as the model sees it."""

    #: Redacted.
    text: str
    #: The place in the redacted text.
    start: int
    end: int
    is_heading: bool


def choose_parts(
    redacted: RedactedText, passages: Sequence[Passage], budget: int
) -> tuple[Part, ...]:
    """Choose parts with at most about `budget` tokens, in the order of the document."""
    all_parts = [part for passage in passages if (part := _part(redacted, passage)) is not None]
    if not all_parts and redacted.text.strip():
        all_parts = [_cut(redacted.text, 0, len(redacted.text), is_heading=False)]
    sizes = {part.start: estimate_tokens(part.text) for part in all_parts}
    if sum(sizes.values()) <= budget:
        return tuple(all_parts)

    chosen: dict[int, Part] = {}

    def take(parts: Sequence[Part], room: int) -> None:
        for part in parts:
            if part.start in chosen:
                continue
            if sizes[part.start] > room:
                return
            chosen[part.start] = part
            room -= sizes[part.start]

    headings = [part for part in all_parts if part.is_heading]
    take(_evenly(headings, budget // 5, sizes), budget // 5)
    body = [part for part in all_parts if not part.is_heading]
    take(body, budget // 5)
    used = sum(sizes[start] for start in chosen)
    length = len(redacted.text)
    for zone in range(ZONES):
        room = (budget - used) // (ZONES - zone)
        first, last = length * zone // ZONES, length * (zone + 1) // ZONES
        before = sum(sizes[start] for start in chosen)
        take([p for p in body if first <= p.start < last and p.start not in chosen], room)
        used += sum(sizes[start] for start in chosen) - before
    if not chosen:
        chosen[all_parts[0].start] = all_parts[0]
    return tuple(chosen[start] for start in sorted(chosen))


def _part(redacted: RedactedText, passage: Passage) -> Part | None:
    if passage.repeated or not passage.text.strip():
        return None
    start = redacted.from_source(passage.start)
    end = redacted.from_source(passage.end)
    if not redacted.text[start:end].strip():
        return None
    return _cut(redacted.text, start, end, is_heading=passage.kind in _HEADINGS)


def _cut(text: str, start: int, end: int, *, is_heading: bool) -> Part:
    piece = text[start:end]
    if estimate_tokens(piece) > PASSAGE_TOKENS:
        # Two characters for each token is on the safe side in every script but Latin,
        # and there it only makes the piece shorter.
        low, high = 0, len(piece)
        while low < high:
            middle = (low + high + 1) // 2
            if estimate_tokens(piece[:middle]) <= PASSAGE_TOKENS:
                low = middle
            else:
                high = middle - 1
        space = piece.rfind(" ", low // 2, low)
        low = space if space > 0 else low
        return Part(piece[:low].strip() + " …", start, start + low, is_heading)
    return Part(piece.strip(), start, end, is_heading)


def _evenly(parts: Sequence[Part], budget: int, sizes: dict[int, int]) -> list[Part]:
    """As many parts as fit, spread over the whole list."""
    total = sum(sizes[part.start] for part in parts)
    if total <= budget or not parts:
        return list(parts)
    count = max(1, len(parts) * budget // total)
    return [parts[index * len(parts) // count] for index in range(count)]
