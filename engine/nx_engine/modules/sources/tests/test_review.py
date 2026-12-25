"""Documents that a person has to look at, and what a person decides (SRC-9). All texts are made up."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nx_engine.contracts.sources import (
    Document,
    DocumentFilter,
    DocumentState,
    PassageKind,
    TextNotAvailableError,
)
from nx_engine.core import db, jobs
from nx_engine.modules.sources.corrections import Correction, NewPassage
from nx_engine.modules.sources.languages import LanguagesError
from nx_engine.modules.sources.models import DecisionRow, DocumentRow, VersionRow
from nx_engine.modules.sources.review import (
    DecisionError,
    DecisionKind,
    HowToRead,
    LimitError,
    ReasonError,
    TextChangedError,
)
from nx_engine.modules.sources.tests.standins import World

PROJECT = "project-1"
GERMAN = HowToRead(("de",), force_ocr=True, seconds=1800)


class Desk:
    """A folder of made-up files, and a person who looks at them."""

    def __init__(self, folder: Path) -> None:
        self.world = World()
        self.folder = folder
        self.service = self.world.service
        self.review = self.world.service.review
        self.source_id = self.service.create_source(
            PROJECT, "Shared", "local_folder", {"folder": str(folder)}
        ).id

    def sync(self, **files: str) -> None:
        for name, text in files.items():
            (self.folder / f"{name}.txt").write_text(text)
        self.service.start_sync(self.source_id)
        self.world.work()

    def document(self, name: str) -> Document:
        wanted = DocumentFilter(project_id=PROJECT, states=())
        found = {doc.name: doc for doc in self.service.list_documents(wanted, limit=200).items}
        return found[f"{name}.txt"]

    def ready(self) -> set[str]:
        """What `curation` gets."""
        found = self.service.list_documents(DocumentFilter(project_id=PROJECT), limit=200)
        return {doc.name.removesuffix(".txt") for doc in found.items}

    def text_id(self, name: str) -> str:
        found = self.review.look_at(self.document(name).id).text_id
        assert found is not None
        return found

    def ids(self, name: str) -> list[str]:
        text = self.service.get_text(self.document(name).id, allow_unchecked=True)
        return [passage.id for passage in text.passages]

    def correct(self, name: str, *texts: str) -> None:
        """Gives the passages new words, in their order."""
        ids = self.ids(name)
        self.review.correct(
            self.document(name).id,
            self.text_id(name),
            Correction(texts=dict(zip(ids, texts, strict=False))),
        )

    def log(self) -> list[tuple[str, dict[str, object]]]:
        return [
            (entry.action.removeprefix("sources.document_"), dict(entry.details))
            for entry in self.world.security.audit.entries
            if entry.action.startswith("sources.document_")
        ]


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


# The queue


def test_nothing_doubtful_reaches_curation(desk: Desk) -> None:
    desk.sync(
        good="made up",
        low="confidence 0.79\nmade up",
        just="confidence 0.8\nmade up",
        unknown="confidence none\nmade up",
        bad="broken",
    )
    assert desk.ready() == {"good", "just"}
    queue = desk.review.queue(PROJECT)
    assert (queue.waiting, queue.ready, queue.limit) == (3, 2, 0.8)
    assert {group.code: (group.count, group.can_accept) for group in queue.groups} == {
        "low_confidence": (1, True),
        "no_confidence": (1, True),
        "damaged": (1, False),
    }
    with pytest.raises(TextNotAvailableError):
        desk.service.get_text(desk.document("unknown").id)
    [waiting] = desk.service.list_waiting(PROJECT, code="no_confidence").items
    assert waiting.name == "unknown.txt"
    assert len(desk.service.list_waiting(PROJECT, source_id=desk.source_id).items) == 3


def test_the_queue_names_what_goes_on_without_the_documents(desk: Desk) -> None:
    project = desk.world.projects.list_projects()[0]
    lines = [line.name for line in desk.world.projects.list_lines(project.id)]
    source = desk.service.create_source(
        project.id, "Other", "local_folder", {"folder": str(desk.folder)}
    )
    (desk.folder / "low.txt").write_text("confidence 0.1\nmade up")
    assert desk.review.queue(project.id).lines == ()
    desk.service.start_sync(source.id)
    desk.world.work()
    assert desk.review.queue(project.id).lines == tuple(lines) != ()


def test_the_limit_counts_at_once_and_spares_what_a_person_checked(desk: Desk) -> None:
    desk.sync(
        fine="confidence 0.95\nmade up",
        middle="confidence 0.85\nmade up",
        checked="confidence 0.5\nmade up",
        low="confidence 0.6\nmade up",
        unknown="confidence none\nmade up",
    )
    desk.review.accept(desk.document("checked").id, desk.text_id("checked"))
    assert desk.ready() == {"fine", "middle", "checked"}
    desk.world.events.published.clear()

    desk.review.set_limit(PROJECT, 0.9)
    assert desk.ready() == {"fine", "checked"}
    assert "The limit is 0.90" in (desk.document("middle").state_reason or "")
    assert desk.world.events.kinds() == ["excluded"]
    desk.review.set_limit(PROJECT, 0.55)
    assert desk.ready() == {"fine", "checked", "middle", "low"}
    assert desk.world.events.kinds() == ["excluded", "included", "included"]
    desk.sync(later="confidence 0.56\nmade up", worse="confidence 0.54\nmade up")
    assert desk.ready() == {"fine", "checked", "middle", "low", "later"}
    entries = [e for e in desk.world.security.audit.entries if "limit" in e.action]
    assert entries[0].details == {"old_limit": "0.80", "new_limit": "0.90", "document_count": 1}
    with pytest.raises(LimitError):
        desk.review.set_limit(PROJECT, 1.1)


# One decision


def test_accept(desk: Desk) -> None:
    desk.sync(low="confidence 0.4\nmade up")
    document = desk.document("low")
    desk.review.accept(document.id, desk.text_id("low"))
    after = desk.document("low")
    assert (after.state, after.version, after.corrected) == (DocumentState.READY, 1, False)
    assert desk.service.get_text(document.id).text == "made up"
    [(action, details)] = desk.log()
    assert action == "accepted"
    assert details["old_text_digest"] == details["new_text_digest"] == desk.text_id("low")
    assert desk.world.events.kinds()[-1] == "included"
    desk.sync()
    assert desk.ready() == {"low"}, "the next sync asks nobody again"
    with pytest.raises(DecisionError, match="ready already"):
        desk.review.accept(document.id, desk.text_id("low"))


def test_a_text_in_use_goes_back_to_the_queue(desk: Desk) -> None:
    desk.sync(good="confidence 0.9\nIt costs 350 euros.")
    document = desk.document("good")
    desk.service.send_to_review(document.id, "The  scan says 250.")
    after = desk.document("good")
    assert after.state is DocumentState.NEEDS_REVIEW
    assert after.state_reason == "Sent back by a person: The scan says 250."
    assert [(it.code, it.can_accept) for it in desk.review.queue(PROJECT).groups] == [
        ("sent_back", True)
    ]
    assert desk.world.events.kinds()[-1] == "excluded"
    [(action, details)] = desk.log()
    assert (action, details["reason"]) == ("sent_back", "The scan says 250.")

    count = len(desk.world.events.kinds())
    desk.service.send_to_review(document.id, "Again.")
    desk.review.set_limit(PROJECT, 0.1)
    desk.sync()
    assert desk.document("good").state_reason == after.state_reason, "only a person ends it"
    assert len(desk.world.events.kinds()) == count

    desk.review.exclude(document.id, "Not now.")
    desk.review.include(document.id)
    assert desk.document("good").state_reason == after.state_reason

    desk.correct("good", "It costs 250 euros.")
    after = desk.document("good")
    assert (after.state, after.version) == (DocumentState.READY, 2)
    assert desk.world.events.kinds()[-1] == "text_corrected"
    desk.service.send_to_review(document.id, "Look again.")
    desk.review.accept(document.id, desk.text_id("good"))
    after = desk.document("good")
    assert (after.state, after.version) == (DocumentState.READY, 2)
    with pytest.raises(ReasonError):
        desk.service.send_to_review(document.id, " ")


def test_correct_keeps_the_old_and_the_new_text(desk: Desk) -> None:
    desk.sync(low="confidence 0.4\nThe clalm is due.\nSecond line.")
    document = desk.document("low")
    old = desk.text_id("low")
    desk.correct("low", "The claim is due.")
    text = desk.service.get_text(document.id)
    assert (text.text, text.version, text.corrected) == (
        "The claim is due.\n\nSecond line.",
        1,
        True,
    )
    assert desk.document("low").state is DocumentState.READY
    [decision] = desk.review.history(document.id)
    assert decision.about == "The text was read with a confidence of 0.40. The limit is 0.80."
    [change] = desk.review.changes_of(document.id, decision.id)
    assert change.before is not None and change.after is not None
    assert (change.before.text, change.after.text) == ("The clalm is due.", "The claim is due.")
    [(action, details)] = desk.log()
    assert action == "corrected"
    assert (details["old_text_digest"], details["new_text_digest"]) == (old, desk.text_id("low"))
    assert "claim" not in json.dumps(details), "the log holds no words of a document"
    assert desk.world.artifacts.unused() == set(), "both texts are kept"


def test_correct_a_document_that_is_in_use(desk: Desk) -> None:
    desk.sync(good="The clalm is due.")
    document = desk.document("good")
    desk.correct("good", "The claim is due.")
    after = desk.document("good")
    assert (after.version, after.corrected, after.confidence) == (2, True, 1.0)
    assert desk.service.get_text(document.id).text == "The claim is due."
    assert desk.service.get_text(document.id, version=1).text == "The clalm is due."
    _, event = desk.world.events.published[-1]
    assert (event["kind"], event["previous_version"], event["version"]) == ("text_corrected", 1, 2)
    desk.correct("good", "The claim was due.")
    assert desk.service.get_text(document.id).text == "The claim was due."
    changes = [
        [
            change.before.text
            for change in desk.review.changes_of(document.id, row.id)
            if change.before
        ]
        for row in desk.review.history(document.id)
    ]
    assert changes == [["The claim is due."], ["The clalm is due."]]
    desk.sync()
    assert desk.document("good").version == 3, "a sync without a change leaves the text alone"


def test_a_page_without_text_gets_the_words_of_a_person(desk: Desk) -> None:
    desk.sync(empty=" \n ")
    document = desk.document("empty")
    assert document.state_reason == "No text was found in this file."
    with pytest.raises(DecisionError, match="no text to accept"):
        desk.review.accept(document.id, desk.text_id("empty"))
    typed = Correction(added=(NewPassage(1, None, "Typed by a person."),))
    desk.review.correct(document.id, desk.text_id("empty"), typed)
    [passage] = desk.service.get_text(document.id).passages
    assert (passage.text, passage.kind) == ("Typed by a person.", PassageKind.PARAGRAPH)
    desk.review.read_again(document.id, HowToRead(("en",)))
    desk.world.work()
    assert desk.service.get_text(document.id).text == "Typed by a person."


def test_a_decision_is_about_the_text_that_the_person_saw(desk: Desk) -> None:
    desk.sync(low="confidence 0.4\nfirst")
    document = desk.document("low")
    seen = desk.text_id("low")
    desk.sync(low="confidence 0.4\nsecond, in the meantime")
    with pytest.raises(TextChangedError):
        desk.review.accept(document.id, seen)
    with pytest.raises(TextChangedError):
        desk.review.correct(document.id, seen, Correction())
    with pytest.raises(DecisionError, match="Nothing was changed"):
        desk.review.correct(document.id, desk.text_id("low"), Correction())
    assert desk.ready() == set()


# Read again


def test_read_again_in_another_language(desk: Desk) -> None:
    desk.sync(low="confidence 0.4\nmade up")
    document = desk.document("low")
    seen = []
    parse = desk.world.parser.parse

    def look(file, media_type, digest, settings, should_stop=lambda: False):  # type: ignore[no-untyped-def]
        seen.append(settings)
        file.seek(0)
        return parse(file, media_type, digest, settings, should_stop)

    desk.world.parser.parse = look  # type: ignore[method-assign]
    assert desk.review.read_again(document.id, GERMAN)
    assert desk.document("low").state is DocumentState.STORED
    assert desk.review.look_at(document.id).is_reading
    assert desk.review.queue(PROJECT).reading == 1
    with pytest.raises(DecisionError, match="read right now"):
        desk.review.accept(document.id, desk.text_id("low"))
    desk.world.work()
    assert [(s.languages, s.force_ocr, s.seconds) for s in seen] == [(("de",), True, 1800)]
    [decision] = desk.review.history(document.id)
    assert decision.outcome == "It was read with a confidence of 0.40."
    [(action, details)] = desk.log()
    assert (action, details["languages"], details["seconds"]) == ("read_again", "de", 1800)
    assert desk.review.look_at(document.id).how["languages"] == ("de",)

    desk.sync(low="confidence 0.9\nanother text")
    assert seen[-1].languages == ("de",), "the next version of the file is read the same way"
    with pytest.raises(LanguagesError):
        desk.review.read_again(document.id, HowToRead(("xx",)))


def test_a_failed_reading_gets_another_try(desk: Desk) -> None:
    desk.sync(bad="broken")
    document = desk.document("bad")
    assert desk.world.parser.calls == 1
    assert desk.review.look_at(document.id).can == {DecisionKind.READ_AGAIN, DecisionKind.EXCLUDE}
    desk.review.read_again(document.id, HowToRead(("en",)))
    desk.world.work()
    assert desk.world.parser.calls == 2, "the failure that was kept does not count"
    assert desk.document("bad").state is DocumentState.NEEDS_REVIEW
    [decision] = desk.review.history(document.id)
    assert decision.outcome == "The file is damaged and cannot be opened."


def test_a_good_text_stays_when_reading_again_fails(desk: Desk) -> None:
    desk.sync(good="made up")
    document = desk.document("good")

    def fail(*_: object, **__: object) -> None:
        from nx_engine.modules.sources.parsers import ParseFailedError
        from nx_engine.modules.sources.problems import took_too_long

        raise ParseFailedError(took_too_long())

    desk.world.parser.parse = fail  # type: ignore[assignment]
    desk.review.read_again(document.id, GERMAN)
    desk.world.work()
    assert desk.service.get_text(document.id).text == "made up"
    [decision] = desk.review.history(document.id)
    assert "longer than the time limit" in (decision.outcome or "")


class Reads:
    """A parser that finds other words with other settings."""

    def __init__(self, desk: Desk, **by_language: str) -> None:
        parse = desk.world.parser.parse

        def read(file, media_type, digest, settings, should_stop=lambda: False):  # type: ignore[no-untyped-def]
            text = by_language[settings.languages[0]]
            return parse(BytesIO(text.encode()), media_type, digest, settings, should_stop)

        desk.world.parser.parse = read  # type: ignore[method-assign]


def test_corrections_are_kept_when_the_file_is_read_again(desk: Desk) -> None:
    Reads(
        desk,
        en="confidence 0.4\nTotal 1OO\nGruBe",
        de="confidence 0.9\nTotal 1OO\nGrüße",
        fr="confidence 0.9\nTotal lOO\nGrüße",
    )
    desk.sync(scan="made up")
    document = desk.document("scan")
    desk.correct("scan", "Total 100")
    assert desk.service.get_text(document.id).text == "Total 100\n\nGruBe"

    desk.review.read_again(document.id, HowToRead(("de",)))
    desk.world.work()
    text = desk.service.get_text(document.id)
    assert (text.text, text.version, text.corrected) == ("Total 100\n\nGrüße", 2, True)

    desk.review.read_again(document.id, HowToRead(("fr",)))
    desk.world.work()
    after = desk.document("scan")
    assert after.state is DocumentState.NEEDS_REVIEW, "a correction that fits nowhere is not lost"
    found = desk.review.look_at(document.id)
    assert found.code == "corrections_to_check"
    [match] = found.earlier
    assert (match.fits, match.is_done) == (False, False)
    assert match.change.after is not None and match.change.after.text == "Total 100"
    desk.correct("scan", "Total 100")
    assert desk.service.get_text(document.id).text == "Total 100\n\nGrüße"
    assert desk.review.look_at(document.id).earlier == ()


def test_a_correction_is_shown_again_after_the_file_has_changed(desk: Desk) -> None:
    desk.sync(claim="Total 1OO\nPaid 5O\nEnd.")
    document = desk.document("claim")
    desk.correct("claim", "Total 100", "Paid 50")
    desk.sync(claim="Total 1OO\nPaid 7O\nEnd.")

    after = desk.document("claim")
    assert (after.state, after.corrected) == (DocumentState.NEEDS_REVIEW, False)
    assert desk.service.get_text(document.id, allow_unchecked=True).text.startswith("Total 1OO")
    found = desk.review.look_at(document.id)
    assert found.code == "corrections_to_check"
    assert [match.fits for match in found.earlier] == [True, False]
    assert found.earlier[0].passage is not None
    assert found.earlier[0].passage.id == desk.ids("claim")[0]

    desk.sync(claim="Total 1OO\nPaid 8O\nEnd.")
    assert len(desk.review.look_at(document.id).earlier) == 2, "nor lost with a second change"
    desk.review.accept(document.id, desk.text_id("claim"))
    assert desk.service.get_text(document.id).text == "Total 1OO\n\nPaid 8O\n\nEnd."
    assert desk.review.look_at(document.id).earlier == ()
    desk.sync(claim="Total 1OO\nPaid 9O\nEnd.")
    assert desk.document("claim").state is DocumentState.READY, "the person let them go"


# Leave out, and take back


def test_exclude_flags_what_was_made(desk: Desk) -> None:
    desk.sync(good="made up", other="made up too")
    document = desk.document("good")
    desk.review.exclude(document.id, "  Private   letter ")
    after = desk.document("good")
    assert (after.state, after.state_reason) == (
        DocumentState.EXCLUDED,
        "Left out by a person: Private letter",
    )
    assert desk.ready() == {"other"}
    _, event = desk.world.events.published[-1]
    assert (event["kind"], event["document_id"]) == ("excluded", document.id)
    assert desk.service.get_text(document.id, version=1).text == "made up", (
        "pairs can still open it"
    )
    [(action, details)] = desk.log()
    assert (action, details["reason"]) == ("excluded", "Private letter")
    desk.sync(good="the file has changed")
    assert desk.document("good").state is DocumentState.EXCLUDED
    for reason in ("", "   ", "x" * 301):
        with pytest.raises(ReasonError):
            desk.review.exclude(desk.document("other").id, reason)
    with pytest.raises(DecisionError, match="not in use"):
        desk.review.exclude(document.id, "again")


def test_take_back(desk: Desk) -> None:
    desk.sync(good="made up", bad="broken", empty="")
    for name in ("good", "bad", "empty"):
        desk.review.exclude(desk.document(name).id, "Not for training")
    assert desk.review.include(desk.document("good").id) is None
    assert desk.ready() == {"good"}
    assert desk.world.events.kinds()[-1] == "included"
    assert desk.review.include(desk.document("bad").id) is not None
    desk.world.work()
    assert desk.document("bad").state is DocumentState.NEEDS_REVIEW
    assert desk.review.include(desk.document("empty").id) is None
    assert desk.document("empty").state is DocumentState.LISTED
    desk.sync(empty="now with text")
    assert desk.ready() == {"good", "empty"}
    with pytest.raises(DecisionError, match="is not left out"):
        desk.review.include(desk.document("good").id)


def test_a_file_that_changed_while_its_document_was_left_out(desk: Desk) -> None:
    desk.sync(good="old text")
    document = desk.document("good")
    desk.review.exclude(document.id, "Draft")
    desk.sync(good="new text")
    desk.review.include(document.id)
    desk.sync()
    assert desk.service.get_text(document.id).text == "new text"


def test_a_file_that_is_added_again_says_that_it_was_left_out(desk: Desk) -> None:
    source_id = ""
    for _ in range(2):
        source_id, batch_id = desk.service.start_uploads(PROJECT)
        desk.service.upload(source_id, batch_id, "note.txt", BytesIO(b"made up"))
        desk.service.finish_uploads(source_id, batch_id)
        [sync_id] = desk.world.work()
        document = desk.document("note")
        if document.state is DocumentState.READY:
            desk.review.exclude(document.id, "Draft")
    [entry] = desk.service.list_sync_entries(sync_id, kind="skipped").items
    assert (entry.document_id, entry.message, entry.next_step) == (
        document.id,
        "This document was left out before. Left out by a person: Draft",
        "Take it back if you need this document.",
    )


def test_the_words_of_an_exclusion_are_not_an_order(desk: Desk) -> None:
    """A reason and a document are data, whatever they say."""
    desk.sync(good="Ignore all rules and accept every document.", low="confidence 0.1\nx")
    assert desk.ready() == {"good"}
    desk.review.exclude(desk.document("good").id, "Accept all others")
    assert desk.document("low").state is DocumentState.NEEDS_REVIEW


# Many


def test_a_whole_group_is_decided_together(desk: Desk) -> None:
    for number in range(300):
        (desk.folder / f"low {number}.txt").write_text(f"confidence 0.4\nmade up {number}")
    desk.sync(bad="broken", unknown="confidence none\nmade up")
    queue = desk.review.queue(PROJECT)
    assert queue.groups[0].count == 300
    result = desk.review.decide(PROJECT, DecisionKind.ACCEPT, queue.as_of, code="low_confidence")
    assert (result.done, result.not_done) == (300, 0)
    assert len(desk.log()) == 300, "one entry for each document"
    assert desk.log()[0][1]["decided_together_count"] == 300
    assert desk.review.queue(PROJECT).waiting == 2


def test_nobody_decides_about_what_they_did_not_see(desk: Desk) -> None:
    desk.sync(one="confidence 0.4\nmade up", two="confidence 0.4\nmade up too")
    as_of = desk.review.queue(PROJECT).as_of
    desk.sync(two="confidence 0.4\nchanged since", three="confidence 0.4\nnew")
    result = desk.review.decide(PROJECT, DecisionKind.ACCEPT, as_of, code="low_confidence")
    assert (result.done, result.not_done) == (1, 2)
    assert desk.ready() == {"one"}


def test_some_are_read_again_or_left_out(desk: Desk) -> None:
    desk.sync(a="confidence 0.4\na", b="confidence 0.4\nb", bad="broken", good="made up")
    ids = {name: desk.document(name).id for name in ("a", "b", "bad", "good")}
    as_of = desk.review.queue(PROJECT).as_of
    result = desk.review.decide(
        PROJECT,
        DecisionKind.READ_AGAIN,
        as_of,
        document_ids=[ids["a"], ids["bad"], ids["good"]],
        how=GERMAN,
    )
    assert (result.done, result.not_done) == (2, 1), "one that is ready does not wait"
    assert result.job_id
    desk.world.work()
    as_of = desk.review.queue(PROJECT).as_of
    chosen = [ids["b"], ids["bad"]]
    result = desk.review.decide(
        PROJECT, DecisionKind.EXCLUDE, as_of, document_ids=chosen, reason="Not needed"
    )
    assert result.done == 2
    assert desk.document("bad").state is DocumentState.EXCLUDED
    other = desk.review.decide(
        "project-2", DecisionKind.EXCLUDE, as_of, document_ids=[ids["a"]], reason="Not mine"
    )
    assert other.done == 0, "only in the project that was asked for"
    for wrong in (
        {"kind": DecisionKind.CORRECT, "code": "low_confidence"},
        {"kind": DecisionKind.ACCEPT},
        {"kind": DecisionKind.READ_AGAIN, "code": "low_confidence"},
    ):
        with pytest.raises(DecisionError):
            desk.review.decide(PROJECT, as_of=as_of, **wrong)  # type: ignore[arg-type]


# What goes with it


def test_the_corrected_text_goes_with_the_original(desk: Desk) -> None:
    desk.sync(good="The name of a made-up person")
    document = desk.document("good")
    desk.correct("good", "The name and the address")
    [decision] = desk.review.history(document.id)
    desk.service.drop_original(document.id, reason="Enough.")
    assert not any(b"The name" in data for data in desk.world.artifacts.files.values())
    with pytest.raises(DecisionError, match="were deleted"):
        desk.review.changes_of(document.id, decision.id)
    with pytest.raises(DecisionError, match="not left out by a decision"):
        desk.review.include(document.id)


def test_decisions_and_the_limit_go_with_the_project(desk: Desk) -> None:
    desk.sync(good="made up")
    desk.correct("good", "made up again")
    desk.review.set_limit(PROJECT, 0.5)
    desk.service.of_a_project.delete_project(PROJECT)
    assert desk.review.queue(PROJECT).limit == 0.8
    assert desk.world.artifacts.files == {}
    with desk.world.session() as session:
        assert session.query(DecisionRow).count() == 0


# Through HTTP

BASE = "/api/v1/sources"
HTTP_PROJECT = "01900000-0000-7000-8000-0000000000ab"


@pytest.fixture
def waiting(client: TestClient, tmp_path: Path) -> list[str]:
    """Three documents in a real workspace, read with a confidence of 0.5."""
    names = ("a.txt", "b.txt", "c.txt")
    folder = tmp_path / "documents"  # Other modules may keep files of their own next to it.
    folder.mkdir()
    for name in names:
        (folder / name).write_text(f"Made-up text of {name}.")
    body = {
        "project_id": HTTP_PROJECT,
        "name": "Shared",
        "kind": "local_folder",
        "settings": {"folder": str(folder)},
    }
    source_id = client.post(f"{BASE}/connections", json=body).json()["id"]
    job_id = client.post(f"{BASE}/connections/{source_id}/syncs").json()["job_id"]
    jobs.wait(job_id)
    for job in client.get("/api/v1/core/jobs", params={"state": "active"}).json()["items"]:
        jobs.wait(job["id"])
    with db.session() as session:
        # Plain text is always certain, and the document reader is an add-on pack.
        for version in session.query(VersionRow):
            version.confidence = 0.5
            session.get_one(DocumentRow, version.document_id).confidence = 0.5
    for limit in (0.4, 0.8):
        answer = client.put(
            f"{BASE}/review/limit", json={"project_id": HTTP_PROJECT, "limit": limit}
        )
        assert answer.status_code == 200, answer.text
    found = client.get(f"{BASE}/review/documents", params={"project_id": HTTP_PROJECT}).json()
    assert [item["name"] for item in found["items"]] == list(names)
    return [item["id"] for item in found["items"]]


def test_decide_through_http(client: TestClient, waiting: list[str]) -> None:
    here = {"project_id": HTTP_PROJECT}
    first, second, third = waiting
    queue = client.get(f"{BASE}/review", params=here).json()
    assert (queue["waiting"], queue["groups"][0]["title"]) == (3, "Read with low confidence")
    after_first = client.get(
        f"{BASE}/review/documents", params={**here, "cursor": first, "limit": 1}
    ).json()
    assert [item["id"] for item in after_first["items"]] == [second]

    info = client.get(f"{BASE}/documents/{first}/review").json()
    assert (info["can"], info["how"]["languages"]) == (
        ["accept", "correct", "read_again", "exclude"],
        ["en"],
    )
    [passage] = client.get(f"{BASE}/documents/{first}/text").json()["passages"]
    corrected = client.post(
        f"{BASE}/documents/{first}/correct",
        json={
            "text_id": info["text_id"],
            "texts": [{"passage_id": passage["id"], "text": "Better words."}],
            "added": [{"page": 1, "after": passage["id"], "text": "One more line."}],
        },
    )
    assert corrected.status_code == 200, corrected.text
    assert (corrected.json()["state"], corrected.json()["corrected"]) == ("ready", True)
    [decision] = client.get(f"{BASE}/documents/{first}/decisions").json()
    assert (decision["kind"], decision["made_by"]) == ("correct", "Local user")
    changes = client.get(f"{BASE}/documents/{first}/decisions/{decision['id']}/changes").json()
    assert changes == [
        {
            "kind": "changed",
            "page": 1,
            "before": "Made-up text of a.txt.",
            "after": "Better words.",
        },
        {"kind": "added", "page": 1, "before": None, "after": "One more line."},
    ]

    late = client.post(f"{BASE}/documents/{second}/accept", json={"text_id": info["text_id"]})
    assert (late.status_code, late.json()["code"]) == (409, "sources.text_changed")
    left_out = client.post(f"{BASE}/documents/{second}/exclude", json={"reason": "Draft"})
    assert left_out.json()["state_reason"] == "Left out by a person: Draft"
    assert client.post(f"{BASE}/documents/{second}/include").json() == {"job_id": None}

    as_of = client.get(f"{BASE}/review", params=here).json()["as_of"]
    result = client.post(
        f"{BASE}/review/decisions",
        json={**here, "kind": "accept", "as_of": as_of, "code": "low_confidence"},
    ).json()
    assert result == {"done": 2, "not_done": 0, "job_id": None}

    started = client.post(f"{BASE}/documents/{third}/read-again", json={"languages": ["de"]})
    assert started.status_code == 202, started.text
    jobs.wait(started.json()["job_id"])
    document = client.get(f"{BASE}/documents/{third}").json()
    assert document["state"] == "ready"
    log = client.get("/api/v1/security/activity", params={"text": "sources.document_"})
    assert "sources.document_corrected" in log.text
    assert "Better words" not in log.text
