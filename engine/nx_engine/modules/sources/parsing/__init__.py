"""The parsers that turn a file into text with its structure."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import BinaryIO

from nx_engine.modules.sources import filetypes
from nx_engine.modules.sources.parsers import Parser, ParserMissingError, ReadSettings
from nx_engine.modules.sources.parsing.simple import SimpleParser
from nx_engine.modules.sources.reading import Reading


class ParserByType:
    """Plain text needs no choice. Everything else goes to the reader that the settings name."""

    def __init__(self, readers: Mapping[str, Parser]) -> None:
        self._plain: Parser = SimpleParser()
        self._readers = readers

    def _choose(self, media_type: str, settings: ReadSettings) -> Parser:
        if media_type == filetypes.TEXT:
            return self._plain
        if settings.reader not in self._readers:
            raise ParserMissingError(media_type)
        return self._readers[settings.reader]

    def name(self, media_type: str, settings: ReadSettings) -> str:
        return self._choose(media_type, settings).name(media_type, settings)

    def parse(
        self,
        file: BinaryIO,
        media_type: str,
        digest: str,
        settings: ReadSettings,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Reading:
        parser = self._choose(media_type, settings)
        return parser.parse(file, media_type, digest, settings, should_stop)


__all__ = ["ParserByType"]
