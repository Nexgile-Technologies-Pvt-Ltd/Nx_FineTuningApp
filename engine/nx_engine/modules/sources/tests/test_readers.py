"""Choosing a reader, the server that reads documents, and comparing two readers (SRC-11)."""

from __future__ import annotations

import io
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from sqlalchemy import select

from nx_engine.contracts.security import EgressPurpose
from nx_engine.contracts.sources import DocumentState
from nx_engine.modules.sources import comparison, filetypes
from nx_engine.modules.sources.comparison import Comparisons, ComparisonState, same_words
from nx_engine.modules.sources.extraction import Extractor, settings_of
from nx_engine.modules.sources.forget import delete_project_data
from nx_engine.modules.sources.languages import ReadingChoice
from nx_engine.modules.sources.models import ComparisonRow, DocumentRow, ReadingRow, SourceRow
from nx_engine.modules.sources.parsers import ReaderAwayError, ReadSettings
from nx_engine.modules.sources.parsing import ParserByType
from nx_engine.modules.sources.parsing.light import LightParser
from nx_engine.modules.sources.parsing.tika import PURPOSE
from nx_engine.modules.sources.reader_server import NotConfirmedError, ServerAddressError
from nx_engine.modules.sources.readers import ReaderChoiceError, ReaderKind
from nx_engine.modules.sources.reading import Reading
from nx_engine.modules.sources.review import DecisionKind, HowToRead
from nx_engine.modules.sources.tests.company import Company
from nx_engine.modules.sources.tests.standin_tika import ADDRESS, HOST, StandInTika, body

PAGE = "<h1>{0}</h1><p>Made-up text of {0}.</p>"
TABLE = "<table><tr><th>Claim</th><th>Amount</th></tr><tr><td>1</td><td>20</td></tr></table>"


class Documents:
    """Plays the document reader. Its text says that it was there."""

    def __init__(self) -> None:
        self.read: list[ReadSettings] = []

    def name(self, media_type: str, settings: ReadSettings) -> str:
        return "Document reader 1"

    def parse(
        self,
        file: BinaryIO,
        media_type: str,
        digest: str,
        settings: ReadSettings,
        should_stop: Callable[[], bool] = lambda: False,
    ) -> Reading:
        self.read.append(settings)
        text = b"<p>Read by the document reader.</p>" + file.read()
        return LightParser().parse(io.BytesIO(text), filetypes.HTML, digest, settings)


class Desk:
    """A folder with web pages, and all three readers."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.company = Company()
        self.world = self.company.world
        self.service = self.world.service
        self.tika = StandInTika()
        self.world.security.egress.respond = self.tika.answer
        self.documents = Documents()
        self.world.parser = ParserByType(  # type: ignore[assignment]
            {
                ReaderKind.DOCUMENTS: self.documents,
                ReaderKind.BUILT_IN: LightParser(),
                ReaderKind.SERVER: self.service.server.parser,
            }
        )
        self.put("a", "b")
        self.source = self.service.create_source(
            "project-1", "Web pages", "local_folder", {"folder": str(folder)}
        )

    def put(self, *names: str, page: str = PAGE) -> None:
        for name in names:
            (self.folder / f"{name}.html").write_text(page.format(name), encoding="utf-8")

    def sync(self) -> None:
        self.company.sync(self.source)

    def read(self) -> None:
        self.service.start_reading("project-1")
        self.world.work()

    def choose(self, reader: ReaderKind) -> SourceRow:
        return self.service.update_source(
            self.source.id, reading=ReadingChoice.of(["en"], {"web": reader})
        )

    def connect(self, address: str = ADDRESS, **more: Any) -> None:
        self.service.server.connect(address, **{"is_inside": False, "confirmed": True, **more})

    def parser_of(self, name: str) -> str:
        return self.service.get_text(self.id_of(name), allow_unchecked=True).parser

    def id_of(self, name: str) -> str:
        return str(self.company.document(f"{name}.html").id)

    def compare(self, *names: str, readers: Any = ("documents", "built_in")) -> ComparisonRow:
        ids = [self.id_of(name) for name in names]
        row = self.service.comparisons.start("project-1", ids, readers)
        self.work_on_comparisons()
        return self.service.comparisons.get(row.id)

    def work_on_comparisons(self, should_stop: Callable[[], bool] = lambda: False) -> None:
        jobs = self.world.jobs
        for kind, payload in jobs.waiting:
            assert kind == "sources.compare"
            extractor = Extractor(self.world.ports, self.world.parser, should_stop=should_stop)
            self.service.comparisons.run(payload, extractor)
        jobs.waiting.clear()


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    yield Desk(tmp_path)


# The choice


def test_each_group_of_files_has_its_reader(desk: Desk) -> None:
    source = desk.service.update_source(
        desk.source.id, reading=ReadingChoice.of(["de"], {"pdf": "built_in", "web": "documents"})
    )
    assert source.reading["settings"] == {"languages": ["de"], "readers": {"pdf": "built_in"}}
    assert settings_of(source, filetypes.PDF).reader == ReaderKind.BUILT_IN
    assert settings_of(source, filetypes.HTML).reader == ReaderKind.DOCUMENTS
    assert settings_of(source, filetypes.TEXT).reader == ReaderKind.DOCUMENTS


@pytest.mark.parametrize(
    ("choice", "words"),
    [
        ({"pdf": "other"}, "no reader “other”"),
        ({"music": "built_in"}, "no group of files “music”"),
        ({"pictures": "built_in"}, "does not read this type: Pictures"),
        ({"lists": "server"}, "does not read this type: CSV and Markdown"),
    ],
)
def test_choice_that_cannot_work(choice: dict[str, str], words: str) -> None:
    with pytest.raises(ReaderChoiceError, match=words):
        ReadingChoice.of(["en"], choice)


def test_another_reader_does_not_touch_what_was_read(desk: Desk) -> None:
    desk.sync()
    desk.read()
    before = desk.service.get_document(desk.id_of("a"))
    desk.choose(ReaderKind.BUILT_IN)
    desk.put("new")
    desk.put("b", page="<p>Another made-up text of {0}.</p>")
    desk.sync()
    desk.read()
    now = desk.service.get_document(before.id)
    assert (now.version, now.state) == (before.version, DocumentState.READY)
    assert "document reader" in desk.service.get_text(before.id).text
    assert len(desk.documents.read) == 2, "only the first two pages"
    for name in ("new", "b"):
        text = desk.service.get_text(desk.id_of(name)).text
        assert "Read by the document reader" not in text


def test_a_person_can_have_the_source_read_again(desk: Desk) -> None:
    desk.sync()
    desk.read()
    old = desk.service.get_document(desk.id_of("a"))
    desk.choose(ReaderKind.BUILT_IN)
    result = desk.service.review.read_source_again(desk.source.id)
    assert (result.done, result.not_done) == (2, 0)
    desk.world.work()
    now = desk.service.get_document(desk.id_of("a"))
    assert now.version == old.version + 1, "pairs can point at the old text"
    assert "document reader" in desk.service.get_text(old.id, version=old.version).text
    assert "document reader" not in desk.service.get_text(old.id).text
    (decision,) = desk.service.review.history(old.id)
    assert decision.kind == DecisionKind.READ_AGAIN
    assert decision.settings is not None
    assert decision.settings["reader"] == ReaderKind.BUILT_IN
    assert desk.world.security.audit.actions().count("sources.document_read_again") == 2


def test_one_document_can_have_another_reader(desk: Desk) -> None:
    desk.sync()
    desk.read()
    review, document_id = desk.service.review, desk.id_of("a")
    assert review.look_at(document_id).how["reader"] == ReaderKind.DOCUMENTS
    review.read_again(document_id, HowToRead(("en",), reader="built_in"))
    desk.world.work()
    assert "document reader" not in desk.service.get_text(document_id).text
    assert review.look_at(document_id).how["reader"] == ReaderKind.BUILT_IN
    assert "document reader" in desk.service.get_text(desk.id_of("b")).text
    with pytest.raises(ReaderChoiceError, match="every page as a picture"):
        review.read_again(document_id, HowToRead(("en",), force_ocr=True, reader="built_in"))
    with pytest.raises(ReaderChoiceError, match="No Tika server"):
        review.read_again(document_id, HowToRead(("en",), reader="server"))
    # Reading pages as pictures needs the document reader, whatever the source says.
    desk.choose(ReaderKind.BUILT_IN)
    review.read_again(document_id, HowToRead(("en",), force_ocr=True))
    desk.world.work()
    assert desk.documents.read[-1].force_ocr


# The server


def test_nothing_is_sent_before_a_person_says_yes(desk: Desk) -> None:
    with pytest.raises(ReaderChoiceError, match="No Tika server is set up"):
        desk.choose(ReaderKind.SERVER)
    with pytest.raises(NotConfirmedError, match=HOST):
        desk.connect(confirmed=False)
    assert desk.tika.calls == []
    assert desk.world.security.egress.rules() == []
    desk.connect()
    (rule,) = desk.world.security.egress.rules()
    assert (rule.host, rule.port, rule.purpose) == (HOST, 9998, PURPOSE)
    assert rule.purpose is not EgressPurpose.SOURCE_SYNC
    assert desk.tika.files == [], "only the version was asked for"
    assert desk.world.security.audit.actions()[-1] == "sources.reader_server_connected"
    desk.choose(ReaderKind.SERVER)
    desk.sync()
    desk.tika.troubles = [body(PAGE.format(name)) for name in "ab"]
    desk.read()
    assert desk.parser_of("a") == "Tika server 4.3.0, rules 1"
    assert desk.service.server.used_by() == 1


@pytest.mark.parametrize(
    ("address", "is_inside", "words"),
    [
        ("tika.company.example", True, "not the address of a server"),
        ("ftp://tika.company.example", True, "not the address of a server"),
        ("https://", True, "not the address of a server"),
        ("https://tika.company.example:port", True, "not the address of a server"),
        ("https://user:made-up@tika.company.example", True, "only have a name"),
        ("https://tika.company.example/?key=made-up", True, "only have a name"),
        ("http://tika.company.example", False, "without encryption"),
    ],
)
def test_address_that_is_not_taken(desk: Desk, address: str, is_inside: bool, words: str) -> None:
    with pytest.raises(ServerAddressError, match=words) as found:
        desk.connect(address, is_inside=is_inside)
    assert "made-up" not in str(found.value)
    assert desk.world.security.egress.rules() == []


def test_server_that_does_not_answer_is_not_kept(desk: Desk) -> None:
    desk.tika.is_off = 1
    with pytest.raises(ReaderAwayError, match="does not answer"):
        desk.connect()
    assert desk.service.server.now() is None
    assert desk.world.security.egress.rules() == []


def test_server_moves_and_goes(desk: Desk) -> None:
    desk.connect()
    desk.connect()
    assert len(desk.world.security.egress.rules()) == 1
    desk.tika.is_off = 1
    with pytest.raises(ReaderAwayError):
        desk.connect("https://other.company.example")
    assert desk.service.server.address() == ADDRESS
    assert [rule.host for rule in desk.world.security.egress.rules()] == [HOST]
    desk.connect("https://other.company.example/")
    assert desk.service.server.address() == "https://other.company.example"
    assert [rule.host for rule in desk.world.security.egress.rules()] == ["other.company.example"]
    desk.service.server.disconnect()
    desk.service.server.disconnect()
    assert desk.world.security.egress.rules() == []
    actions = desk.world.security.audit.actions()
    assert actions.count("sources.reader_server_disconnected") == 1


def test_documents_wait_while_the_server_is_away(desk: Desk) -> None:
    desk.connect()
    desk.choose(ReaderKind.SERVER)
    (desk.folder / "plain.txt").write_text("Made-up text that the app reads itself.")
    desk.sync()
    desk.service.server.parser._known = None
    desk.tika.is_off = 1
    calls = len(desk.tika.calls)
    with pytest.raises(ReaderAwayError, match="does not answer"):
        desk.read()
    assert len(desk.tika.calls) == calls + 1, "the second page does not try again"
    assert desk.company.paths(DocumentState.READY) == ["plain.txt"]
    assert desk.company.paths(DocumentState.STORED) == ["a.html", "b.html"]
    waits = desk.service.get_source(desk.source.id).reading["waits"]
    assert waits["message"] == "The Tika server does not answer."
    desk.tika.troubles = [body(PAGE.format(name)) for name in "ab"]
    desk.read()
    assert desk.service.get_source(desk.source.id).reading["waits"] is None
    assert desk.company.paths(DocumentState.STORED) == []
    assert desk.company.paths(DocumentState.READY) == ["a.html", "b.html", "plain.txt"]


def test_waiting_documents_are_read_with_the_next_reader(desk: Desk) -> None:
    desk.connect()
    desk.choose(ReaderKind.SERVER)
    desk.sync()
    desk.service.server.disconnect()
    with pytest.raises(ReaderAwayError, match="No Tika server is set up"):
        desk.read()
    desk.choose(ReaderKind.BUILT_IN)
    desk.world.work()
    assert desk.company.paths(DocumentState.READY) == ["a.html", "b.html"]


# Comparing


def test_comparison_shows_both(desk: Desk) -> None:
    desk.put("a", page=TABLE)
    desk.sync()
    desk.read()
    before = [desk.service.get_document(desk.id_of(name)) for name in "ab"]
    row = desk.compare("a", "b")
    assert row.state == ComparisonState.DONE
    about = comparison.Compared.of(row.documents[0])
    first, second = about.sides["documents"], about.sides["built_in"]
    assert (first.parser, first.tables, first.cells) == ("Document reader 1", 1, 4)
    assert (second.tables, second.cells, second.confidence) == (1, 4, 1.0)
    assert first.words == second.words + 5
    assert about.same_words == pytest.approx(second.words / first.words)
    texts = desk.service.comparisons.texts(row.id, desk.id_of("a"))
    assert [len(texts[kind].passages) for kind in ("documents", "built_in")] == [2, 1]
    assert before == [desk.service.get_document(desk.id_of(name)) for name in "ab"]
    assert len(desk.documents.read) == 2, "the readings that are there already are used"


def test_reading_of_a_comparison_is_used_afterwards(desk: Desk) -> None:
    desk.sync()
    desk.read()
    desk.compare("a")
    with desk.world.session() as session:
        count = len(session.scalars(select(ReadingRow)).all())
    desk.choose(ReaderKind.BUILT_IN)
    desk.service.review.read_source_again(desk.source.id)
    desk.world.work()
    with desk.world.session() as session:
        assert len(session.scalars(select(ReadingRow)).all()) == count + 1, "only the one of b"


def test_comparison_says_what_a_reader_cannot_do(desk: Desk) -> None:
    (desk.folder / "list.csv").write_text("claim,amount\n1,20\n")
    desk.connect()
    desk.sync()
    desk.tika.is_off = 1
    desk.service.server.parser._known = None
    with desk.world.session() as session:
        names = select(DocumentRow.id).where(DocumentRow.name.in_(["list.csv", "a.html"]))
        ids = list(session.scalars(names.order_by(DocumentRow.name)))
    row = desk.service.comparisons.start("project-1", ids, ["server", "built_in"])
    desk.world.jobs.waiting = desk.world.jobs.waiting[-1:]
    desk.work_on_comparisons()
    page, liste = (
        comparison.Compared.of(raw) for raw in desk.service.comparisons.get(row.id).documents
    )
    assert "does not answer" in (page.sides["server"].problem or "")
    assert "does not read this type" in (liste.sides["server"].problem or "")
    assert liste.sides["built_in"].tables == 1
    assert page.same_words is None
    assert list(desk.service.comparisons.texts(row.id, page.id)) == ["built_in"]


def test_comparison_goes_on_after_a_stop(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.sync()
    desk.world.jobs.waiting.clear()
    ids = [desk.id_of(name) for name in "ab"]
    row = desk.service.comparisons.start("project-1", ids, ["documents", "built_in"])
    waiting = list(desk.world.jobs.waiting)
    desk.work_on_comparisons(should_stop=lambda: len(desk.documents.read) == 2)
    now = desk.service.comparisons.get(row.id)
    assert now.state == ComparisonState.STOPPED
    desk.world.jobs.waiting = waiting
    desk.work_on_comparisons()
    assert desk.service.comparisons.get(row.id).state == ComparisonState.DONE
    assert len(desk.documents.read) == 2


def test_what_cannot_be_compared(desk: Desk) -> None:
    desk.sync()
    comparisons: Comparisons = desk.service.comparisons
    known = desk.id_of("a")
    for ids, readers, words in (
        ([known], ["built_in", "built_in"], "two different readers"),
        ([known], ["built_in", "server"], "No Tika server"),
        ([known], ["built_in", "other"], "no reader “other”"),
        ([], ["built_in", "documents"], "1 to 10 documents"),
        (["unknown"], ["built_in", "documents"], "no content in the app"),
    ):
        with pytest.raises(ReaderChoiceError, match=words):
            comparisons.start("project-1", ids, readers)
    with pytest.raises(ReaderChoiceError, match="no content in the app"):
        comparisons.start("project-2", [known], ["built_in", "documents"])


def test_old_comparisons_and_those_of_a_project_go(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(comparison, "KEPT", 2)
    desk.sync()
    desk.read()
    rows = [desk.compare("a") for _ in range(3)]
    kept = desk.service.comparisons.of_project("project-1")
    assert [row.id for row in kept] == [rows[2].id, rows[1].id]
    delete_project_data(desk.world.ports, "project-1")
    assert desk.service.comparisons.of_project("project-1") == []
    assert desk.world.artifacts.files == {}


def test_share_of_the_same_words() -> None:
    assert same_words("One two, three", "three TWO one") == 1
    assert same_words("one two", "one two three four") == 0.5
    assert same_words("", "") is None
