"""Reads plain text without any add-on. Every other type needs the parser pack."""

from __future__ import annotations

from collections.abc import Callable
from typing import BinaryIO

from nx_engine.contracts.sources import PageMethod, PassageKind
from nx_engine.modules.sources import filetypes
from nx_engine.modules.sources.parsers import ParserMissingError, ReadSettings
from nx_engine.modules.sources.reading import (
    PartDraft,
    PassageDraft,
    Reading,
    ReadPage,
    assemble,
)


class SimpleParser:
    def name(self, media_type: str, settings: ReadSettings) -> str:
        return "nx-text 1"

    def parse(
        self,
        file: BinaryIO,
        media_type: str,
        digest: str,
        settings: ReadSettings,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Reading:
        if media_type != filetypes.TEXT:
            raise ParserMissingError(media_type)
        file.seek(0)
        text = filetypes.decode_text(file.read()).replace("\r\n", "\n").replace("\r", "\n")
        drafts = [
            PassageDraft(PassageKind.PARAGRAPH, [PartDraft(1, None, block.strip("\n"))])
            for block in text.split("\n\n")
            if block.strip()
        ]
        page = ReadPage(1, 0, 0, PageMethod.TEXT_LAYER, text_confidence(text))
        return assemble(drafts, [page], parser=self.name(media_type, settings), digest=digest)


def text_confidence(text: str) -> float:
    """1.0 for text that is taken as it is, less for each character that was not valid.

    One wrong character in a hundred makes the text doubtful (proposed).
    """
    if not text:
        return 1.0
    return max(0.0, 1 - 20 * text.count("\ufffd") / len(text))
