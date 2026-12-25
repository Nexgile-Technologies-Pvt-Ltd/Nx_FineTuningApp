"""What a parser is asked for, and what it answers. The parsers are in ``parsing/``."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from typing import BinaryIO, Protocol

from nx_engine.modules.sources.problems import Problem
from nx_engine.modules.sources.reading import Reading


@dataclass(frozen=True, slots=True)
class ReadSettings:
    """Everything that can change the text of a file. It is part of the cache key."""

    languages: tuple[str, ...] = ("en",)
    """For OCR, as short codes such as ``en`` or ``ar``."""
    force_ocr: bool = False
    """Reads every page as a picture, also when the PDF has its own text."""
    seconds: int = 600
    """After this time the file goes to the review queue (proposed)."""
    max_pages: int = 2000
    """(proposed)"""
    max_rows: int = 100_000
    """Rows that are read from one spreadsheet (proposed)."""

    def key(self, parser: str) -> str:
        # The time limit does not change the text, only whether there is one.
        values = {**asdict(self), "seconds": None, "parser": parser}
        return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


class ParseFailedError(Exception):
    """The file could not be read. A person has to look at it."""

    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.message)
        self.problem = problem


class ParserMissingError(Exception):
    """This type needs the parser pack, and the pack is not installed."""


class Parser(Protocol):
    def name(self, media_type: str) -> str:
        """Name and version. A new version reads the files again when asked to."""
        ...

    def parse(
        self, file: BinaryIO, media_type: str, digest: str, settings: ReadSettings
    ) -> Reading:
        """Raises ``ParseFailedError`` or ``ParserMissingError``."""
        ...
