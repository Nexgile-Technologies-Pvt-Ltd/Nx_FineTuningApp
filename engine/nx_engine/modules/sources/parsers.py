"""What a parser is asked for, and what it answers. The parsers are in ``parsing/``."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import BinaryIO, Protocol

from nx_engine.contracts.sources import SourcesError
from nx_engine.modules.sources.problems import Problem
from nx_engine.modules.sources.readers import ReaderKind
from nx_engine.modules.sources.reading import Reading


@dataclass(frozen=True, slots=True)
class ReadSettings:
    """Everything that can change the text of a file. It is part of the cache key."""

    languages: tuple[str, ...] = ("en",)
    """For OCR, as short codes such as ``en`` or ``ar``."""
    force_ocr: bool = False
    """Reads every page as a picture, also when the PDF has its own text."""
    seconds: int = 600
    """After this time the file goes to the review queue. Each finished page adds a little, so a
    book has more time than a letter (proposed)."""
    max_pages: int = 2000
    """(proposed)"""
    max_rows: int = 20_000
    """Rows that are read from one sheet (proposed)."""
    max_cells: int = 200_000
    """Cells that are read from one sheet (proposed)."""
    reader: str = ReaderKind.DOCUMENTS
    """Which reader reads this file."""

    def key(self, parser: str) -> str:
        # The time limit does not change the text, only whether there is one. The name of the
        # parser says which reader it was.
        values = {**asdict(self), "seconds": None, "parser": parser}
        del values["reader"]
        return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


class ParseFailedError(Exception):
    """The file could not be read. A person has to look at it."""

    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.message)
        self.problem = problem


class ParseStoppedError(Exception):
    """The user stopped the work. The file stays as it was."""


class ParserMissingError(Exception):
    """This type needs the parser pack, and the pack is not installed."""

    message = "The add-on that reads this type of file is not installed."
    next_step = "Install the document reader under Compute, Add-on packs, then read again."


class ParserBrokenError(ParserMissingError):
    """The pack is installed and does not start."""

    message = "The add-on that reads this type of file does not start."
    next_step = "Open Compute, choose Add-on packs, then Repair. After that, read again."


class ReaderAwayError(SourcesError):
    """The reader runs on another computer, and that one cannot be asked now. Nothing is wrong
    with the file, so the document keeps waiting."""

    code = "sources.reader_away"
    status = 409


class Parser(Protocol):
    def name(self, media_type: str, settings: ReadSettings) -> str:
        """Name and version. A new version reads the files again when asked to. Raises
        ``ParserMissingError`` or ``ReaderAwayError``."""
        ...

    def parse(
        self,
        file: BinaryIO,
        media_type: str,
        digest: str,
        settings: ReadSettings,
        should_stop: Callable[[], bool] = ...,
    ) -> Reading:
        """Raises ``ParseFailedError``, ``ParserMissingError``, ``ReaderAwayError`` or
        ``ParseStoppedError``."""
        ...
