"""Reads documents for the engine, one after the other.

    python -I worker.py --folder <folder> --models <folder> --threads <number>

The engine and this program speak through files in the folder. For the file with the name N:

    N.job.json      the engine: {"file": "...", "kind": "pdf", "languages": ["en"], ...}
    N.pages         this program: one more byte each time that something on a page is done
    N.result.json   this program: what was found, or {"failed": "<type of the error>"}
    N.<other>       files that belong to the result, such as pictures of the pages

A document can be made to do harm. So this program has no network, starts no other program, opens
no Python pickle, and gets no secret. The engine ends it when a file takes too long. It ends by
itself when it had nothing to do for a while.
"""

# mypy: disable-error-code="import-not-found,import-untyped,misc,no-any-return"

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from collections.abc import Sequence
from pathlib import Path
from typing import Any

IDLE_SECONDS = 60
"""The models need about two gigabytes of memory, so they do not stay for long (proposed)."""

FORBIDDEN = (
    "socket.connect",
    "socket.getaddrinfo",
    "socket.gethostbyname",
    "socket.sendto",
    "subprocess.Popen",
    "os.system",
    "os.exec",
    "os.posix_spawn",
    "os.startfile",
    "pickle.find_class",
)


def _guard(event: str, _: Any) -> None:
    if event in FORBIDDEN:
        raise PermissionError(f"{event} is not allowed while a document is read")


class Worker:
    def __init__(self, models: Path, threads: int) -> None:
        import convert
        import ocr
        import office
        import pages
        import torch

        torch.set_num_threads(threads)
        ocr.prepare()
        self._convert, self._ocr, self._office, self._pages = convert, ocr, office, pages
        self._models, self._threads = models, threads
        self._other = convert.other_converter()
        self._readers: dict[str, Any] = {}
        self._pdf: dict[str, Any] = {}

    def read(self, name: str, job: dict[str, Any], folder: Path) -> dict[str, Any]:
        source = Path(job["file"])
        if job["kind"] in {"pdf", "picture", "tiff"}:
            return self._read_pages(name, job, source, folder)
        notes: list[str] = []
        fields: list[dict[str, Any]] = []
        if job["kind"] == "xlsx":
            shorter = folder / f"{name}.shorter.xlsx"
            source, notes = self._office.limit_sheets(
                source, shorter, job["max_rows"], job["max_cells"]
            )
        elif job["kind"] == "docx":
            fields = self._office.word_fields(source)
        elif job["kind"] == "html":
            fields = self._office.web_fields(source)
        result = self._convert.convert_other(self._other, source)
        return {**result, "notes": notes + result["notes"], "fields": fields}

    def _read_pages(
        self, name: str, job: dict[str, Any], source: Path, folder: Path
    ) -> dict[str, Any]:
        limit, fields, images = job["max_pages"], [], []
        count = None
        if job["kind"] == "pdf":
            fields = self._office.pdf_fields(source, limit)
        else:
            target = folder / f"{name}.pictures.pdf"
            count, images = self._pages.pictures_to_pdf(
                source, target, limit, save=job["kind"] == "tiff"
            )
            source = target
        with (folder / f"{name}.pages").open("ab", buffering=0) as pages_done:

            def finished() -> None:
                pages_done.write(b".")

            known = [
                name for name in job["languages"] if self._ocr.is_supported(name, self._models)
            ]
            # Pages with their own text can be read without a model for their language.
            language = self._choose_language(source, known or ["en"])
            checks, pages = self._pages.check_pages(
                source, self._reader(language), limit, force=job["force_ocr"], finished=finished
            )
            count = count or pages
            if count > limit or any(check.as_picture for check in checks):
                target = folder / f"{name}.changed.pdf"
                self._pages.replace_pages(source, checks, target)
                source = target
            if language not in self._pdf:
                self._pdf = {
                    language: self._convert.pdf_converter(self._models, language, self._threads)
                }
            result = self._convert.convert_pdf(
                self._pdf[language], source, checks, fields, finished
            )
        if not known:
            _doubt_ocr(result["pages"], checks, ", ".join(job["languages"]))
        if count > limit:
            result["notes"].append(
                f"The file has {count:,} pages. The first {limit:,} were read, which is the limit."
            )
        return {**result, "fields": fields, "images": images}

    def _reader(self, language: str) -> Any:
        if language not in self._readers:
            self._readers[language] = self._ocr.Reader(self._models, language)
        return self._readers[language]

    def _choose_language(self, source: Path, languages: list[str]) -> str:
        """The OCR models know one group of languages each. The one that reads a page best is used."""
        if len(languages) == 1:
            return languages[0]
        return self._pages.best_language(source, [self._reader(name) for name in languages])


def _doubt_ocr(pages: list[dict[str, Any]], checks: Sequence[Any], languages: str) -> None:
    for page, check in zip(pages, checks, strict=False):
        # A model for other letters may find nothing at all. The page is not empty then.
        is_unread = page["method"] == "none" and check.has_picture
        if page["method"] in {"ocr", "mixed"} or is_unread:
            page["confidence"] = 0.0
            page["note"] = (
                f"This page is a picture, and there is no OCR model for its language ({languages})."
            )


def next_job(folder: Path) -> Path | None:
    until = time.monotonic() + IDLE_SECONDS
    pause = 0.005
    while time.monotonic() < until:
        if waiting := sorted(folder.glob("*.job.json")):
            return waiting[0]
        time.sleep(pause)
        pause = min(0.2, pause * 1.2)
    return None


def main() -> None:
    options = argparse.ArgumentParser()
    options.add_argument("--folder", type=Path, required=True)
    options.add_argument("--models", type=Path, required=True)
    options.add_argument("--threads", type=int, default=2)
    chosen = options.parse_args()
    sys.path.insert(0, str(Path(__file__).parent))
    worker = Worker(chosen.models, chosen.threads)
    sys.addaudithook(_guard)
    while (file := next_job(chosen.folder)) is not None:
        job = json.loads(file.read_text(encoding="utf-8"))
        name = file.name.removesuffix(".job.json")
        file.unlink()
        try:
            result = worker.read(name, job, chosen.folder)
        except Exception as error:
            traceback.print_exc()
            # The message of a library can hold words from the document, so only the type is told.
            result = {"failed": type(error).__name__}
        part = chosen.folder / f"{name}.part"
        part.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        part.rename(chosen.folder / f"{name}.result.json")


if __name__ == "__main__":
    main()
