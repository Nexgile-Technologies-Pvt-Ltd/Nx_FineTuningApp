"""The parsers that turn a file into text with its structure."""

from __future__ import annotations

from nx_engine.modules.sources.parsers import Parser


def default_parser() -> Parser:
    from nx_engine.modules.sources.parsing.simple import SimpleParser

    return SimpleParser()


__all__ = ["default_parser"]
