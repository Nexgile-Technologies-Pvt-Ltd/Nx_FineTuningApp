"""How the engine talks with the reader. What Docling finds is tested in ``test_reader.py``."""

import io
import sys
import time
import zipfile
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.compute import PackKind
from nx_engine.fakes.compute import FakeCompute
from nx_engine.modules.sources import filetypes
from nx_engine.modules.sources.connectors.confluence import PageBody, as_web_page
from nx_engine.modules.sources.marks import not_read_mark
from nx_engine.modules.sources.parsers import (
    ParseFailedError,
    ParserBrokenError,
    ParserMissingError,
    ParseStoppedError,
    ReadSettings,
)
from nx_engine.modules.sources.parsing import ParserByType, docling
from nx_engine.modules.sources.parsing.docling import DoclingParser
from nx_engine.modules.sources.parsing.packs import InstalledReader, find_reader
from nx_engine.modules.sources.problems import ProblemCode
from nx_engine.modules.sources.readers import ReaderKind
from nx_engine.modules.sources.reading import Reading

STAND_IN = Path(__file__).with_name("standin_reader.py")


class CountedReader(InstalledReader):
    """The reader of an installed pack, with the stand-in as its program."""

    def __init__(self, compute: FakeCompute) -> None:
        super().__init__(lambda: compute)
        self.programs: list[Any] = []

    def start(self, arguments: Sequence[str], folder: Path, log: Path) -> Any:
        self.programs.append(super().start(arguments[2:], folder, log))
        return self.programs[-1]


class Setup:
    def __init__(self, folder: Path) -> None:
        self.compute = FakeCompute(
            packs={PackKind.DOCUMENTS: folder}, commands={"python": [sys.executable, str(STAND_IN)]}
        )
        self.reader = CountedReader(self.compute)
        self.pictures: list[bytes] = []
        self.parser = DoclingParser(self.reader, self._store)

    def _store(self, picture: Any) -> str:
        self.pictures.append(picture.read())
        return f"digest-{len(self.pictures)}"

    def read(self, text: str, media_type: str = filetypes.MARKDOWN, **settings: Any) -> Reading:
        stop = settings.pop("stop", lambda: False)
        data = io.BytesIO(text.encode())
        return self.parser.parse(data, media_type, "d" * 64, ReadSettings(**settings), stop)

    def fail(self, text: str, **settings: Any) -> ParseFailedError:
        with pytest.raises(ParseFailedError) as caught:
            self.read(text, **settings)
        return caught.value


@pytest.fixture
def setup(tmp_path: Path) -> Iterator[Setup]:
    made = Setup(tmp_path)
    yield made
    made.parser.close()


def test_reads_many_files_with_one_program(setup: Setup) -> None:
    first, second = setup.read("one"), setup.read("two")
    pid, kind, word = first.text.split()
    assert (kind, word) == ("md", "one")
    assert second.text == f"{pid} md two"
    assert first.notes == ("from the reader",)
    assert (
        first.parser
        == "Document reader 0.0.0-sample, rules 2"
        == setup.parser.name(filetypes.PDF, ReadSettings())
    )
    assert len(setup.reader.programs) == 1


def test_leaves_no_copy_of_a_document_behind(setup: Setup) -> None:
    setup.read("one")
    setup.fail("wrong")
    folder = setup.parser._folder
    assert folder is not None
    assert [path.name for path in folder.iterdir()] == ["reader.log"]
    setup.parser.close()
    assert not folder.exists()
    assert not setup.reader.programs[0].is_running()


def test_a_file_that_ends_the_program_does_not_stop_the_next_one(setup: Setup) -> None:
    before = setup.read("one").text.split()[0]
    error = setup.fail("crash")
    assert error.problem.code is ProblemCode.NOT_PARSED
    assert "stopped" in error.problem.message
    assert setup.read("two").text.split()[0] != before


def test_a_file_that_docling_cannot_read(setup: Setup) -> None:
    error = setup.fail("wrong")
    assert error.problem.code is ProblemCode.NOT_PARSED
    assert "words from the document" not in error.problem.message
    setup.read("two")
    assert len(setup.reader.programs) == 1


@pytest.mark.parametrize("word", ["call", "start"])
def test_a_document_reaches_neither_the_network_nor_a_program(setup: Setup, word: str) -> None:
    setup.fail(word)
    assert setup.parser._folder is not None
    log = (setup.parser._folder / "reader.log").read_text(encoding="utf-8")
    assert "is not allowed while a document is read" in log


def test_ends_a_file_that_takes_too_long(setup: Setup) -> None:
    setup.read("one")
    error = setup.fail("slow", seconds=1)
    assert error.problem.code is ProblemCode.TOO_SLOW
    assert not setup.reader.programs[0].is_running()
    setup.read("two")


def test_each_finished_page_gives_more_time(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    setup.read("one")
    monkeypatch.setattr(docling, "PAGE_SECONDS", 2)
    assert "pages" in setup.read("pages", seconds=1).text


def test_stops_when_the_user_stops(setup: Setup) -> None:
    setup.read("one")
    until = time.monotonic() + 0.3
    with pytest.raises(ParseStoppedError):
        setup.read("slow", stop=lambda: time.monotonic() > until)
    assert not setup.reader.programs[0].is_running()


def test_starts_again_after_a_pause(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STANDIN_IDLE", "0.2")
    setup.read("one")
    until = time.monotonic() + 10
    while setup.reader.programs[0].is_running() and time.monotonic() < until:
        time.sleep(0.05)
    assert not setup.reader.programs[0].is_running()
    setup.read("two")
    assert len(setup.reader.programs) == 2


def test_says_when_the_pack_does_not_start(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("STANDIN_DOES_NOT_START", "1")
    with pytest.raises(ParserBrokenError) as caught:
        setup.read("one")
    assert "Repair" in caught.value.next_step


def test_without_the_pack_only_plain_text_is_read(setup: Setup) -> None:
    setup.compute.installed.clear()
    parser = ParserByType({ReaderKind.DOCUMENTS: setup.parser})
    with pytest.raises(ParserMissingError):
        parser.parse(io.BytesIO(b"%PDF"), filetypes.PDF, "d", ReadSettings())
    assert parser.name(filetypes.PDF, ReadSettings()) == "none"
    plain = parser.parse(io.BytesIO(b"plain"), filetypes.TEXT, "d", ReadSettings())
    assert plain.text == "plain"


def test_keeps_the_pictures_of_a_type_that_no_browser_shows(setup: Setup) -> None:
    reading = setup.read("picture", filetypes.TIFF)
    assert setup.pictures == [b"made-up picture"]
    assert reading.pages[0].image_digest == "digest-1"


def test_reads_a_csv_file_up_to_the_limit(setup: Setup) -> None:
    reading = setup.read('a,b\n1,"two\nlines"\n3,4\n5,6\n', filetypes.CSV, max_rows=3)
    assert reading.text.endswith('a,b\n1,"two\nlines"\n3,4\n')
    assert reading.notes[0] == (
        "The file has more rows than the limit. The first 3 rows were read."
    )
    assert setup.read("a,b\n1,2\n", filetypes.CSV, max_rows=3).notes == ("from the reader",)


def test_refuses_an_office_file_that_holds_too_much(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(docling, "MAX_UNPACKED", 1000)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b" " * 1001)
    with pytest.raises(ParseFailedError) as caught:
        setup.parser.parse(data, filetypes.DOCX, "d", ReadSettings())
    assert caught.value.problem.code is ProblemCode.TOO_LARGE


def test_a_developer_can_use_a_folder(tmp_path: Path) -> None:
    compute = FakeCompute(packs={})
    assert find_reader(lambda: compute, {}).version() is None
    chosen = find_reader(lambda: compute, {"NX_DOCUMENT_READER": str(tmp_path)})
    assert chosen.version() == "development"


def test_what_confluence_could_not_show_becomes_a_note(setup: Setup) -> None:
    body = PageBody("1", "<p>Visible.</p>", '<ac:structured-macro ac:name="draw&lt;io"/>')
    notes = setup.read(as_web_page("Rules", body), filetypes.HTML).notes
    assert notes == ("A part of this page was not read: draw_io.", "from the reader")
    planted = f"<html><head></head><body>{not_read_mark('nothing')}</body></html>"
    assert setup.read(planted, filetypes.HTML).notes == ("from the reader",)
