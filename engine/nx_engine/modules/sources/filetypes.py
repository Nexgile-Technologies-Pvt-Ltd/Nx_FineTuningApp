"""Finds the real type of a file from its content.

The file name is only a hint, and only between kinds of plain text, where the
content does not tell Markdown from CSV. A PDF named ``report.docx`` is a PDF.
"""

from __future__ import annotations

import codecs
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import BinaryIO

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.pdfium import pdf_problem
from nx_engine.modules.sources.problems import Problem

HEAD_BYTES = 64 * 1024

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"
HTML = "text/html"
TEXT = "text/plain"
MARKDOWN = "text/markdown"
CSV = "text/csv"
PNG = "image/png"
JPEG = "image/jpeg"
TIFF = "image/tiff"
BMP = "image/bmp"
WEBP = "image/webp"
ZIP = "application/zip"
TAR = "application/x-tar"
GZIP = "application/gzip"
UNKNOWN = "application/octet-stream"

IMAGES = frozenset({PNG, JPEG, TIFF, BMP, WEBP})
ARCHIVES = frozenset({ZIP, TAR, GZIP})
READABLE = frozenset({PDF, DOCX, XLSX, PPTX, HTML, TEXT, MARKDOWN, CSV}) | IMAGES

#: What people call each type.
LABELS = {
    PDF: "PDF",
    DOCX: "Word",
    XLSX: "Excel",
    PPTX: "PowerPoint",
    HTML: "Web page",
    TEXT: "Plain text",
    MARKDOWN: "Markdown",
    CSV: "CSV",
    PNG: "PNG image",
    JPEG: "JPEG image",
    TIFF: "TIFF image",
    BMP: "BMP image",
    WEBP: "WebP image",
    ZIP: "ZIP archive",
    TAR: "TAR archive",
    GZIP: "GZIP archive",
    UNKNOWN: "Unknown",
}

_BY_EXTENSION = {
    "pdf": PDF,
    "docx": DOCX,
    "docm": DOCX,
    "dotx": DOCX,
    "xlsx": XLSX,
    "xlsm": XLSX,
    "pptx": PPTX,
    "pptm": PPTX,
    "ppsx": PPTX,
    "html": HTML,
    "htm": HTML,
    "xhtml": HTML,
    "txt": TEXT,
    "text": TEXT,
    "log": TEXT,
    "md": MARKDOWN,
    "markdown": MARKDOWN,
    "csv": CSV,
    "tsv": CSV,
    "png": PNG,
    "jpg": JPEG,
    "jpeg": JPEG,
    "tif": TIFF,
    "tiff": TIFF,
    "bmp": BMP,
    "webp": WEBP,
    "zip": ZIP,
    "tar": TAR,
    "tgz": GZIP,
    "gz": GZIP,
}

_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", PNG),
    (b"\xff\xd8\xff", JPEG),
    (b"II*\x00", TIFF),
    (b"MM\x00*", TIFF),
    (b"II+\x00", TIFF),
    (b"MM\x00+", TIFF),
    (b"\x1f\x8b", GZIP),
)
_KNOWN_BUT_UNREADABLE = (
    (b"{\\rtf", "RTF document", None),
    (b"%!PS", "PostScript", "Save it as PDF, or exclude the file."),
    (b"Rar!\x1a\x07", "RAR archive", "Unpack it, or save it as ZIP."),
    (b"7z\xbc\xaf\x27\x1c", "7-Zip archive", "Unpack it, or save it as ZIP."),
    (b"GIF8", "GIF image", "Save it as PNG, or exclude the file."),
    (b"MZ", "Windows program", "Exclude the file."),
    (b"\x7fELF", "Linux program", "Exclude the file."),
    (b"SQLite format 3\x00", "database", "Exclude the file."),
    (b"ID3", "sound recording", "Exclude the file."),
    (b"RIFF", "sound or video recording", "Exclude the file."),
    (b"\x1aE\xdf\xa3", "video", "Exclude the file."),
)
_OFFICE_MAIN_PARTS = (
    (rb"wordprocessingml\.(?:document|template)\.main\+xml", DOCX),
    (rb"ms-word\.(?:document|template)\.macroEnabled(?:Template)?\.main\+xml", DOCX),
    (rb"spreadsheetml\.(?:sheet|template)\.main\+xml", XLSX),
    (rb"ms-excel\.(?:sheet|template)\.macroEnabled\.main\+xml", XLSX),
    (rb"presentationml\.(?:presentation|slideshow|template)\.main\+xml", PPTX),
    (rb"ms-powerpoint\.(?:presentation|slideshow|template)\.macroEnabled\.main\+xml", PPTX),
)
_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_OLE_ENTRY_BYTES = 128
_MAX_CONTENT_TYPES_BYTES = 1024 * 1024
_MAX_MIMETYPE_BYTES = 200
_HTML_START = re.compile(
    rb"\A\s*(?:<\?xml[^>]{0,200}\?>\s*)?(?:<!--.{0,2000}?-->\s*)*"
    rb"<(?:!doctype\s+html|html|head|body|title|meta|table|div|p|h[1-6]|br|style|script)[\s>/]",
    re.IGNORECASE | re.DOTALL,
)
_JSON_START = re.compile(rb"\A\s*(?:\{\s*[\"}]|\[\s*[\[{\"\]])")
_CONTROL = re.compile(rb"[\x00-\x08\x0e-\x1a\x1c-\x1f]")


@dataclass(frozen=True, slots=True)
class Detected:
    media_type: str
    problem: Problem | None = None

    @property
    def is_archive(self) -> bool:
        return self.media_type in ARCHIVES and self.problem is None


def label(media_type: str) -> str:
    return LABELS.get(media_type, media_type)


def guess_from_name(name: str) -> str:
    """Only for a preview, where no content was read yet."""
    return _BY_EXTENSION.get(_extension(name), UNKNOWN)


def detect(file: BinaryIO, name: str) -> Detected:
    """``file`` has to be seekable. It is read from the start, in parts."""
    file.seek(0)
    head = file.read(HEAD_BYTES)
    if not head:
        return Detected(UNKNOWN, problems.empty())
    if head.startswith(_OLE):
        return _detect_ole(file)
    if head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06"):
        return _detect_zip(file)
    if b"%PDF-" in head[:1024]:
        return Detected(PDF, pdf_problem(file))
    if head.startswith(b".pfile"):
        return Detected(UNKNOWN, problems.protected())
    for signature, media_type in _SIGNATURES:
        if head.startswith(signature):
            return Detected(media_type)
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return Detected(WEBP)
    if head.startswith(b"BM") and len(head) >= 18 and head[6:10] == b"\0\0\0\0":
        return Detected(BMP)
    if head[257:262] == b"ustar":
        return Detected(TAR)
    if head[4:8] == b"ftyp":
        return _unreadable("photo or video in a phone format", "Save it as JPEG or PNG.")
    for signature, what, next_step in _KNOWN_BUT_UNREADABLE:
        if head.startswith(signature):
            return _unreadable(what, next_step)
    return _detect_text(head, name)


def decode_text(data: bytes) -> str:
    """Text in UTF-8 or UTF-16, or else in the Windows code page for Western Europe.

    No character is dropped: an unknown byte becomes ``\ufffd``, which lowers the
    confidence of the document.
    """
    for bom, encoding in (
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF32_BE, "utf-32"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    ):
        if data.startswith(bom):
            return data.decode(encoding, errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def _detect_zip(file: BinaryIO) -> Detected:
    try:
        with zipfile.ZipFile(file) as archive:
            names = set(archive.namelist())
            if "[Content_Types].xml" in names:
                with archive.open("[Content_Types].xml") as part:
                    return _detect_office(part.read(_MAX_CONTENT_TYPES_BYTES))
            if "mimetype" in names:
                with archive.open("mimetype") as part:
                    kind = part.read(_MAX_MIMETYPE_BYTES).decode("ascii", "replace")
                if "opendocument" in kind:
                    return _unreadable("OpenDocument", "Save it as Word (.docx), Excel or PDF.")
                if "epub" in kind:
                    return _unreadable("e-book", "Save it as PDF, or exclude the file.")
            if any(name.endswith(".iwa") for name in names):
                return _unreadable("Apple Pages, Numbers or Keynote", "Export it as PDF.")
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError, ValueError):
        return Detected(ZIP, problems.damaged())
    return Detected(ZIP)


def _detect_office(content_types: bytes) -> Detected:
    for pattern, media_type in _OFFICE_MAIN_PARTS:
        if re.search(pattern, content_types, re.IGNORECASE):
            return Detected(media_type)
    if b"sheet.binary" in content_types:
        return _unreadable("binary Excel workbook (.xlsb)", "Save it as .xlsx.")
    if b"visio" in content_types.lower():
        return _unreadable("Visio drawing", "Save it as PDF.")
    return Detected(ZIP)


def _detect_ole(file: BinaryIO) -> Detected:
    names = set(_ole_names(file))
    if "EncryptedPackage" in names:
        # Both use the same container. A label is the case with its own transform.
        labelled = "DRMEncryptedTransform" in names or "DRMEncryptedDataSpace" in names
        return Detected(UNKNOWN, problems.protected() if labelled else problems.password())
    if "\tDRMContent" in names:
        return Detected(UNKNOWN, problems.protected())
    if "WordDocument" in names:
        return _unreadable("Word 97 to 2003 (.doc)", "Save it as .docx or PDF.")
    if names & {"Workbook", "Book"}:
        return _unreadable("Excel 97 to 2003 (.xls)", "Save it as .xlsx.")
    if "PowerPoint Document" in names:
        return _unreadable("PowerPoint 97 to 2003 (.ppt)", "Save it as .pptx or PDF.")
    if "__properties_version1.0" in names:
        return _unreadable("Outlook message", "Save it as PDF.")
    return _unreadable("older Office or Windows file")


_OLE_NAMES = (
    "EncryptedPackage",
    "DRMEncryptedTransform",
    "DRMEncryptedDataSpace",
    "\tDRMContent",
    "WordDocument",
    "Workbook",
    "Book",
    "PowerPoint Document",
    "__properties_version1.0",
)


def _ole_names(file: BinaryIO) -> Iterator[str]:
    """Names of streams in an OLE file.

    A directory entry takes 128 bytes, starts at a multiple of 128, and begins
    with its name in UTF-16. See [MS-CFB] 2.6.1:
    https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/
    """
    wanted = {(name + "\0").encode("utf-16-le"): name for name in _OLE_NAMES}
    file.seek(0)
    block_bytes = 8192 * _OLE_ENTRY_BYTES
    while block := file.read(block_bytes):
        for encoded, name in wanted.items():
            at = block.find(encoded)
            while at >= 0:
                if at % _OLE_ENTRY_BYTES == 0:
                    yield name
                    break
                at = block.find(encoded, at + 1)


def _detect_text(head: bytes, name: str) -> Detected:
    has_bom = head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE, codecs.BOM_UTF32_BE))
    if not has_bom and _CONTROL.search(head):
        return _unreadable("unknown binary format", "Exclude the file.")
    sample = decode_text(head).encode("utf-8") if has_bom else head.removeprefix(codecs.BOM_UTF8)
    if _HTML_START.match(sample):
        return Detected(HTML)
    if _JSON_START.match(sample):
        return _unreadable(
            "JSON data", "Import training data in Datasets instead, or exclude the file."
        )
    if sample.lstrip().startswith(b"<?xml"):
        return _unreadable("XML data", "Exclude the file.")
    hinted = guess_from_name(name)
    return Detected(hinted if hinted in (MARKDOWN, CSV) else TEXT)


def _unreadable(what: str, next_step: str | None = None) -> Detected:
    return Detected(UNKNOWN, problems.unsupported(what, next_step))


def _extension(name: str) -> str:
    return name.rpartition(".")[2].lower() if "." in name else ""
