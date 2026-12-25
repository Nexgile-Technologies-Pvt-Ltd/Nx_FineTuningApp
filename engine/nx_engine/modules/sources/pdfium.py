"""The one place that calls PDFium.

PDFium is not safe to use from several threads at once, so every call holds
``LOCK``. See https://pypdfium2.readthedocs.io/en/stable/python_api.html
(checked with pypdfium2 5.16.0).
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import BinaryIO

import pypdfium2  # type: ignore[import-untyped]
import pypdfium2.raw as pdfium_c  # type: ignore[import-untyped]

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.problems import Problem

LOCK = threading.RLock()


@contextmanager
def open_pdf(file: BinaryIO) -> Iterator[pypdfium2.PdfDocument]:
    """Holds the lock until the document is closed again. Keep the work short."""
    with LOCK:
        file.seek(0)
        document = pypdfium2.PdfDocument(file)
        try:
            yield document
        finally:
            document.close()


def pdf_problem(file: BinaryIO) -> Problem | None:
    """Opens the file without a password, and says why that did not work."""
    try:
        with open_pdf(file) as document:
            if len(document) == 0:
                return problems.damaged("The PDF has no pages.")
    except pypdfium2.PdfiumError as error:
        if error.err_code == pdfium_c.FPDF_ERR_PASSWORD:
            return problems.password()
        if error.err_code == pdfium_c.FPDF_ERR_SECURITY:
            return problems.protected()
        return problems.damaged("The PDF is damaged and cannot be opened.")
    return None
