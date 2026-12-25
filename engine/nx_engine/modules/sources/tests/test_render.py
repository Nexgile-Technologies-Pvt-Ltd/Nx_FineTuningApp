"""Pictures of pages, drawn from the made-up documents."""

from __future__ import annotations

import io
import struct
import zlib
from pathlib import Path

import pypdfium2 as pdfium  # type: ignore[import-untyped]

from nx_engine.modules.sources.render import render_pdf_page

DOCUMENTS = Path(__file__).parents[5] / "fixtures" / "sources" / "documents"


def test_the_picture_of_a_form_shows_what_was_filled_in() -> None:
    [form] = DOCUMENTS.glob("*form*.pdf")
    with_fields = render_pdf_page(io.BytesIO(form.read_bytes()), 1, 600)
    document = pdfium.PdfDocument(form)
    # Drawn without its form, the same page has empty fields.
    without = document[0].render(scale=600 / document[0].get_width(), may_draw_forms=False)
    without_data = bytes(without.buffer)
    document.close()
    assert with_fields.width == 600
    assert dark(with_fields.data) > sum(value < 128 for value in without_data[::3]) + 100


def dark(png: bytes) -> int:
    """Counts dark pixels, without an imaging library."""
    width, height, _, colour = struct.unpack(">IIBB", png[16:26])
    start = png.index(b"IDAT")
    [length] = struct.unpack(">I", png[start - 4 : start])
    rows = zlib.decompress(png[start + 4 : start + 4 + length])
    channels = {0: 1, 2: 3, 6: 4}[colour]
    line = width * channels + 1
    return sum(
        value < 128
        for row in range(height)
        for value in rows[row * line + 1 : (row + 1) * line : channels]
    )
