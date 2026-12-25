"""Makes small files of each kind. All content is made up."""

from __future__ import annotations

import io
import struct
import tarfile
import zipfile
import zlib
from collections.abc import Mapping, Sequence

_CONTENT_TYPES = (
    '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/'
    'content-types"><Override PartName="/{part}" ContentType="application/{kind}"/></Types>'
)
_OFFICE = {
    "docx": (
        "word/document.xml",
        "vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
    ),
    "docm": ("word/document.xml", "vnd.ms-word.document.macroEnabled.main+xml"),
    "xlsx": (
        "xl/workbook.xml",
        "vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml",
    ),
    "xlsb": ("xl/workbook.bin", "vnd.ms-excel.sheet.binary.macroEnabled.main"),
    "pptx": (
        "ppt/presentation.xml",
        "vnd.openxmlformats-officedocument.presentationml.presentation.main+xml",
    ),
}


def pdf(pages: Sequence[str] = ("Made-up text.",), *, password: str | None = None) -> bytes:
    """A small, valid PDF with one line of text on each page."""
    lines = [f"BT /F1 12 Tf 72 720 Td ({_escape(text)}) Tj ET" if text else "" for text in pages]
    return _pdf([line.encode() for line in lines], password)


def pdf_of(contents: Sequence[bytes]) -> bytes:
    """A PDF whose pages are drawn with these commands. The letters are in the font `F1`."""
    return _pdf(contents)


def scan(pages: int = 1) -> bytes:
    """A PDF whose pages are one grey picture each, with no text behind it."""
    return _pdf([b"q 612 0 0 792 0 0 cm BI /W 1 /H 1 /CS /G /BPC 8 ID \x80 EI Q"] * pages)


def _pdf(contents: Sequence[bytes], password: str | None = None) -> bytes:
    count = len(contents)
    kids = " ".join(f"{4 + 2 * n} 0 R" for n in range(count))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {count} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for number, content in enumerate(contents):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {5 + 2 * number} 0 R "
            "/Resources << /Font << /F1 3 0 R >> >> >>".encode()
        )
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content))
    trailer = b"/Root 1 0 R"
    if password is not None:
        # A standard security handler whose check values fit no password.
        objects.append(
            b"<< /Filter /Standard /V 1 /R 2 /P -4 /O <%s> /U <%s> >>" % (b"11" * 32, b"22" * 32)
        )
        trailer += b" /Encrypt %d 0 R /ID [<00><00>]" % len(objects)
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, body))
    start = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    size = len(objects) + 1
    out.write(b"trailer\n<< /Size %d %s >>\nstartxref\n%d\n%%%%EOF\n" % (size, trailer, start))
    return out.getvalue()


def office(kind: str, text: str = "Made-up text.") -> bytes:
    """Enough of an Office file to be recognised. It does not open in Office."""
    part, content_type = _OFFICE[kind]
    return zip_file(
        {
            "[Content_Types].xml": _CONTENT_TYPES.format(part=part, kind=content_type).encode(),
            part: f"<text>{text}</text>".encode(),
        }
    )


def ole(*stream_names: str) -> bytes:
    """An older Office file, reduced to its header and its list of streams."""
    entries = b"".join(
        (name + "\0").encode("utf-16-le").ljust(64, b"\0") + b"\0" * 64
        for name in ("Root Entry", *stream_names)
    )
    return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1".ljust(512, b"\0") + entries.ljust(512, b"\0")


def zip_file(files: Mapping[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


def tar_file(files: Mapping[str, bytes], *, mode: str = "w:gz") -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode) as archive:  # type: ignore[call-overload]
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return out.getvalue()


def png(width: int = 4, height: int = 4) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    rows = zlib.compress((b"\0" + b"\xff" * width) * height)
    header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    start = b"\x89PNG\r\n\x1a\n"
    return start + chunk(b"IHDR", header) + chunk(b"IDAT", rows) + chunk(b"IEND", b"")


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
