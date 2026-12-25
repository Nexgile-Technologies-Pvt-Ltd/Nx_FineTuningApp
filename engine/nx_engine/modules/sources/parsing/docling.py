"""Reads every type of document with Docling, in a program of its own.

Docling with its models is about two gigabytes, so it arrives as an add-on pack (E15.2). It runs
outside the engine: a harmful file can only stop the reader, never the app. See
``docs/decisions/E08.5.md``.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import shutil
import threading
import time
import zipfile
from collections.abc import Callable, Sequence
from itertools import islice
from pathlib import Path
from tempfile import mkdtemp
from typing import Any, BinaryIO, Protocol

from nx_engine.modules.sources import filetypes, marks, problems
from nx_engine.modules.sources.parsers import (
    ParseFailedError,
    ParserBrokenError,
    ParserMissingError,
    ParseStoppedError,
    ReadSettings,
)
from nx_engine.modules.sources.parsing.structure import build
from nx_engine.modules.sources.reading import Reading

log = logging.getLogger(__name__)

RULES = 2
"""Goes up when the rules in this module give another text for the same file."""
READER = Path(__file__).with_name("reader") / "worker.py"
READER_LOG = "reader.log"
PAGE_SECONDS = 15
"""Each finished step on a page gives the reader this much more time (proposed)."""
MAX_UNPACKED = 2 * 1024**3
"""An Office file is a ZIP archive, and a small one can hold far too much (proposed)."""

_KINDS = {
    filetypes.PDF: ("pdf", ".pdf"),
    filetypes.DOCX: ("docx", ".docx"),
    filetypes.XLSX: ("xlsx", ".xlsx"),
    filetypes.PPTX: ("pptx", ".pptx"),
    filetypes.HTML: ("html", ".html"),
    filetypes.MARKDOWN: ("md", ".md"),
    filetypes.CSV: ("csv", ".csv"),
    filetypes.TIFF: ("tiff", ".tiff"),
    filetypes.PNG: ("picture", ".png"),
    filetypes.JPEG: ("picture", ".jpg"),
    filetypes.BMP: ("picture", ".bmp"),
    filetypes.WEBP: ("picture", ".webp"),
}


class Program(Protocol):
    """A started program. ``PackProgram`` of the compute contract is one."""

    def is_running(self) -> bool: ...

    def end(self) -> bool: ...


class ReaderPack(Protocol):
    """Where the reader comes from: an installed pack, or a folder of a developer."""

    def version(self) -> str | None:
        """None when it is not installed."""
        ...

    def start(self, arguments: Sequence[str], folder: Path, log: Path) -> Program:
        """``arguments`` go to Python. ``{models}`` in them is the folder of the models."""
        ...


class DoclingParser:
    """Holds one running reader. Files are read one after the other."""

    def __init__(
        self,
        pack: ReaderPack,
        store_image: Callable[[BinaryIO], str],
        *,
        threads: int | None = None,
    ) -> None:
        self._pack = pack
        self._store_image = store_image
        self._threads = threads or max(1, min(8, (os.cpu_count() or 2) - 1))
        self._lock = threading.Lock()
        self._program: Program | None = None
        self._folder: Path | None = None
        self._count = 0

    def is_installed(self) -> bool:
        return self._pack.version() is not None

    def name(self, media_type: str, settings: ReadSettings) -> str:
        version = self._pack.version()
        return f"Document reader {version}, rules {RULES}" if version else "none"

    def parse(
        self,
        file: BinaryIO,
        media_type: str,
        digest: str,
        settings: ReadSettings,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Reading:
        if media_type not in _KINDS or self._pack.version() is None:
            raise ParserMissingError(media_type)
        kind, ending = _KINDS[media_type]
        with self._lock:
            folder = self._working_folder()
            self._count += 1
            name = f"{self._count:06}"
            try:
                source = folder / f"{name}{ending}"
                notes = _write(file, source, media_type, settings)
                job = {
                    "file": str(source),
                    "kind": kind,
                    "languages": list(settings.languages),
                    "force_ocr": settings.force_ocr,
                    "max_pages": settings.max_pages,
                    "max_rows": settings.max_rows,
                    "max_cells": settings.max_cells,
                }
                found = self._ask(folder, name, job, settings.seconds, should_stop)
                images = [self._keep_image(Path(path)) for path in found.get("images", ())]
            finally:
                for path in folder.glob(f"{name}*"):
                    path.unlink(missing_ok=True)
        found["notes"] = [*notes, *found["notes"]]
        return build(
            found,
            parser=self.name(media_type, settings),
            digest=digest,
            image_digests=images,
        )

    def close(self) -> None:
        with self._lock:
            self._end()
            if self._folder is not None:
                shutil.rmtree(self._folder, ignore_errors=True)
                self._folder = None

    def _keep_image(self, path: Path) -> str:
        with path.open("rb") as picture:
            return self._store_image(picture)

    def _working_folder(self) -> Path:
        if self._folder is None or not self._folder.is_dir():
            self._folder = Path(mkdtemp(prefix="nx-reader-"))
        return self._folder

    def _start(self, folder: Path) -> Program:
        arguments = [
            *("-I", str(READER), "--folder", str(folder)),
            *("--models", "{models}", "--threads", str(self._threads)),
        ]
        self._program = self._pack.start(arguments, folder, folder / READER_LOG)
        return self._program

    def _end(self) -> None:
        if self._program is not None:
            self._program.end()
            self._program = None

    def _ask(
        self,
        folder: Path,
        name: str,
        job: dict[str, Any],
        seconds: int,
        should_stop: Callable[[], bool],
    ) -> dict[str, Any]:
        result, pages = folder / f"{name}.result.json", folder / f"{name}.pages"
        waiting = folder / f"{name}.job.json"
        _put(waiting, job)
        program, starts = self._program, 0
        if program is None or not program.is_running():
            program, starts = self._start(folder), 1
        started, pause = time.monotonic(), 0.005
        while not result.exists():
            if should_stop():
                self._end()
                raise ParseStoppedError
            if not program.is_running() and not result.exists():
                if not waiting.exists():
                    raise ParseFailedError(problems.reader_stopped())
                if starts:
                    log.error("The document reader does not start:\n%s", _tail(folder / READER_LOG))
                    raise ParserBrokenError
                # It had been idle for long and ended just before it saw this file.
                program, starts = self._start(folder), 1
            done = pages.stat().st_size if pages.exists() else 0
            if time.monotonic() - started > seconds + PAGE_SECONDS * done:
                self._end()
                raise ParseFailedError(problems.took_too_long())
            time.sleep(pause)
            pause = min(0.2, pause * 1.2)
        found: dict[str, Any] = json.loads(result.read_text(encoding="utf-8"))
        if reason := found.get("failed"):
            log.warning("The document reader gave up with %s", reason)
            raise ParseFailedError(problems.not_parsed())
        return found


def _tail(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")[-2000:] if path.exists() else ""


def _put(path: Path, value: object) -> None:
    """The reader sees the file only when it is complete."""
    part = path.with_suffix(".part")
    part.write_text(json.dumps(value), encoding="utf-8")
    part.rename(path)


def _write(file: BinaryIO, target: Path, media_type: str, settings: ReadSettings) -> list[str]:
    """Copies the file for the reader. Returns what was left out."""
    file.seek(0)
    if media_type in {filetypes.DOCX, filetypes.XLSX, filetypes.PPTX}:
        with zipfile.ZipFile(file) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_UNPACKED:
                raise ParseFailedError(problems.too_much_inside())
        file.seek(0)
    if media_type not in {filetypes.CSV, filetypes.MARKDOWN}:
        with target.open("wb") as copy:
            shutil.copyfileobj(file, copy)
        if media_type != filetypes.HTML:
            return []
        file.seek(0)
        return marks.notes_in(filetypes.decode_text(file.read(filetypes.HEAD_BYTES)))
    text, notes = filetypes.decode_text(file.read()), []
    if media_type == filetypes.CSV:
        lines = text.splitlines(keepends=True)
        rows = csv.reader(io.StringIO(text))
        try:
            for _ in islice(rows, settings.max_rows):
                pass
        except csv.Error:
            pass  # Docling has its own reader and says whether the file can be used.
        if rows.line_num < len(lines):
            text = "".join(lines[: rows.line_num])
            notes.append(
                f"The file has more rows than the limit. "
                f"The first {settings.max_rows:,} rows were read."
            )
    target.write_text(text, encoding="utf-8", newline="")
    return notes
