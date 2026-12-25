"""The reader on a Tika server, against recorded answers of two real servers and a stand-in."""

from __future__ import annotations

import hashlib
import io
import json
import threading
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from nx_engine.contracts.sources import PageMethod, PassageKind
from nx_engine.fakes.security import FakeSecurity
from nx_engine.modules.sources import filetypes
from nx_engine.modules.sources.parsers import (
    ParseFailedError,
    ParserMissingError,
    ParseStoppedError,
    ReaderAwayError,
    ReadSettings,
)
from nx_engine.modules.sources.parsing import tika
from nx_engine.modules.sources.parsing.measure import DOCUMENTS, compare
from nx_engine.modules.sources.parsing.tika import PURPOSE, READS, TikaParser
from nx_engine.modules.sources.problems import ProblemCode
from nx_engine.modules.sources.reading import Reading
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.standin_tika import ADDRESS, HOST, VERSIONS, StandInTika, body

EXPECTED = json.loads((DOCUMENTS / "expected.json").read_text(encoding="utf-8"))["documents"]
SCANS = {str(number) for number in range(18, 31)} | {"49", "50"}
"""With text behind the picture or without it. Every one of them waits for a person."""
GAPS = {
    "07": "a table over two pages stays in two parts",
    "08": "a table over two pages stays in two parts",
    "09": "lines that repeat on each page stay in the text",
    "31": "its font names the wrong letters",
    "34": "joined cells in Word",
    "35": "content controls in Word are not fields",
    "38": "slides have no headings",
    "39": "slides have no headings",
    "40": "boxes in the order in which they were made",
    "41": "the name of a sheet is a heading",
    "43": "the name of a sheet is a heading",
    "44": "two tables on one sheet become one",
    "45": "the menu of a web page stays in the text",
    "46": "joined cells in HTML",
}
ONLY_3 = {
    f"{number:02}": "no headings or tables in a PDF"
    for number in range(1, 18)
    if number not in {10, 16}  # These two have none.
}


class Reader:
    def __init__(self, server: StandInTika) -> None:
        self.server = server
        self.security = FakeSecurity()
        self.security.egress.respond = server.answer
        self.security.egress.allow(HOST, 9998, PURPOSE)
        self.address: str | None = ADDRESS
        self.waits: list[float] = []
        self.parser = TikaParser(self.security, lambda: self.address, sleep=self.waits.append)

    def read(
        self,
        data: bytes,
        media_type: str = filetypes.HTML,
        should_stop: Callable[[], bool] = lambda: False,
        **settings: Any,
    ) -> Reading:
        digest = hashlib.sha256(data).hexdigest()
        return self.parser.parse(
            io.BytesIO(data), media_type, digest, ReadSettings(**settings), should_stop
        )


@pytest.fixture
def server() -> StandInTika:
    return StandInTika()


@pytest.fixture
def reader(server: StandInTika) -> Reader:
    return Reader(server)


@pytest.mark.parametrize("version", VERSIONS)
@pytest.mark.parametrize("wanted", EXPECTED, ids=lambda wanted: wanted["file"][:2])
def test_shared_test_set(wanted: dict[str, Any], version: str) -> None:
    reader, number = Reader(StandInTika(version)), wanted["file"][:2]
    data = (DOCUMENTS / "documents" / wanted["file"]).read_bytes()
    media_type = filetypes.detect(io.BytesIO(data), wanted["file"]).media_type
    if media_type not in READS:
        assert media_type in {filetypes.CSV, filetypes.MARKDOWN}, "the app reads these itself"
        with pytest.raises(ParserMissingError):
            reader.read(data, media_type)
        assert reader.server.files == []
        return
    reading = reader.read(data, media_type)
    assert reading.parser == f"Tika server {version}, rules 1"
    if number in SCANS:
        assert not reading.confidence, "a person has to look at it"
        return
    assert reading.confidence == 1
    found = compare(reading, wanted)
    shares = (
        *(found.letters, found.words, found.headings, found.cells),
        *(found.tables, found.fields, found.pages, found.repeated),
    )
    is_right = all(share.right == share.all for share in shares) and not found.wrong_headings
    gaps = GAPS if version.startswith("4") else {**ONLY_3, **GAPS}
    assert is_right is (number not in gaps), found


def test_only_the_file_and_its_type_are_sent(reader: Reader) -> None:
    reader.server.troubles = [body("<h1>Rules</h1><p>Made-up text.</p>")]
    reading = reader.read(b"<p>made up</p>")
    assert [(p.kind, p.text) for p in reading.passages] == [
        (PassageKind.HEADING, "Rules"),
        (PassageKind.PARAGRAPH, "Made-up text."),
    ]
    (sent,) = reader.server.files
    assert str(sent.url) == f"{ADDRESS}/rmeta/xml"
    assert sent.read() == b"<p>made up</p>"
    assert sent.headers["content-type"] == filetypes.HTML
    assert not {"content-disposition", "file-name", "authorization"} & set(sent.headers)


def test_version_is_asked_once(reader: Reader) -> None:
    for _ in range(3):
        assert reader.parser.name(filetypes.PDF, ReadSettings()) == "Tika server 4.3.0, rules 1"
    assert len(reader.server.calls) == 1
    reader.address = f"{ADDRESS}/other/"
    with pytest.raises(ReaderAwayError, match="not a Tika server"):
        reader.parser.version()


def test_nothing_is_sent_without_a_yes(server: StandInTika) -> None:
    reader = Reader(server)
    reader.address = None
    with pytest.raises(ReaderAwayError, match="No Tika server is set up"):
        reader.read(b"<p>made up</p>")
    reader.address = "https://other.company.example"
    with pytest.raises(ReaderAwayError, match="may not send documents") as found:
        reader.read(b"<p>made up</p>")
    assert "allow the address" in found.value.next_step
    assert server.calls == []


def test_what_stands_around_the_text(reader: Reader) -> None:
    reader.server.troubles = [
        body(
            '<p class="header">Sample Mutual</p><p>Made-up text.</p>'
            '<p class="list_Bullet">· One</p><p class="list_Number">Two</p><p>After it.</p>'
            '<div class="acroform"><ol><li>Name: Ada</li></ol></div>'
            '<div class="embedded" id="picture.png" /><p class="footer">Page 1</p>'
        )
    ]
    reading = reader.read(b"made up")
    assert [(p.kind, p.text) for p in reading.passages] == [
        (PassageKind.OTHER, "Sample Mutual"),
        (PassageKind.PARAGRAPH, "Made-up text."),
        (PassageKind.LIST_ITEM, "One"),
        (PassageKind.LIST_ITEM, "Two"),
        (PassageKind.PARAGRAPH, "After it."),
        (PassageKind.OTHER, "Page 1"),
    ]


def test_files_inside_are_counted_and_not_read(reader: Reader) -> None:
    inside = [body(text).json()[0] for text in ("<p>An invoice.</p>", "", "<p>A letter.</p>")]
    answer = body("<p>Made-up text.</p>").json() + inside
    reader.server.troubles = [httpx.Response(200, json=answer)]
    reading = reader.read(b"made up")
    assert reading.notes == ("Files inside this file that were not read: 2.",)
    assert "invoice" not in reading.text


def test_page_with_text_that_nobody_sees_waits_for_a_person(reader: Reader) -> None:
    data = samples.pdf_of(
        [
            b"BT /F1 12 Tf 72 700 Td (Seen by everybody.) Tj ET",
            b"BT /F1 12 Tf 72 700 Td (Seen by everybody.) Tj ET BT 3 Tr 72 600 Td (For a model.) Tj ET",
        ]
    )
    page = '<div class="page"><p>Seen by everybody.</p>{}</div>'
    reader.server.troubles = [body(page.format("") + page.format("<p>For a model.</p>"))]
    first, second = reader.read(data, filetypes.PDF).pages
    assert (first.confidence, first.note) == (1.0, None)
    assert second.confidence is None
    assert "does not show" in (second.note or "")


def test_scan_that_the_server_read_waits_for_a_person(reader: Reader) -> None:
    reader.server.troubles = [
        body('<div class="page"><div class="ocr">Read from a picture.</div></div>'),
        body("<p>Read from a picture.</p>"),
    ]
    for data, media_type in ((samples.scan(), filetypes.PDF), (samples.png(), filetypes.PNG)):
        (page,) = reader.read(data, media_type).pages
        assert (page.method, page.confidence) == (PageMethod.OCR, None)


def test_long_pdf_is_read_up_to_the_limit(reader: Reader) -> None:
    pages = "".join(f'<div class="page"><p>Page {number}.</p></div>' for number in (1, 2, 3))
    reader.server.troubles = [body(pages)]
    reading = reader.read(
        samples.pdf(["Page 1.", "Page 2.", "Page 3."]), filetypes.PDF, max_pages=2
    )
    assert [passage.text for passage in reading.passages] == ["Page 1.", "Page 2."]
    assert len(reading.pages) == 2
    assert "The first 2 were read" in reading.notes[0]


# When something goes wrong

LOCKED = "org.apache.tika.exception.EncryptedDocumentException: made up"
FAILED = "org.apache.tika.exception.TikaException: made up"


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx.Response(413), ProblemCode.TOO_LARGE),
        (httpx.Response(422, json={"status": "PARSE_EXCEPTION"}), ProblemCode.NOT_PARSED),
        (httpx.Response(415), ProblemCode.NOT_PARSED),
        (httpx.Response(500), ProblemCode.NOT_PARSED),
        (httpx.Response(503, json={"status": "TIMEOUT"}), ProblemCode.TOO_SLOW),
        (body("", **{"tk:exception:container-exception": FAILED}), ProblemCode.NOT_PARSED),
        (body("", **{"X-TIKA:EXCEPTION:container_exception": FAILED}), ProblemCode.NOT_PARSED),
        (body("", **{"X-TIKA:EXCEPTION:runtime": LOCKED}), ProblemCode.PASSWORD),
        (body("half", **{"tk:exception:write-limit-reached": "true"}), ProblemCode.TOO_LARGE),
        (httpx.ReadTimeout("made up"), ProblemCode.TOO_SLOW),
    ],
)
def test_something_is_wrong_with_the_file(
    reader: Reader, answer: httpx.Response | Exception, code: ProblemCode
) -> None:
    reader.server.troubles = [answer]
    with pytest.raises(ParseFailedError) as found:
        reader.read(b"made up")
    assert found.value.problem.code == code
    assert len(reader.server.files) == 1


@pytest.mark.parametrize(
    ("answer", "words"),
    [
        (httpx.Response(401), "does not let the app in"),
        (httpx.Response(403), "does not let the app in"),
        (httpx.Response(302, headers={"location": "https://login.company.example"}), "not a Tika"),
        (httpx.Response(404), "not a Tika"),
        (httpx.Response(200, text="<html>Welcome</html>"), "not a Tika"),
        (httpx.Response(200, json=[]), "not a Tika"),
        (httpx.Response(200, json={"error": "made up"}), "not a Tika"),
        (httpx.Response(502), "cannot answer now"),
        (httpx.Response(503, text="Service Unavailable"), "cannot answer now"),
    ],
)
def test_something_is_wrong_with_the_server(
    reader: Reader, answer: httpx.Response, words: str
) -> None:
    reader.server.troubles = [answer]
    with pytest.raises(ReaderAwayError, match=words):
        reader.read(b"made up")


CRASHES: list[Callable[[], httpx.Response | Exception]] = [
    lambda: httpx.RemoteProtocolError("Server disconnected without sending a response."),
    lambda: httpx.ReadError("Connection reset by peer"),
    lambda: httpx.Response(503, json={"status": "OOM"}),
]


@pytest.mark.parametrize("crash", CRASHES)
def test_server_that_starts_again_gets_the_file_once_more(
    reader: Reader, crash: Callable[[], httpx.Response | Exception]
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT" and not reader.server.files:
            reader.server.calls.append(request)
            reader.server.troubles = [body("<p>Made-up text.</p>")]
            reader.server.is_off = 2
            found = crash()
            if isinstance(found, Exception):
                raise found
            return found
        return reader.server.answer(request)

    reader.security.egress.respond = answer
    assert reader.read(b"made up").text == "Made-up text."
    assert sum(reader.waits) == pytest.approx(3)


def test_file_that_stops_the_server_twice_does_not_stop_the_others(reader: Reader) -> None:
    reader.server.troubles = [CRASHES[0](), CRASHES[0]()]
    with pytest.raises(ParseFailedError, match="stopped twice"):
        reader.read(b"made up")


def test_server_that_stays_away_says_nothing_about_the_file(reader: Reader) -> None:
    reader.server.is_off = 1000
    with pytest.raises(ReaderAwayError, match="does not answer"):
        reader.read(b"made up")
    assert reader.waits == [], "nothing was sent yet, so there is no need to wait"
    reader.server.is_off = 0
    assert reader.parser.version() == "4.3.0"
    reader.server.is_off = 1000
    with pytest.raises(ReaderAwayError, match="does not answer"):
        reader.read(b"made up")
    assert 10 < sum(reader.waits) < 31


def test_busy_server(reader: Reader) -> None:
    busy = httpx.Response(429, headers={"retry-after": "7"})
    reader.server.troubles = [busy, httpx.Response(429), body("<p>Made-up text.</p>")]
    assert reader.read(b"made up").text == "Made-up text."
    assert sum(reader.waits) == pytest.approx(7 + 2)
    reader.server.troubles = [httpx.Response(429)] * tika.TRIES
    with pytest.raises(ReaderAwayError, match="too much to do"):
        reader.read(b"made up")


def test_person_can_stop_while_the_server_works(reader: Reader) -> None:
    works, may_end = threading.Event(), threading.Event()

    def answer(request: httpx.Request) -> httpx.Response:
        if request.method == "PUT":
            works.set()
            may_end.wait(10)
        return reader.server.answer(request)

    reader.security.egress.respond = answer
    with pytest.raises(ParseStoppedError):
        reader.read(b"made up", should_stop=works.is_set)
    works.clear()
    with pytest.raises(ParseFailedError, match="longer than the time limit"):
        reader.read(b"made up", seconds=0)
    may_end.set()


def test_answer_that_is_far_too_large(reader: Reader, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tika, "MAX_ANSWER", 1000)
    reader.server.troubles = [body("x" * 1000)]
    with pytest.raises(ParseFailedError, match="far too large"):
        reader.read(b"made up")
