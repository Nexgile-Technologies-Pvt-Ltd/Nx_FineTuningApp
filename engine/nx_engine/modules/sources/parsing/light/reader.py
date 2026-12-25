"""Chooses how a file is read, and stops when it takes too long."""

from __future__ import annotations

import csv
import io
import re
import time
from collections.abc import Callable
from itertools import islice
from typing import Any, BinaryIO

import pypdfium2  # type: ignore[import-untyped]
from markdown_it import MarkdownIt

from nx_engine.modules.sources import filetypes, marks, problems
from nx_engine.modules.sources.parsers import (
    ParseFailedError,
    ParserMissingError,
    ParseStoppedError,
    ReadSettings,
)
from nx_engine.modules.sources.parsing.found import an_item, plain_table
from nx_engine.modules.sources.parsing.light.package import MAX_PART, open_package
from nx_engine.modules.sources.parsing.light.pages import read_pdf
from nx_engine.modules.sources.parsing.light.sheets import read_sheets
from nx_engine.modules.sources.parsing.light.slides import read_slides
from nx_engine.modules.sources.parsing.light.word import about_pictures, read_word
from nx_engine.modules.sources.parsing.markup import Markup
from nx_engine.modules.sources.parsing.structure import build
from nx_engine.modules.sources.reading import Reading

RULES = 1
"""Goes up when the rules in this folder give another text for the same file."""
PAGE_SECONDS = 1
"""Each page gives the reader this much more time (proposed)."""
OFFICE = {filetypes.DOCX, filetypes.PPTX, filetypes.XLSX}
READS = frozenset({filetypes.PDF, filetypes.HTML, filetypes.MARKDOWN, filetypes.CSV, *OFFICE})
_CHARSET = re.compile(rb"<meta[^>]{0,200}charset\s*=\s*[\"']?\s*([\w-]{2,40})", re.IGNORECASE)


class LightParser:
    def name(self, media_type: str, settings: ReadSettings) -> str:
        return f"Built-in reader, rules {RULES}"

    def parse(
        self,
        file: BinaryIO,
        media_type: str,
        digest: str,
        settings: ReadSettings,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Reading:
        if media_type not in READS:
            raise ParserMissingError(media_type)
        started = time.monotonic()

        def check(pages: int) -> None:
            if should_stop():
                raise ParseStoppedError
            if time.monotonic() - started > settings.seconds + PAGE_SECONDS * pages:
                raise ParseFailedError(problems.took_too_long())

        if media_type == filetypes.PDF:
            try:
                found = read_pdf(file, settings, check)
            except pypdfium2.PdfiumError as error:
                raise ParseFailedError(problems.not_parsed()) from error
        elif media_type in OFFICE:
            found = _read_office(file, media_type, settings)
        else:
            found = _read_text(file, media_type, settings)
        check(len(found.get("pages", ())))
        return build(
            {"pages": [], "fields": [], "notes": [], **found},
            parser=self.name(media_type, settings),
            digest=digest,
        )


def _read_office(file: BinaryIO, media_type: str, settings: ReadSettings) -> dict[str, Any]:
    with open_package(file) as package:
        if media_type == filetypes.XLSX:
            return read_sheets(package, settings)
        if media_type == filetypes.PPTX:
            return read_slides(package, settings.max_pages)
        items, fields, notes = read_word(package)
        return {"items": items, "fields": fields, "notes": notes}


def _read_text(file: BinaryIO, media_type: str, settings: ReadSettings) -> dict[str, Any]:
    file.seek(0)
    data = file.read(MAX_PART + 1)
    if len(data) > MAX_PART:
        raise ParseFailedError(problems.too_much_inside())
    if media_type == filetypes.CSV:
        return _read_list(filetypes.decode_text(data), settings)
    if media_type == filetypes.MARKDOWN:
        source = MarkdownIt("commonmark").enable(["table", "strikethrough"])
        text, notes = source.render(filetypes.decode_text(data)), []
    else:
        text = _decode_page(data)
        notes = marks.notes_in(text[: filetypes.HEAD_BYTES])
    page = Markup(max_cells=settings.max_cells).read(text)
    notes += about_pictures(page.pictures)
    if page.cut_tables:
        notes.append(f"A table is longer than the limit of {settings.max_cells:,} cells.")
    return {"items": page.items, "fields": page.fields, "notes": notes}


def _decode_page(data: bytes) -> str:
    """A web page can name its own alphabet."""
    named = _CHARSET.search(data[: filetypes.HEAD_BYTES])
    if named is not None and not data.startswith((b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf")):
        try:
            return data.decode(named[1].decode("ascii"))
        except (LookupError, UnicodeDecodeError):
            pass  # It names the wrong one, or none that exists.
    return filetypes.decode_text(data)


def _read_list(text: str, settings: ReadSettings) -> dict[str, Any]:
    try:
        shape: Any = csv.Sniffer().sniff(text[:20_000], delimiters=",;\t|")
    except csv.Error:
        shape = csv.excel
    rows = csv.reader(io.StringIO(text), shape)
    notes = []
    try:
        kept = list(islice(rows, settings.max_rows))
        if next(rows, None) is not None:
            notes.append(
                f"The file has more rows than the limit. "
                f"The first {settings.max_rows:,} rows were read."
            )
    except csv.Error as error:
        raise ParseFailedError(problems.not_parsed()) from error
    kept = [row for row in kept if any(cell.strip() for cell in row)]
    return {"items": [an_item("table", table=plain_table(kept))] if kept else [], "notes": notes}
