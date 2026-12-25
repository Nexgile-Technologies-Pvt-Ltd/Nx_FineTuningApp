"""Reads some of the documents in ``fixtures/sources`` with the real document reader.

Needs Docling with its models, so it runs only where ``NX_DOCUMENT_READER`` names a folder with
both. All 50 documents are compared by ``measure.py``, and the result is published in
``docs/decisions/E08.5.md``.
"""

import io
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.sources import PageMethod, PassageKind
from nx_engine.modules.sources import filetypes
from nx_engine.modules.sources.parsers import ReadSettings
from nx_engine.modules.sources.parsing.docling import DoclingParser
from nx_engine.modules.sources.parsing.packs import DEVELOPER_FOLDER, DeveloperReader
from nx_engine.modules.sources.reading import Reading
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.measure import DOCUMENTS, compare

pytestmark = [
    pytest.mark.slow,
    pytest.mark.timeout(300),
    pytest.mark.skipif(
        not os.environ.get(DEVELOPER_FOLDER), reason=f"{DEVELOPER_FOLDER} names no folder"
    ),
]


_WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _runs(*texts: str) -> str:
    """Every second one is bold."""
    bold = ("", "<w:rPr><w:b/></w:rPr>")
    return "".join(
        f'<w:r>{bold[number % 2]}<w:t xml:space="preserve">{text}</w:t></w:r>'
        for number, text in enumerate(texts)
    )


def _word_file() -> bytes:
    relations = "http://schemas.openxmlformats.org/package/2006/relationships"
    office = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    listed = '<w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr>'
    cells = "".join(
        f"<w:tc><w:p>{runs}</w:p></w:tc>" for runs in (_runs("For ", "glass"), _runs("500 EUR"))
    )
    body = (
        f"<w:p>{_runs('Made-up ', 'rules', ', and Inter', 'nation', 'ally valid.')}</w:p>"
        f"<w:p>{listed}{_runs('First ', 'point', ' with more')}</w:p>"
        f"<w:tbl><w:tr>{cells}</w:tr></w:tbl><w:p/>"
    )
    kind = f"{filetypes.DOCX}.main+xml"
    return samples.zip_file(
        {
            "[Content_Types].xml": (
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType='
                '"application/vnd.openxmlformats-package.relationships+xml"/>'
                f'<Override PartName="/word/document.xml" ContentType="{kind}"/></Types>'
            ).encode(),
            "_rels/.rels": (
                f'<Relationships xmlns="{relations}"><Relationship Id="r1" '
                f'Type="{office}/officeDocument" Target="word/document.xml"/></Relationships>'
            ).encode(),
            "word/document.xml": (
                f'<w:document xmlns:w="{_WORD}"><w:body>{body}</w:body></w:document>'
            ).encode(),
        }
    )


WITH_BOLD_WORDS: dict[str, tuple[str, str | bytes]] = {
    "html": (
        filetypes.HTML,
        '<html><body><p>Made-up <a href="https://x.example/">rules</a>, and Inter<b>nation</b>ally '
        "valid.</p><ul><li>First <i>point</i> with more</li></ul>"
        "<table><tr><td>For <b>glass</b></td><td>500 EUR</td></tr></table></body></html>",
    ),
    "md": (
        filetypes.MARKDOWN,
        "Made-up [rules](https://x.example/), and Inter*nation*ally valid.\n\n"
        "- First **point** with more\n\n| For **glass** | 500 EUR |\n|--|--|\n",
    ),
    "docx": (filetypes.DOCX, _word_file()),
}


class Documents:
    def __init__(self) -> None:
        text = (DOCUMENTS / "expected.json").read_text(encoding="utf-8")
        self.expected = {item["file"][:2]: item for item in json.loads(text)["documents"]}
        self.pictures: list[bytes] = []
        folder = Path(os.environ[DEVELOPER_FOLDER])
        self.parser = DoclingParser(DeveloperReader(folder), self._store)

    def _store(self, picture: Any) -> str:
        self.pictures.append(picture.read())
        return f"digest-{len(self.pictures)}"

    def read(self, number: str, **settings: Any) -> Reading:
        wanted = self.expected[number]
        data = (DOCUMENTS / "documents" / wanted["file"]).read_bytes()
        settings.setdefault("languages", (wanted.get("language", "en"),))
        media_type = filetypes.detect(io.BytesIO(data), wanted["file"]).media_type
        return self.parser.parse(io.BytesIO(data), media_type, "d" * 64, ReadSettings(**settings))


@pytest.fixture(scope="module")
def documents() -> Iterator[Documents]:
    made = Documents()
    yield made
    made.parser.close()


def test_a_table_over_two_pages_is_one_table(documents: Documents) -> None:
    result = compare(documents.read("08"), documents.expected["08"])
    assert str(result.cells) == "225 of 225"
    assert str(result.tables) == "1 of 1"


def test_ocr_runs_only_where_it_is_needed(documents: Documents) -> None:
    reading = documents.read("28")
    methods = [page.method for page in reading.pages]
    assert methods == [PageMethod.TEXT_LAYER, PageMethod.OCR] * 2


def test_wrong_hidden_text_is_replaced_by_ocr(documents: Documents) -> None:
    reading = documents.read("31")
    assert reading.pages[0].method is PageMethod.OCR
    assert reading.pages[0].note
    assert "Sample Mutual received the report" in reading.text


def test_a_sideways_scan_keeps_its_places(documents: Documents) -> None:
    reading = documents.read("22")
    assert "on its side" in str(reading.pages[0].note)
    title = reading.passages[0]
    box = title.positions[0].box
    assert title.text == "Your claim SM-1001"
    # The top of the upright page is the left side of the stored one.
    assert box is not None
    assert box.right < 0.2
    assert box.bottom - box.top > box.right - box.left


def test_reads_the_fields_of_a_form(documents: Documents) -> None:
    result = compare(documents.read("10"), documents.expected["10"])
    assert str(result.fields) == "5 of 5"


def test_right_to_left_text_and_a_page_without_an_ocr_model(documents: Documents) -> None:
    letters = compare(documents.read("12"), documents.expected["12"]).letters
    assert letters.right == letters.all > 100
    doubtful = documents.read("27", languages=("he",))
    assert doubtful.confidence == 0
    assert "no OCR model" in str(doubtful.pages[0].note)


def test_upright_lines_of_a_poor_scan_are_not_turned(documents: Documents) -> None:
    letters = compare(documents.read("25"), documents.expected["25"]).letters
    assert letters.all - letters.right <= 5


def test_chooses_the_model_that_reads_the_page(documents: Documents) -> None:
    reading = documents.read("27", languages=("en", "ar"))
    assert reading.languages == ("ar",)
    assert reading.confidence is not None
    assert reading.confidence > 0.9


def test_states_the_limits(documents: Documents) -> None:
    short = documents.read("09", max_pages=2)
    assert len(short.pages) == 2
    assert "The file has 4 pages. The first 2 were read, which is the limit." in short.notes
    sheet = documents.read("41", max_rows=3)
    assert sheet.passages[0].table is not None
    assert sheet.passages[0].table.rows == 3
    assert "The first 3 rows were read" in sheet.notes[0]


@pytest.mark.parametrize("kind", ["html", "md", "docx"])
def test_bold_words_and_links_do_not_cut_a_paragraph(documents: Documents, kind: str) -> None:
    media_type, text = WITH_BOLD_WORDS[kind]
    data = io.BytesIO(text.encode() if isinstance(text, str) else text)
    reading = documents.parser.parse(data, media_type, "d" * 64, ReadSettings())
    assert [(it.kind, it.text) for it in reading.passages if it.kind is not PassageKind.TABLE] == [
        (PassageKind.PARAGRAPH, "Made-up rules, and Internationally valid."),
        (PassageKind.LIST_ITEM, "First point with more"),
    ]
    (table,) = (it.table for it in reading.passages if it.table)
    assert [cell.text for cell in table.cells] == ["For glass", "500 EUR"]


def test_orders_for_an_ai_are_text(documents: Documents) -> None:
    assert compare(documents.read("17"), documents.expected["17"]).letters.right > 100


def test_keeps_a_picture_of_each_fax_page(documents: Documents) -> None:
    reading = documents.read("50")
    assert [page.image_digest for page in reading.pages] == ["digest-1", "digest-2"]
    assert all(picture.startswith(b"\x89PNG") for picture in documents.pictures)
