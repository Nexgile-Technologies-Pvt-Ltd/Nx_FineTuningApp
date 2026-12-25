from __future__ import annotations

import io

import pytest

from nx_engine.modules.sources import filetypes as ft
from nx_engine.modules.sources.problems import ProblemCode
from nx_engine.modules.sources.tests import samples

DRM = ("EncryptedPackage", "\x06DataSpaces", "DRMEncryptedTransform")


@pytest.mark.parametrize(
    ("name", "data", "expected"),
    [
        ("a.pdf", samples.pdf(), ft.PDF),
        ("a.docx", samples.office("docx"), ft.DOCX),
        ("a.docm", samples.office("docm"), ft.DOCX),
        ("a.xlsx", samples.office("xlsx"), ft.XLSX),
        ("a.pptx", samples.office("pptx"), ft.PPTX),
        ("a.png", samples.png(), ft.PNG),
        ("a.jpg", b"\xff\xd8\xff\xe0 picture", ft.JPEG),
        ("a.tif", b"II*\0 picture", ft.TIFF),
        ("a.webp", b"RIFF\x10\0\0\0WEBPVP8 ", ft.WEBP),
        ("a.html", b"<!DOCTYPE html><p>Hello", ft.HTML),
        ("a.html", b"\xef\xbb\xbf\n<!-- note --><html>", ft.HTML),
        ("a.txt", "Grüße".encode(), ft.TEXT),
        ("a.txt", "Grüße".encode("cp1252"), ft.TEXT),
        ("a.txt", "Grüße".encode("utf-16"), ft.TEXT),
        ("a.md", b"# Title", ft.MARKDOWN),
        ("a.csv", b"a;b\n1;2", ft.CSV),
        ("notes", b"no extension at all", ft.TEXT),
        ("a.zip", samples.zip_file({"x.txt": b"x"}), ft.ZIP),
        ("a.zip", samples.zip_file({}), ft.ZIP),
        ("a.tar", samples.tar_file({"x.txt": b"x"}, mode="w"), ft.TAR),
        ("a.tgz", samples.tar_file({"x.txt": b"x"}), ft.GZIP),
        # The name is wrong, and the content decides.
        ("report.docx", samples.pdf(), ft.PDF),
        ("report.pdf", samples.office("docx"), ft.DOCX),
        ("photo.txt", samples.png(), ft.PNG),
        ("scan.pdf", b"just words", ft.TEXT),
        ("page.txt", b"<html><body>", ft.HTML),
    ],
)
def test_content_decides_the_type(name: str, data: bytes, expected: str) -> None:
    detected = ft.detect(io.BytesIO(data), name)
    assert detected.problem is None
    assert detected.media_type == expected


@pytest.mark.parametrize(
    ("name", "data", "code", "words"),
    [
        ("a.pdf", b"", ProblemCode.EMPTY, "empty"),
        ("a.pdf", samples.pdf(password="x"), ProblemCode.PASSWORD, "password"),
        ("a.pdf", b"%PDF-1.7 and then nothing", ProblemCode.DAMAGED, "damaged"),
        ("a.docx", samples.ole("EncryptedPackage"), ProblemCode.PASSWORD, "password"),
        ("a.docx", samples.ole(*DRM), ProblemCode.PROTECTED, "label"),
        ("a.pfile", b".pfile\x03\0\0\0", ProblemCode.PROTECTED, "label"),
        ("a.docx", b"PK\x03\x04 cut off", ProblemCode.DAMAGED, "damaged"),
        ("a.doc", samples.ole("WordDocument"), ProblemCode.UNSUPPORTED, "Word 97"),
        ("a.xls", samples.ole("Workbook"), ProblemCode.UNSUPPORTED, "Excel 97"),
        ("a.ppt", samples.ole("PowerPoint Document"), ProblemCode.UNSUPPORTED, "PowerPoint 97"),
        ("a.xlsb", samples.office("xlsb"), ProblemCode.UNSUPPORTED, "xlsb"),
        ("a.rtf", b"{\\rtf1 text}", ProblemCode.UNSUPPORTED, "RTF"),
        ("a.exe", b"MZ\x90\0", ProblemCode.UNSUPPORTED, "program"),
        ("a.mp4", b"\0\0\0\x20ftypisom", ProblemCode.UNSUPPORTED, "video"),
        ("a.json", b'{"messages": []}', ProblemCode.UNSUPPORTED, "JSON"),
        ("a.bin", b"\x01\x02\x03", ProblemCode.UNSUPPORTED, "binary"),
    ],
)
def test_each_unreadable_file_has_its_own_message(
    name: str, data: bytes, code: ProblemCode, words: str
) -> None:
    problem = ft.detect(io.BytesIO(data), name).problem
    assert problem is not None
    assert problem.code is code
    assert words in problem.message
    assert problem.next_step


def test_name_is_only_a_guess_for_the_preview() -> None:
    assert ft.guess_from_name("Report.PDF") == ft.PDF
    assert ft.guess_from_name("no extension") == ft.UNKNOWN


def test_wrong_bytes_are_marked_and_not_dropped() -> None:
    assert ft.decode_text(b"caf\xc3\xa9") == "café"
    assert ft.decode_text(b"caf\xe9") == "café"
    assert ft.decode_text(b"a\x81\xffb") == "a\ufffdÿb"
