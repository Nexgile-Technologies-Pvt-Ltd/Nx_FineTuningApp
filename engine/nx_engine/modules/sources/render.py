"""Pictures of pages, made on demand from the stored file."""

from __future__ import annotations

import struct
import zlib
from typing import BinaryIO

from nx_engine.contracts.sources import PageImage
from nx_engine.modules.sources.pdfium import open_pdf

MAX_WIDTH = 4000
_MAX_PIXELS = 40_000_000
_PNG_START = b"\x89PNG\r\n\x1a\n"


def render_pdf_page(file: BinaryIO, number: int, width: int) -> PageImage:
    """Page ``number``, counted from 1, as a reader sees it with its rotation."""
    with open_pdf(file) as document:
        document.init_forms()  # Without this, the fields of a form stay empty.
        page = document[number - 1]
        page_width, page_height = page.get_size()
        scale = min(width, MAX_WIDTH) / page_width
        # A page can be a strip that is thousands of times longer than wide.
        scale = min(scale, (_MAX_PIXELS / (page_width * page_height)) ** 0.5)
        bitmap = page.render(scale=scale, rev_byteorder=True, prefer_bgrx=False)
        rows, columns, stride = bitmap.height, bitmap.width, bitmap.stride
        channels, data = bitmap.n_channels, bytes(bitmap.buffer)
    return PageImage(_png(data, columns, rows, stride, channels), "image/png", columns, rows)


def _png(data: bytes, width: int, height: int, stride: int, channels: int) -> bytes:
    """PNG needs nothing but zlib, so this saves the engine an imaging library."""
    colour_type = {1: 0, 3: 2, 4: 6}[channels]
    used = width * channels
    lines = b"".join(b"\0" + data[row * stride : row * stride + used] for row in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, colour_type, 0, 0, 0)
    return (
        _PNG_START
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(lines, 6))
        + _chunk(b"IEND", b"")
    )


def _chunk(kind: bytes, data: bytes) -> bytes:
    body = kind + data
    return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))
