"""Unusual changes wait for a person before anything uses them (SRC-10)."""

from __future__ import annotations

import io
import zipfile
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from nx_engine.contracts.sources import DocumentState, TextNotAvailableError
from nx_engine.modules.sources.extraction import Extractor
from nx_engine.modules.sources.holding import Change, HoldAction, HoldingError
from nx_engine.modules.sources.models import (
    DocumentRow,
    HeldRow,
    SourceRow,
    SyncRow,
    VersionRow,
)
from nx_engine.modules.sources.review import ReasonError, Result
from nx_engine.modules.sources.rules import Rules
from nx_engine.modules.sources.service import KnownFiles
from nx_engine.modules.sources.tests import samples
from nx_engine.modules.sources.tests.shelf import ANA, BEN, STRANGER, Shelf, page_about
from nx_engine.modules.sources.unusual import HoldCode, HoldRules, Normal, share_left

RELEASE, REJECT = HoldAction.RELEASE, HoldAction.REJECT


@pytest.fixture
def shelf() -> Shelf:
    return Shelf()


def decide(shelf: Shelf, action: HoldAction, *paths: str, approve: bool = False) -> Result:
    held = shelf.held() | (shelf.held(decided=True) if paths else {})
    sync_id = held[paths[0]].sync_id if paths else next(iter(held.values())).sync_id
    result = shelf.service.holding.decide(
        "project-1",
        sync_id,
        action,
        "Looked at them",
        shelf.world.clock(),
        held_ids=[held[path].id for path in paths],
        approve_people=approve,
        approve_types=approve,
    )
    shelf.world.work()
    return result


# The first sync


def test_the_first_sync_teaches_who_and_what_is_normal(shelf: Shelf) -> None:
    shelf.put_many(150, "a", ANA)
    shelf.put("b.csv", "a,b\n1,2", BEN)
    report = shelf.sync()
    assert (report.counts["added"], report.counts.get("held", 0)) == (151, 0)
    assert report.activity is not None
    assert report.activity["is_first"]
    rules = shelf.rules()
    assert dict(rules.people) == {ANA.key: ANA.name, BEN.key: BEN.name}
    assert rules.types == ("text/csv", "text/plain")
    assert not shelf.service.holding.settings(shelf.source_id).is_first


def test_an_empty_place_teaches_nothing(shelf: Shelf) -> None:
    shelf.sync()
    assert shelf.service.holding.settings(shelf.source_id).is_first
    shelf.put_many(3, "a")
    assert shelf.sync().counts.get("held", 0) == 0


def test_a_list_that_a_person_made_counts_from_the_first_sync(shelf: Shelf) -> None:
    holding = shelf.service.holding
    holding.change_settings(
        shelf.source_id, Change(add_people={ANA.key: ANA.name, BEN.key: BEN.name})
    )
    holding.change_settings(shelf.source_id, Change(remove_people=[BEN.key]))
    shelf.put("a.txt", page_about("a"), ANA)
    shelf.put("b.txt", page_about("b"), BEN)
    shelf.sync()
    assert shelf.ready == ["a.txt"]
    assert shelf.reasons("b.txt") == {HoldCode.AUTHOR}
    assert dict(shelf.rules().people) == {ANA.key: ANA.name}


# Who, and what


def test_a_planted_batch_of_an_unknown_author_is_held(shelf: Shelf) -> None:
    """Criterion 1 and 2 of E08.9."""
    shelf.start_with(30)
    before = shelf.ready
    planted = shelf.put_many(250, "planted", STRANGER)
    calls = shelf.world.parser.calls
    report = shelf.sync()
    assert report.counts["held"] == 250
    assert shelf.paths(DocumentState.HELD) == planted
    assert shelf.ready == before
    assert shelf.announced() == []
    assert shelf.world.parser.calls == calls, "nothing reads them"
    assert all(HoldCode.AUTHOR in held.reasons for held in shelf.held().values())
    with pytest.raises(TextNotAvailableError) as error:
        shelf.text(planted[0])
    assert error.value.state == DocumentState.HELD
    # Nothing changes with the next syncs, and nothing is asked twice.
    assert shelf.sync().counts.get("held", 0) == 0
    assert len(shelf.held()) == 250


def test_nothing_else_lets_a_held_document_in(shelf: Shelf) -> None:
    shelf.start_with()
    shelf.put("odd.txt", page_about("odd"), STRANGER)
    shelf.sync()
    document_id = shelf.document("odd.txt").id
    review = shelf.service.review
    Extractor(shelf.world.ports, shelf.world.parser).run("project-1")
    review.set_limit("project-1", 0.1)
    review.exclude(document_id, "not now")
    assert shelf.held() == {}
    review.include(document_id)
    shelf.world.work()
    shelf.sync()
    assert shelf.document("odd.txt").state == DocumentState.HELD
    assert shelf.reasons("odd.txt") == {HoldCode.AUTHOR}
    assert "odd.txt" not in shelf.ready
    assert shelf.announced() == [("excluded", "odd.txt")]


def test_no_author_is_an_unknown_author(shelf: Shelf) -> None:
    shelf.start_with()
    shelf.put("odd.txt", page_about("odd"), None)
    shelf.sync()
    assert shelf.reasons("odd.txt") == {HoldCode.NO_AUTHOR}


def test_a_source_that_names_nobody_is_not_asked_for_names(shelf: Shelf) -> None:
    shelf.start_with(people=[None])
    shelf.put("a.txt", page_about("a"), None)
    shelf.sync()
    assert "a.txt" in shelf.ready
    # A person can still ask for it. Then everything waits.
    shelf.service.holding.change_settings(
        shelf.source_id, Change(set_values={"check_people": True})
    )
    shelf.put("b.txt", page_about("b"), None)
    shelf.sync()
    assert shelf.reasons("b.txt") == {HoldCode.NO_AUTHOR}


def test_a_new_kind_of_file_is_held(shelf: Shelf) -> None:
    shelf.start_with()
    shelf.put("a.pdf", samples.pdf())
    shelf.put("start/000.txt", samples.pdf())
    shelf.sync()
    assert shelf.reasons("a.pdf") == {HoldCode.TYPE}
    assert shelf.reasons("start/000.txt") == {HoldCode.TYPE, HoldCode.CONTENT}
    assert "start/000.txt" in shelf.ready, "the earlier version stays in use"
    decide(shelf, RELEASE, "a.pdf", approve=True)
    shelf.put("b.pdf", samples.pdf(["one", "two"]))
    shelf.sync()
    assert {"a.pdf", "b.pdf"} <= set(shelf.ready)


def test_files_in_an_archive_count_as_changed_by_who_changed_the_archive(shelf: Shelf) -> None:
    shelf.start_with()
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as archive:
        archive.writestr("one.txt", page_about("one"))
        archive.writestr("two.txt", page_about("two"))
    shelf.put("odd.zip", file.getvalue(), STRANGER)
    shelf.sync()
    assert set(shelf.held()) == {"odd.zip/one.txt", "odd.zip/two.txt"}
    decide(shelf, RELEASE)
    assert {"odd.zip/one.txt", "odd.zip/two.txt"} <= set(shelf.ready)


def test_uploads_are_never_held(shelf: Shelf) -> None:
    service = shelf.service
    for number in range(30):
        source_id, batch_id = service.start_uploads("project-1")
        service.upload(source_id, batch_id, f"{number}.txt", io.BytesIO(b"made up %d" % number))
        service.finish_uploads(source_id, batch_id)
        shelf.world.work()
    assert len(shelf.ready) == 30
    with pytest.raises(HoldingError):
        service.holding.change_settings(source_id, Change(set_values={"volume_limit": 3}))


# How many


def test_too_many_changes_hold_the_whole_sync(shelf: Shelf) -> None:
    shelf.start_with()
    shelf.put("start/000.txt", page_about("start/000.txt") + " and more")
    planted = shelf.put_many(25, "planted")
    report = shelf.sync()
    assert report.counts["held"] == 26
    assert report.counts["added"] == report.counts["changed"] == 0
    assert set(shelf.held()) == {*planted, "start/000.txt"}
    assert shelf.announced() == []
    assert "and more" not in shelf.text("start/000.txt")
    entries = shelf.service.list_sync_entries(report.id, kind="held", limit=200).items
    assert {entry.code for entry in entries} == {HoldCode.VOLUME}
    assert "More than 20 documents" in str(entries[0].message)


def test_a_few_changes_are_normal(shelf: Shelf) -> None:
    shelf.start_with()
    shelf.put_many(20, "new")
    assert shelf.sync().counts.get("held", 0) == 0
    # The 21st on the same day is one too many, but the others are in use already.
    shelf.put("more.txt", page_about("more"))
    report = shelf.sync()
    assert set(shelf.held()) == {"more.txt"}
    assert report.activity is not None
    assert (report.activity["last_day"], report.activity["limit"]) == (20, 20)
    shelf.next_day()
    shelf.put("tomorrow.txt", page_about("tomorrow"))
    shelf.sync()
    assert "tomorrow.txt" in shelf.ready


def test_busy_days_raise_the_limit(shelf: Shelf) -> None:
    shelf.start_with()
    for day in range(4):
        shelf.put_many(15, f"day{day}")
        assert shelf.sync().counts.get("held", 0) == 0
        shelf.next_day()
    shelf.put_many(45, "busy")
    report = shelf.sync()
    assert report.counts.get("held", 0) == 0
    assert report.activity is not None
    assert (report.activity["usual"], report.activity["days"]) == (15, 4)
    assert report.activity["limit"] == 45


@pytest.mark.parametrize(
    ("documents", "days", "usual", "expected"),
    [(50, 0, 0, 20), (5_000, 0, 0, 50), (100_000, 0, 0, 100), (50, 2, 90, 20), (50, 3, 90, 270)],
)
def test_the_automatic_limit(documents: int, days: int, usual: float, expected: int) -> None:
    normal = Normal(usual=usual, busiest=0, days=days, last_day=0)
    assert normal.limit(None, documents) == expected
    assert normal.limit(7, documents) == 7


def test_a_yearly_change_of_many_files_is_released_as_one_batch(shelf: Shelf) -> None:
    shelf.start_with(60, people=[ANA])
    for number in range(60):
        path = f"start/{number:03}.txt"
        shelf.put(path, page_about(path) + " This year it is 30 days.")
    shelf.sync()
    assert "This year" not in shelf.text("start/007.txt")
    [batch] = shelf.service.holding.batches("project-1")
    assert (batch.waiting, batch.replaces, dict(batch.reasons)) == (60, 60, {HoldCode.VOLUME: 60})
    assert (batch.source_name, batch.names, batch.new_people) == (
        "Claims",
        {ANA.key: ANA.name},
        set(),
    )
    assert decide(shelf, RELEASE).done == 60
    assert len(shelf.ready) == 60
    assert "This year" in shelf.text("start/007.txt")
    assert {kind for kind, _ in shelf.announced()} == {"changed"}
    log = [entry for entry in shelf.world.security.audit.entries if "held_" in entry.action]
    [entry] = log
    assert entry.action == "sources.held_released"
    assert entry.details["document_count"] == 60
    assert entry.details["reason"] == "Looked at them"
    # A batch that somebody released is not a normal day.
    assert shelf.service.holding.settings(shelf.source_id).normal.days == 0


# The limits of a source


def test_the_limits_of_a_source_are_set_and_logged(shelf: Shelf) -> None:
    """Criterion 3 of E08.9."""
    shelf.start_with()
    holding = shelf.service.holding
    holding.change_settings(
        shelf.source_id,
        Change(set_values={"volume_limit": 2, "check_types": False}, remove_people=[BEN.key]),
    )
    entry = shelf.world.security.audit.entries[-1]
    assert entry.action == "sources.holding_changed"
    assert entry.object_id == shelf.source_id
    assert dict(entry.details) == {
        "old_volume_limit": "automatic",
        "new_volume_limit": 2,
        "old_check_types": True,
        "new_check_types": False,
        "people_taken_off": BEN.name,
        "people_taken_off_count": 1,
    }
    count = len(shelf.world.security.audit.entries)
    holding.change_settings(shelf.source_id, Change(set_values={"volume_limit": 2}))
    assert len(shelf.world.security.audit.entries) == count, "nothing changed"
    shelf.put("a.pdf", samples.pdf())
    shelf.put("b.txt", page_about("b"), BEN)
    shelf.sync()
    assert "a.pdf" in shelf.ready
    assert shelf.reasons("b.txt") == {HoldCode.AUTHOR}
    shelf.put_many(3, "three")
    shelf.sync()
    assert len(shelf.held()) == 4
    with pytest.raises(HoldingError):
        holding.change_settings(shelf.source_id, Change(set_values={"volume_limit": -1}))


def test_another_source_keeps_its_own_limits(shelf: Shelf) -> None:
    other = Shelf(shelf.world)
    shelf.service.holding.change_settings(shelf.source_id, Change(set_values={"volume_limit": 1}))
    assert shelf.rules().volume_limit == 1
    assert other.rules().volume_limit is None


def test_each_rule_can_be_turned_off(shelf: Shelf) -> None:
    shelf.start_with()
    off = {"check_people": False, "check_types": False, "check_volume": False}
    shelf.service.holding.change_settings(
        shelf.source_id, Change(set_values={**off, "check_rewrites": False})
    )
    shelf.put_many(40, "new", STRANGER)
    shelf.put("a.pdf", samples.pdf(), None)
    shelf.put("start/000.txt", page_about("something else"))
    assert shelf.sync().counts.get("held", 0) == 0
    assert "something else" in shelf.text("start/000.txt")


# A held version of a document that is in use


def test_the_older_version_stays_in_use_until_somebody_decides(shelf: Shelf) -> None:
    shelf.start_with()
    path = "start/000.txt"
    was = shelf.document(path)
    shelf.put(path, page_about(path) + " And one planted sentence.", STRANGER)
    shelf.sync()
    now = shelf.document(path)
    assert (now.state, now.version, now.held_version) == ("ready", 1, 2)
    assert (now.modified_at, now.source_version_label) == (
        was.modified_at,
        was.source_version_label,
    )
    assert "planted" not in shelf.text(path)
    assert shelf.announced() == []
    document = shelf.service.get_document(now.id)
    assert (document.version, document.held_version) == (1, 2)
    assert shelf.service.get_document(now.id, version=2).state == DocumentState.HELD
    with pytest.raises(TextNotAvailableError):
        shelf.service.get_text(now.id, version=2)

    decide(shelf, RELEASE, path)
    now = shelf.document(path)
    assert (now.state, now.version, now.held_version) == ("ready", 2, None)
    assert "planted" in shelf.text(path)
    assert shelf.announced() == [("changed", path)]
    [change] = [data for _, data in shelf.world.events.published if "version" in data]
    assert (change["version"], change["previous_version"]) == (2, 1)


def test_a_rejected_version_never_comes_in(shelf: Shelf) -> None:
    shelf.start_with()
    path = "start/000.txt"
    shelf.put(path, page_about(path) + " planted", STRANGER)
    shelf.sync()
    decide(shelf, REJECT, path)
    shelf.sync()
    assert shelf.held() == {}
    assert "planted" not in shelf.text(path)
    assert shelf.announced() == []
    # Whoever changes the file after that: somebody has to look whether the bad part is gone.
    shelf.put(path, page_about(path) + " planted, and a typo less", ANA)
    shelf.sync()
    assert shelf.reasons(path) == {HoldCode.AGAIN}
    assert "planted" not in shelf.text(path)
    # When the file is again as it was, there is nothing to decide.
    shelf.put(path, page_about(path), ANA)
    shelf.sync()
    assert shelf.held() == {}
    assert shelf.document(path).held_version is None
    shelf.put(path, page_about(path) + " fine", ANA)
    shelf.sync()
    assert "fine" in shelf.text(path)


def test_a_rejected_new_document_can_be_released_after_all(shelf: Shelf) -> None:
    shelf.start_with()
    shelf.put("odd.txt", page_about("odd"), STRANGER)
    shelf.sync()
    decide(shelf, REJECT, "odd.txt")
    row = shelf.document("odd.txt")
    assert (row.state, row.state_code) == ("excluded", "by_person")
    assert "Looked at them" in str(row.state_reason)
    assert decide(shelf, REJECT, "odd.txt") == Result(1, 0, None)
    decide(shelf, RELEASE, "odd.txt")
    assert "odd.txt" in shelf.ready
    assert shelf.announced() == [("added", "odd.txt")]


def test_the_same_content_under_another_name_is_held_too(shelf: Shelf) -> None:
    shelf.start_with()
    shelf.put("odd.txt", page_about("odd"), STRANGER)
    shelf.sync()
    decide(shelf, REJECT, "odd.txt")
    shelf.put("copy.txt", page_about("odd"), ANA)
    shelf.sync()
    assert shelf.reasons("copy.txt") == {HoldCode.AGAIN}
    decide(shelf, RELEASE, "copy.txt")
    shelf.put("copy2.txt", page_about("odd"), ANA)
    shelf.sync()
    assert "copy2.txt" in shelf.ready


def test_a_held_file_that_changes_again_keeps_waiting(shelf: Shelf) -> None:
    shelf.start_with()
    shelf.put("odd.txt", page_about("odd"), STRANGER)
    shelf.sync()
    first = shelf.held()["odd.txt"]
    shelf.put("odd.txt", page_about("odd") + " a typo less", ANA)
    shelf.sync()
    held = shelf.held()["odd.txt"]
    assert held.version == 2
    assert set(held.reasons) == {HoldCode.AGAIN}
    # A decision about the version of before comes too late.
    result = shelf.service.holding.decide(
        "project-1", first.sync_id, RELEASE, "fine", shelf.world.clock(), held_ids=[first.id]
    )
    assert (result.done, result.not_done) == (0, 1)
    decide(shelf, RELEASE, "odd.txt")
    assert "typo less" in shelf.text("odd.txt")


# What the source does meanwhile


def test_a_held_file_is_deleted_and_comes_back(shelf: Shelf) -> None:
    shelf.start_with()
    path = "start/000.txt"
    shelf.put(path, page_about(path) + " planted", STRANGER)
    shelf.put("odd.txt", page_about("odd"), STRANGER)
    shelf.sync()
    kept = {name: shelf.files.pop(name) for name in (path, "odd.txt")}
    shelf.sync()
    assert shelf.held() == {}
    assert shelf.announced() == [("deleted", path)], "nobody knows the other one"
    shelf.files |= kept
    shelf.sync()
    assert set(shelf.held()) == {path, "odd.txt"}
    assert "planted" not in shelf.text(path)
    assert shelf.document("odd.txt").state == DocumentState.HELD
    assert shelf.announced()[1:] == [("restored", path)]


def test_a_held_file_is_moved(shelf: Shelf) -> None:
    shelf.start_with()
    path = "start/000.txt"
    was = shelf.document(path)
    shelf.put(path, page_about(path) + " planted", STRANGER)
    shelf.put("odd.txt", page_about("odd"), STRANGER)
    shelf.sync()
    shelf.move(path, "new/place.txt")
    shelf.move("odd.txt", "new/odd.txt")
    shelf.sync()
    now = shelf.document("new/place.txt")
    assert (now.version, now.held_version, now.modified_at) == (1, 2, was.modified_at)
    assert shelf.document("new/odd.txt").state == DocumentState.HELD
    assert shelf.announced() == [("moved", "new/place.txt")]
    assert len(shelf.held()) == 2


def test_the_rules_leave_a_held_file_out_and_let_it_in_again(shelf: Shelf) -> None:
    shelf.start_with()
    path = "start/000.txt"
    shelf.put(path, page_about(path) + " planted", STRANGER)
    shelf.put("odd.txt", page_about("odd"), STRANGER)
    shelf.sync()
    shelf.service.update_source(
        shelf.source_id,
        rules=Rules(exclude=("start/000.txt", "odd.txt")),
        known_files=KnownFiles.EXCLUDE,
    )
    shelf.sync()
    assert shelf.held() == {}
    assert shelf.announced() == [("excluded", path)]
    shelf.change_rules()
    shelf.sync()
    assert set(shelf.held()) == {path, "odd.txt"}
    assert "planted" not in shelf.text(path)
    assert STRANGER.key not in shelf.rules().people, "new rules do not approve anybody"


# What only the text shows


def test_a_text_that_became_another_one_is_held(shelf: Shelf) -> None:
    shelf.start_with()
    path = "start/000.txt"
    shelf.put(path, page_about("an advertisement"))
    report = shelf.sync()
    assert shelf.document(path).version == 1
    assert "advertisement" not in shelf.text(path)
    held = shelf.held()[path]
    assert set(held.reasons) == {HoldCode.CONTENT}
    assert held.share_left == 0
    assert (held.changed_by, held.sync_id) == (ANA.key, report.id)
    assert (report.counts["changed"], report.counts["held"]) == (0, 1)
    assert report.activity is not None
    assert report.activity["held"] == 1
    assert shelf.announced() == [("changed", path), ("changed", path)], "there and back"
    unchecked = shelf.service.get_text(held.document_id, version=2, allow_unchecked=True)
    assert "advertisement" in unchecked.text, "a person can compare the two"
    decide(shelf, RELEASE, path)
    assert "advertisement" in shelf.text(path)


def test_a_text_that_was_revised_is_not_held(shelf: Shelf) -> None:
    shelf.start_with()
    text = page_about("start/000.txt").split(" ")
    shelf.put("start/000.txt", " ".join(text[:40]) + " " + page_about("new half", 40))
    shelf.sync()
    assert shelf.held() == {}
    assert "new half" in shelf.text("start/000.txt")


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ("too short", "x", None),
        (" ".join(map(str, range(100))), " ".join(map(str, range(100))), 1.0),
        (" ".join(map(str, range(100))), "", 0.0),
        # A list in another order is another text, a longer one is not.
        (" ".join(map(str, range(100))), " ".join(map(str, range(300))), 1.0),
        (" ".join(map(str, range(100))), " ".join(map(str, reversed(range(100)))), 0.0),
    ],
)
def test_how_much_of_a_text_is_left(before: str, after: str, expected: float | None) -> None:
    assert share_left(before, after) == expected


def test_documents_are_not_read_while_their_sync_runs(shelf: Shelf) -> None:
    """The sync can still find that too much has changed."""
    shelf.start_with()
    path = "start/000.txt"
    shelf.put(path, page_about(path) + " more")
    shelf.service.run_sync({"source_id": shelf.source_id})
    with shelf.world.session() as session:
        sync = session.scalars(select(SyncRow).order_by(SyncRow.id.desc())).first()
        assert sync is not None
        sync.state = "running"
    shelf.world.work()
    assert shelf.document(path).state == DocumentState.STORED
    with shelf.world.session() as session:
        session.get_one(SyncRow, sync.id).state = "finished"
    Extractor(shelf.world.ports, shelf.world.parser).run("project-1")
    assert "more" in shelf.text(path)


# The decision


def test_only_what_the_person_saw_is_decided(shelf: Shelf) -> None:
    shelf.start_with()
    shelf.put_many(5, "odd", STRANGER)
    shelf.sync()
    held = shelf.held()
    sync_id = held["odd/000.txt"].sync_id
    holding = shelf.service.holding
    early = held["odd/002.txt"].held_at
    result = holding.decide("project-1", sync_id, RELEASE, "fine", early)
    assert (result.done, result.not_done) == (3, 2)
    assert set(shelf.held()) == {"odd/003.txt", "odd/004.txt"}
    assert holding.count("project-1") == holding.count("project-1", shelf.source_id) == 2
    for reason in ("", "x" * 301):
        with pytest.raises(ReasonError):
            holding.decide("project-1", sync_id, RELEASE, reason, shelf.world.clock())
    assert holding.decide("other", sync_id, RELEASE, "fine", shelf.world.clock()).done == 0
    assert holding.batches("other") == []


def test_the_people_of_a_released_batch_can_be_approved(shelf: Shelf) -> None:
    shelf.start_with()
    shelf.put_many(5, "odd", STRANGER)
    shelf.sync()
    settings = shelf.service.holding.settings(shelf.source_id)
    assert settings.other_people == {STRANGER.key: STRANGER.name}
    decide(shelf, RELEASE, approve=True)
    actions = [entry.action for entry in shelf.world.security.audit.entries]
    assert "sources.holding_changed" in actions
    shelf.put("next.txt", page_about("next"), STRANGER)
    shelf.sync()
    assert "next.txt" in shelf.ready


# Around it


def test_a_source_of_before_learns_from_everything_that_is_there(shelf: Shelf) -> None:
    """After an update of the app, no source has learned anything yet."""
    shelf.start_with()
    with shelf.world.session() as session:
        source = session.get_one(SourceRow, shelf.source_id)
        source.holding = {}
        assert source.marker is not None
    shelf.sync()
    assert shelf.markers[-1] is None, "it lists every file again"
    assert set(shelf.rules().people) == {ANA.key, BEN.key}


def test_a_dropped_original_waits_for_nobody(shelf: Shelf) -> None:
    shelf.start_with()
    path = "start/000.txt"
    shelf.put(path, page_about(path) + " planted", STRANGER)
    shelf.sync()
    shelf.service.drop_original(shelf.document(path).id, reason="asked for")
    assert shelf.held() == {}
    assert shelf.document(path).held_version is None


def test_nothing_of_it_stays_when_the_project_goes(shelf: Shelf) -> None:
    shelf.start_with()
    shelf.put_many(3, "odd", STRANGER)
    shelf.sync()
    shelf.service.of_a_project.delete_project("project-1")
    with shelf.world.session() as session:
        for table in (HeldRow, DocumentRow, VersionRow):
            assert session.scalar(select(func.count()).select_from(table)) == 0
    assert shelf.world.artifacts.files == {}


def test_a_file_that_could_not_be_read_after_it_was_gone_comes_back(shelf: Shelf) -> None:
    shelf.start_with()
    path = "start/000.txt"
    good = shelf.files.pop(path)
    shelf.sync()
    shelf.put(path, b"")
    shelf.sync()
    assert shelf.document(path).state == DocumentState.SKIPPED
    shelf.put(path, good.data)
    shelf.sync()
    assert path in shelf.ready


def test_the_rules_survive_being_saved() -> None:
    rules = HoldRules(people={"a": "Ana"}, types=("text/plain",), volume_limit=5)
    assert HoldRules.from_dict(rules.as_dict()) == rules
    assert HoldRules.from_dict({}) == HoldRules()


def test_what_a_day_is(shelf: Shelf) -> None:
    """A batch that is spread over two syncs of one day counts as one."""
    shelf.start_with()
    shelf.put_many(12, "one")
    shelf.sync()
    shelf.world.clock.time += timedelta(hours=20)
    shelf.put_many(12, "two")
    shelf.sync()
    assert {path.partition("/")[0] for path in shelf.held()} == {"two"}
