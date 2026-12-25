"""The engine for looking at the screens for doubtful documents. Everything is real, but a small
stand-in reads the PDF files, because the document reader is an add-on pack.
`apps/desktop/e2e/sources.browser.ts` starts it, and you can too:

    uv run python -m nx_engine.modules.sources.tests.review_server --data-dir <empty folder>

It speaks the same protocol as `python -m nx_engine`, and puts made-up files in the folder that
`NX_SAMPLE_FILES` names.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import BinaryIO

from nx_engine import __main__ as engine
from nx_engine.contracts.sources import Box, PageMethod, PassageKind, Table, TableCell
from nx_engine.modules.sources import wiring
from nx_engine.modules.sources.parsers import ParseFailedError, ReadSettings
from nx_engine.modules.sources.parsing import ParserByType
from nx_engine.modules.sources.parsing.simple import SimpleParser
from nx_engine.modules.sources.problems import damaged
from nx_engine.modules.sources.readers import ReaderKind
from nx_engine.modules.sources.reading import (
    PartDraft,
    PassageDraft,
    Reading,
    ReadPage,
    assemble,
    table_text,
)

from . import samples

WIDTH, HEIGHT = 612, 792
LINE = 24


def page(
    *lines: str, confidence: float | None = 1.0, misread: Mapping[str, str] | None = None
) -> bytes:
    """One page with its lines. `misread` is what the stand-in reads instead of the right words,
    as long as it does not read the page as a picture."""
    note = json.dumps({"confidence": confidence, "misread": dict(misread or {})})
    drawn = [
        f"BT /F1 13 Tf 1 0 0 1 72 {HEIGHT - 72 - LINE * at} Tm ({line}) Tj ET"
        for at, line in enumerate(lines)
    ]
    return "\n".join([f"% {note}", *drawn]).encode()


class SampleReader:
    """Reads the files that `page` makes. A line with `|` is the row of a table."""

    def __init__(self) -> None:
        self._plain = SimpleParser()

    def name(self, media_type: str, settings: ReadSettings) -> str:
        return "sample reader 1"

    def parse(
        self,
        file: BinaryIO,
        media_type: str,
        digest: str,
        settings: ReadSettings,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Reading:
        if media_type != "application/pdf":
            return self._plain.parse(file, media_type, digest, settings, should_stop)
        file.seek(0)
        streams = re.findall(rb"stream\n(% .*?)\nendstream", file.read(), re.DOTALL)
        if not streams:
            raise ParseFailedError(damaged())
        pages, drafts = [], []
        for number, stream in enumerate(streams, start=1):
            note, _, drawn = stream.decode().partition("\n")
            said = json.loads(note.removeprefix("% "))
            sure = 0.97 if settings.force_ocr else said["confidence"]
            pages.append(ReadPage(number, WIDTH, HEIGHT, PageMethod.OCR, sure))
            for old, new in {} if settings.force_ocr else said["misread"].items():
                drawn = drawn.replace(old, new)
            drafts += _passages(number, re.findall(r"\((.*)\) Tj", drawn), sure)
        return assemble(drafts, pages, parser="sample reader 1", digest=digest)


def _passages(number: int, lines: Sequence[str], sure: float | None) -> list[PassageDraft]:
    drafts, rows = [], [at for at, line in enumerate(lines) if "|" in line]
    for at, line in enumerate(lines):
        if at in rows[1:]:
            continue
        last = rows[-1] if at in rows else at
        box = Box(66 / WIDTH, (56 + LINE * at) / HEIGHT, 540 / WIDTH, (76 + LINE * last) / HEIGHT)
        if at in rows:
            cells = [[cell.strip() for cell in lines[row].split("|")] for row in rows]
            table = Table(
                len(cells),
                len(cells[0]),
                tuple(
                    TableCell(row, column, text, is_header=row == 0)
                    for row, texts in enumerate(cells)
                    for column, text in enumerate(texts)
                ),
            )
            part = PartDraft(number, box, table_text(table))
            drafts.append(PassageDraft(PassageKind.TABLE, [part], confidence=sure, table=table))
        else:
            kind = PassageKind.HEADING if at == 0 else PassageKind.PARAGRAPH
            level = 1 if at == 0 else None
            part = PartDraft(number, box, line)
            drafts.append(PassageDraft(kind, [part], level=level, confidence=sure))
    return drafts


def files() -> dict[str, bytes]:
    """All names, rules and amounts are made up."""
    claims = [
        page(
            "Claims after a storm",
            "Send the claim within 14 days.",
            "Damage | Paid up to",
            "Roof | 5000 EUR",
            "Fence | 800 EUR",
            confidence=0.62,
            misread={"14 days": "l4 days", "5000 EUR": "S000 EUR"},
        ),
        page("Contact", "Write to the claims desk of Sample Mutual.", confidence=0.9),
    ]
    fax = page(
        "Water damage",
        "Close the main valve first.",
        confidence=None,
        misread={"Close the main valve": "C1ose tne ma1n va1ve"},
    )
    found = {
        "claims.pdf": samples.pdf_of(claims),
        "travel.pdf": samples.pdf_of(
            [page("Travel cover", "A cancelled trip is paid back once.", confidence=0.74)]
        ),
        "fax.pdf": samples.pdf_of([fax]),
        "tariff-2009.pdf": samples.pdf_of(
            [page("Tariff of 2009", "This tariff is not sold any more.", confidence=0.7)]
        ),
        "letter.pdf": samples.pdf(("This page has no line that the stand-in reads.",)),
        "opening-hours.txt": b"The claims desk is open from 8 to 17.",
    }
    for number in range(1, 7):
        lines = (f"Letter {number}", f"Sample Mutual thanks you for letter {number}.")
        found[f"letter-{number}.pdf"] = samples.pdf_of([page(*lines, confidence=0.66)])
    return found


def main() -> int:
    folder = Path(os.environ["NX_SAMPLE_FILES"])
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files().items():
        (folder / name).write_bytes(content)
    os.environ["NX_ALLOW_FAKES"] = "1"
    vars(wiring)["ParserByType"] = lambda readers: ParserByType(
        {**readers, ReaderKind.DOCUMENTS: SampleReader()}
    )
    return engine.main()


if __name__ == "__main__":
    sys.exit(main())
