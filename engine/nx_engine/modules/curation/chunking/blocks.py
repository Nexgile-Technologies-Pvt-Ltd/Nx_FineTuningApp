"""From a clean document to what the cutter reads, and from a cut back to the source."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from nx_engine.contracts.sources import Passage, PassageKind, locate

from ..privacy.languages import languages_of
from ..privacy.redact import harmed_ranges
from ..screening import CleanDocument
from .cut import Block, BlockKind, Cut, CutDocument

_HEADINGS = (PassageKind.TITLE, PassageKind.HEADING)


def to_cut(clean: CleanDocument) -> CutDocument:
    """The redacted text with its headings, lists and tables."""
    redacted, blocks = clean.redacted, []
    # `heading_path` holds the original words. What stands in the document at that place is
    # redacted, so the path is written again with these words.
    headings: dict[str, str] = {}
    for passage in clean.source.passages:
        start, end = redacted.from_source(passage.start), redacted.from_source(passage.end)
        path = tuple(headings[text] for text in passage.heading_path if text in headings)
        if passage.kind in _HEADINGS and not passage.repeated:
            headings[passage.text] = " ".join(redacted.text[start:end].split())
        blocks.append(
            Block(
                kind=_kind(passage),
                start=start,
                end=end,
                heading_path=path,
                header_lines=passage.table.header_rows if passage.table else 0,
            )
        )
    labels = tuple((item.start, item.end) for item in redacted.replacements)
    return CutDocument(redacted.text, tuple(blocks), whole=labels)


def _kind(passage: Passage) -> BlockKind:
    if passage.repeated:
        return BlockKind.REPEATED
    if passage.kind in _HEADINGS:
        return BlockKind.HEADING
    if passage.kind is PassageKind.LIST_ITEM:
        return BlockKind.LIST_ITEM
    if passage.kind is PassageKind.TABLE:
        return BlockKind.TABLE
    return BlockKind.TEXT


@dataclass(frozen=True, slots=True)
class Place:
    """Where a cut stands in the original document, and what is known about its text."""

    start: int
    end: int
    first_page: int | None
    last_page: int | None
    language: str | None
    redactions: dict[str, int]
    #: A sentence lost its meaning, because too much of it was redacted.
    harmed: bool
    #: Personal data cannot be found in this language.
    unchecked: bool


class Places:
    """Finds the place of every cut of one document."""

    def __init__(self, clean: CleanDocument) -> None:
        self._clean = clean
        self._harmed = harmed_ranges(clean.redacted)

    def of(self, cut: Cut) -> Place:
        clean = self._clean
        start, end = clean.redacted.to_source(cut.start, cut.end)
        pages = [position.page for position in locate(clean.source, start, end)]
        language = self._language(cut)
        unchecked = clean.unchecked_languages
        return Place(
            start=start,
            end=end,
            first_page=min(pages, default=None),
            last_page=max(pages, default=None),
            language=language,
            redactions=dict(
                sorted(
                    Counter(
                        item.type
                        for item in clean.redacted.replacements
                        if _touches(cut, item.start, item.end)
                    ).items()
                )
            ),
            harmed=any(_touches(cut, first, last) for first, last in self._harmed),
            unchecked=bool(unchecked) if language is None else language in unchecked,
        )

    def _language(self, cut: Cut) -> str | None:
        languages = self._clean.languages
        if len(languages) != 1:
            languages = tuple(code for code in languages_of(cut.text) if code in languages)
        return languages[0] if len(languages) == 1 and languages[0] != "und" else None


def _touches(cut: Cut, start: int, end: int) -> bool:
    return any(start < last and end > first for first, last in cut.ranges)
