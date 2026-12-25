"""The parsers that turn a file into text with its structure."""

from __future__ import annotations

from collections.abc import Callable
from typing import BinaryIO

from nx_engine.modules.sources import filetypes
from nx_engine.modules.sources.parsers import Parser, ReadSettings
from nx_engine.modules.sources.parsing.simple import SimpleParser
from nx_engine.modules.sources.reading import Reading


class ParserByType:
    """Plain text needs no add-on. Everything else goes to the document reader."""

    def __init__(self, documents: Parser) -> None:
        self._plain: Parser = SimpleParser()
        self._documents = documents

    def _choose(self, media_type: str) -> Parser:
        return self._plain if media_type == filetypes.TEXT else self._documents

    def name(self, media_type: str) -> str:
        return self._choose(media_type).name(media_type)

    def parse(
        self,
        file: BinaryIO,
        media_type: str,
        digest: str,
        settings: ReadSettings,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Reading:
        parser = self._choose(media_type)
        return parser.parse(file, media_type, digest, settings, should_stop)


__all__ = ["ParserByType"]
