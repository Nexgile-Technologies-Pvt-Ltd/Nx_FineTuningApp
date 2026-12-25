"""The readers that a person can choose from, and what each of them cannot do (SRC-11).

A reader is a parser with a name for people. Its choice belongs to a source, for each group of
file types, and counts for files that are read from then on.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from nx_engine.modules.sources import filetypes


class ReaderKind(StrEnum):
    DOCUMENTS = "documents"
    BUILT_IN = "built_in"
    SERVER = "server"


class FileGroup(StrEnum):
    """What a person calls a type of file. The choice of a reader is made for these."""

    PDF = "pdf"
    WORD = "word"
    SLIDES = "slides"
    SHEETS = "sheets"
    WEB = "web"
    LISTS = "lists"
    PICTURES = "pictures"


TYPES: Mapping[FileGroup, frozenset[str]] = {
    FileGroup.PDF: frozenset({filetypes.PDF}),
    FileGroup.WORD: frozenset({filetypes.DOCX}),
    FileGroup.SLIDES: frozenset({filetypes.PPTX}),
    FileGroup.SHEETS: frozenset({filetypes.XLSX}),
    FileGroup.WEB: frozenset({filetypes.HTML, filetypes.MARKDOWN}),
    FileGroup.LISTS: frozenset({filetypes.CSV}),
    FileGroup.PICTURES: filetypes.IMAGES,
}
GROUP_LABELS: Mapping[FileGroup, str] = {
    FileGroup.PDF: "PDF",
    FileGroup.WORD: "Word",
    FileGroup.SLIDES: "PowerPoint",
    FileGroup.SHEETS: "Excel",
    FileGroup.WEB: "Web pages and Markdown",
    FileGroup.LISTS: "CSV",
    FileGroup.PICTURES: "Pictures",
}


@dataclass(frozen=True, slots=True)
class ReaderAbout:
    kind: ReaderKind
    label: str
    summary: str
    reads: frozenset[FileGroup]
    works_offline: bool
    """No file leaves this computer, or the server that the app runs on."""
    gives_places: bool
    """Whether it says where on the page a text stands."""
    gaps: tuple[str, ...] = ()
    """What it does not do, as measured in ``docs/decisions/E08.10.md``."""


WITHOUT_PLACES = (
    "A training pair opens its page, and the passage on it is not marked.",
    "Lines that repeat at the top or bottom of each page are not found, so they stay in the text.",
    "A table that runs over a page break stays in two parts.",
)
"""What stops working when a reader gives no places."""

READERS: Mapping[ReaderKind, ReaderAbout] = {
    about.kind: about
    for about in (
        ReaderAbout(
            ReaderKind.DOCUMENTS,
            "Document reader",
            "Reads every type, also scans and pictures. It needs an add-on of about 2 GB.",
            frozenset(FileGroup),
            works_offline=True,
            gives_places=True,
        ),
        ReaderAbout(
            ReaderKind.BUILT_IN,
            "Built-in reader",
            "Fast, and needs no add-on. For files that have their own text.",
            frozenset(FileGroup) - {FileGroup.PICTURES},
            works_offline=True,
            gives_places=True,
            gaps=(
                "Scans and pictures are not read. Such pages wait for a person.",
                "In a PDF, a table is found by the place of its words. Joined cells are not.",
                "It does not notice when a PDF has other letters inside than the page shows.",
            ),
        ),
        ReaderAbout(
            ReaderKind.SERVER,
            "Tika server of your company",
            "Sends each file to an Apache Tika server that your company runs.",
            frozenset(FileGroup),
            works_offline=False,
            gives_places=False,
            gaps=(
                "In a PDF, headings and tables are read as plain text.",
                "The server does not say how sure it is, so each scan waits for a person.",
            ),
        ),
    )
}


def group_of(media_type: str) -> FileGroup | None:
    """``None`` for plain text, which every reader reads in the same way."""
    return next((group for group, types in TYPES.items() if media_type in types), None)


def reader_for(media_type: str, choice: Mapping[str, str]) -> ReaderKind:
    group = group_of(media_type)
    return ReaderKind(choice.get(group, ReaderKind.DOCUMENTS)) if group else ReaderKind.DOCUMENTS
