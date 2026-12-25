"""Frozen versions, trails and the store (E11.1)."""

from __future__ import annotations

import io
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from nx_engine.contracts.curation import Chunk, ChunkFilter
from nx_engine.contracts.datasets import (
    CheckResult,
    Citation,
    ExportFormat,
    Message,
    NewRow,
    ReviewState,
    RowKind,
    RowNotValidError,
    RowOrigin,
    RowPurpose,
    Split,
    TeacherRecord,
    VersionFrozenError,
    VersionNotReadyError,
    VersionState,
)
from nx_engine.contracts.registry import GateKind, GateOpenError, GateState
from nx_engine.contracts.security import AuditUnavailableError, Identity
from nx_engine.contracts.sources import DocumentState
from nx_engine.core import artifacts, registry
from nx_engine.fakes.curation import SAMPLE_PROJECT_ID
from nx_engine.fakes.registry import FakeGates
from nx_engine.fakes.security import FakeIdentity
from nx_engine.modules.datasets.digest import content_digest, version_digest
from nx_engine.modules.datasets.documents import PassageState
from nx_engine.modules.datasets.models import MemberRecord, RowRecord, VersionRecord
from nx_engine.modules.datasets.service import LeftOutReason, RowFilter
from nx_engine.modules.datasets.tests.conftest import World
from sqlalchemy import event, func, select, text
from sqlalchemy.exc import DBAPIError

PROJECT = "01900000-0000-7000-8000-000000000001"
LINE = "01900000-0000-7000-8000-000000000011"
DIGEST = "nx_engine.modules.datasets.service.version_digest"


def chat(question: str = "How long?", answer: str = "Ten days.", **changes: object) -> NewRow:
    values: dict[str, object] = {
        "kind": RowKind.CHAT,
        "messages": (
            Message(role="user", content=question),
            Message(role="assistant", content=answer),
        ),
        "origin": RowOrigin.TEACHER,
        "teacher": TeacherRecord(
            model_id="sample/teacher",
            provider="Sample Provider",
            terms_version="1",
            prompt_version="qa-1",
        ),
    }
    return NewRow(**(values | changes))  # type: ignore[arg-type]


def many(count: int) -> Iterator[NewRow]:
    return (chat(f"Question {i}?", f"Answer {i}.") for i in range(count))


def draft(world: World, *rows: NewRow) -> str:
    version = world.service.create_draft(name="Sample", project_id=PROJECT)
    if rows:
        world.service.add_rows(version.id, rows)
    return version.id


def cite(chunk: Chunk, version: str | None = None) -> Citation:
    return Citation(
        chunk_id=chunk.id,
        chunk_digest="sample-digest",
        document_id=chunk.document_id,
        document_name=chunk.document_name,
        document_version=version or chunk.document_version,
        document_digest="sample-document-digest",
        folder="/Sample",
        page=chunk.position.first_page,
    )


def a_chunk(world: World) -> Chunk:
    return world.curation.list_chunks(ChunkFilter(project_id=SAMPLE_PROJECT_ID)).items[0]


def row_ids(world: World, version_id: str) -> list[str]:
    return [r.row_id for r in world.service.iter_rows(version_id)]


# A frozen version never changes


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE datasets_member SET split = 'test'",
        "UPDATE datasets_member SET check_result = 'passed'",
        "UPDATE datasets_member SET left_out = 'by_user'",
        "DELETE FROM datasets_member",
        "INSERT INTO datasets_member SELECT version_key, 99, rev, 99, split, placed, check_result, "
        "support_key, review, review_key, kept, left_out FROM datasets_member LIMIT 1",
        "UPDATE datasets_version SET state = 'draft'",
        "UPDATE datasets_version SET digest = 'x'",
        "UPDATE datasets_version SET digest = NULL",
        "UPDATE datasets_version SET number = 7",
        "DELETE FROM datasets_version",
        "UPDATE datasets_row SET messages = '[]'",
        "UPDATE datasets_row SET category = 'x'",
        "DELETE FROM datasets_row_passage",
        "UPDATE datasets_row_passage SET ordinal = 5",
        "UPDATE datasets_passage SET document_name = 'x'",
        "UPDATE datasets_teacher SET approver = 'x'",
    ],
)
def test_the_database_refuses_to_change_a_frozen_version(world: World, statement: str) -> None:
    chunk = a_chunk(world)
    version_id = draft(world, chat(citations=(cite(chunk),)))
    world.freeze(version_id)
    before = list(world.service.iter_rows(version_id))
    with pytest.raises(DBAPIError, match="datasets:"), world.engine.begin() as connection:
        connection.execute(text(statement))
    assert list(world.service.iter_rows(version_id)) == before
    assert world.service.verify(version_id)


def test_no_call_changes_a_frozen_version(world: World) -> None:
    version_id = draft(world, chat())
    world.freeze(version_id)
    (row_id,) = row_ids(world, version_id)
    service = world.service
    answer = (Message(role="user", content="?"), Message(role="assistant", content="New."))
    for call in (
        lambda: service.add_rows(version_id, [chat()]),
        lambda: service.write_row(version_id, messages=answer),
        lambda: service.edit_row(version_id, row_id, messages=answer),
        lambda: service.leave_out(version_id, [row_id], LeftOutReason.BY_USER),
        lambda: service.put_back(version_id, [row_id]),
        lambda: world.freeze(version_id),
    ):
        with pytest.raises(VersionFrozenError):
            call()


def test_a_later_draft_does_not_change_the_version_it_came_from(world: World) -> None:
    first = draft(world, *many(5))
    digest = world.freeze(first).digest
    rows = list(world.service.iter_rows(first))

    second = world.service.create_draft(project_id=PROJECT, parent_version_id=first).id
    world.service.edit_row(second, rows[0].row_id, category="Other")
    world.service.leave_out(second, [rows[1].row_id], LeftOutReason.BY_USER)
    world.service.add_rows(second, [chat("New?", "Yes.")])
    world.freeze(second)

    assert list(world.service.iter_rows(first)) == rows
    assert world.service.get_version(first).digest == digest
    assert world.service.verify(first)
    assert world.service.get_version(second).row_count == 5


def test_a_change_behind_our_back_is_found(world: World) -> None:
    version_id = draft(world, *many(3))
    world.freeze(version_id)
    with world.engine.begin() as connection:
        # PostgreSQL wants the name of the table too, and SQLite does not know it.
        where = "" if connection.dialect.name == "sqlite" else " ON datasets_member"
        connection.execute(text(f"DROP TRIGGER datasets_member_update{where}"))
        connection.execute(text("UPDATE datasets_member SET split = 'test' WHERE position = 1"))
    assert not world.service.verify(version_id)


# Freezing


def test_an_interrupted_freeze_leaves_a_draft(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    version_id = draft(world, *many(10))

    def stop(_rows: object) -> str:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(DIGEST, stop)
        with pytest.raises(KeyboardInterrupt):
            world.freeze(version_id)
    version = world.service.get_version(version_id)
    assert (version.state, version.digest) == (VersionState.DRAFT, None)
    assert world.freeze(version_id).state is VersionState.FROZEN


def test_a_freeze_that_cannot_be_logged_leaves_a_draft(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    version_id = draft(world, chat())

    def refuse(*_args: object, **_more: object) -> None:
        raise AuditUnavailableError("The log cannot be written.")

    with monkeypatch.context() as patch:
        patch.setattr(world.audit, "record", refuse)
        with pytest.raises(AuditUnavailableError):
            world.freeze(version_id)
    assert world.service.get_version(version_id).state is VersionState.DRAFT


def test_a_draft_that_changes_during_the_freeze_stays_a_draft(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    version_id = draft(world, chat())

    def slow(rows: Iterator[tuple[str, str]]) -> str:
        digest = version_digest(rows)
        world.service.add_rows(version_id, [chat("Late?", "Yes.")])
        return digest

    monkeypatch.setattr(DIGEST, slow)
    with pytest.raises(VersionNotReadyError, match="was changed while"):
        world.freeze(version_id)
    assert world.service.get_version(version_id).state is VersionState.DRAFT


def test_a_freeze_waits_for_the_check_after_an_import(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    version_id, other = draft(world, chat()), draft(world, chat("Another draft?"))
    begun, ended = threading.Event(), threading.Event()

    def slow(changing: str) -> None:
        if begun.is_set():
            return  # The late row asks for a check too.
        begun.set()
        time.sleep(0.3)
        world.service.add_rows(changing, [chat("Late?", "Yes.")])
        ended.set()

    monkeypatch.setattr(world.service, "after_change", slow)
    world.service.check_in_background(version_id)
    assert begun.wait(10)
    # A check of another draft holds nobody up.
    world.freeze(other)
    assert not ended.is_set()
    assert world.freeze(version_id).row_count == 2
    assert ended.is_set()


def test_the_same_content_points_to_the_existing_version(world: World) -> None:
    first = draft(world, *many(3))
    world.freeze(first)
    second = draft(world, *many(3))
    result = world.service.freeze_or_find(second)
    assert (result.version.id, result.already_there) == (first, True)
    assert world.service.get_version(second).state is VersionState.DRAFT


def test_freezing_tells_curation_which_chunks_are_used(world: World) -> None:
    chunk = a_chunk(world)
    elsewhere = Citation(
        chunk_id="from-another-workspace",
        chunk_digest="x",
        document_id="d",
        document_name="Sample.pdf",
        document_version="1",
        document_digest="y",
        folder="/",
    )
    version_id = draft(world, chat(citations=(cite(chunk), elsewhere)))
    world.freeze(version_id)
    assert world.curation.uses[version_id].chunk_ids == (chunk.id,)


# Rows


def test_rows_survive_the_round_trip(world: World) -> None:
    strange = 'Quote " and \\, tab\t, null \x00, emoji 🧾, broken \ud800, ＝1+1, عربي'
    rows = [
        chat(strange, strange, category="Grüße"),
        NewRow(
            kind=RowKind.PREFERENCE,
            messages=(Message(role="user", content="Which?"),),
            chosen=(Message(role="assistant", content="This."),),
            rejected=(Message(role="assistant", content="That."),),
            origin=RowOrigin.IMPORT,
            tools='[{"type": "function"}]',
            split=Split.VALIDATION,
            synthetic=True,
        ),
    ]
    version_id = draft(world, *rows)
    for new, stored in zip(rows, world.service.iter_rows(version_id), strict=True):
        for name in ("messages", "chosen", "rejected", "tools", "category", "split", "synthetic"):
            assert getattr(stored, name) == getattr(new, name)
        assert stored.teacher == new.teacher


def test_more_rows_than_one_batch_keep_their_order(world: World) -> None:
    version_id = draft(world)
    assert world.service.add_rows(version_id, many(2_500)) == 2_500
    questions = [r.messages[0].content for r in world.service.iter_rows(version_id)]
    assert questions == [f"Question {i}?" for i in range(2_500)]
    assert world.audit.actions().count("datasets.rows_added") == 2


def test_a_source_that_fails_halfway_leaves_whole_batches(world: World) -> None:
    def broken() -> Iterator[NewRow]:
        yield from many(2_200)
        raise RuntimeError("the file ended early")

    version_id = draft(world)
    with pytest.raises(RuntimeError):
        world.service.add_rows(version_id, broken())
    assert world.service.get_version(version_id).row_count == 1_000


def test_an_edit_keeps_the_original_and_starts_the_check_again(world: World) -> None:
    version_id = draft(world, chat())
    (row_id,) = row_ids(world, version_id)
    with world.engine.begin() as connection:
        connection.execute(text("UPDATE datasets_member SET check_result = 'passed'"))
    edited = world.service.edit_row(
        version_id,
        row_id,
        messages=(
            Message(role="user", content="How long?"),
            Message(role="assistant", content="Twelve days."),
        ),
    )
    assert edited.row_id == row_id
    assert edited.check is CheckResult.NOT_CHECKED
    assert edited.review is ReviewState.UNREVIEWED
    details = world.service.trails.details(version_id, row_id)
    assert details.original is not None
    assert details.original.messages[1].content == "Ten days."
    today = datetime.now(UTC).date().isoformat()
    assert details.written == (
        f"Written by the model sample/teacher, edited by Local user on {today}"
    )


def test_an_edited_row_still_names_the_stored_request_that_it_was_made_from(world: World) -> None:
    version_id = draft(world, replace(chat(), trace_id="trace-a"))
    (row_id,) = row_ids(world, version_id)
    before = world.service.trails.details(version_id, row_id)
    assert before.written.endswith(". It was made from a stored request of an agent")
    # The digest of a frozen version speaks of what a model learns, and not of this.
    assert before.row.content_digest == content_digest(chat())
    world.service.edit_row(version_id, row_id, category="Sample claims")
    (use,) = world.service.trace_uses(["trace-a"])
    assert (use.version_id, use.row_id) == (version_id, row_id)
    world.service.delete_version(version_id)
    assert world.service.trace_uses(["trace-a"]) == ()


def test_an_edit_that_changes_nothing_writes_nothing(world: World) -> None:
    version_id = draft(world, chat())
    (row_id,) = row_ids(world, version_id)
    world.service.edit_row(version_id, row_id, category=None)
    assert "datasets.row_edited" not in world.audit.actions()


def test_a_row_that_is_left_out_can_be_put_back(world: World) -> None:
    version_id = draft(world, *many(3))
    second = row_ids(world, version_id)[1]
    assert world.service.leave_out(version_id, [second], LeftOutReason.BY_USER) == 1
    assert second not in row_ids(world, version_id)
    (entry,) = world.service.list_rows(version_id, RowFilter(left_out=True))
    assert (entry.row.row_id, entry.left_out) == (second, "by_user")
    world.service.put_back(version_id, [second])
    assert row_ids(world, version_id)[1] == second


def test_the_table_of_rows_can_be_filtered_and_paged(world: World) -> None:
    version_id = draft(
        world,
        *many(5),
        chat('Is "Müller" covered?', "Yes.", category="Cover", split=Split.TEST, synthetic=True),
    )
    service = world.service
    page = service.list_rows(version_id, limit=2)
    assert [e.row.position for e in page] == [0, 1]
    assert [e.row.position for e in service.list_rows(version_id, after=1, limit=2)] == [2, 3]
    for wanted in (
        RowFilter(split=Split.TEST),
        RowFilter(category="Cover"),
        RowFilter(synthetic=True),
        RowFilter(text='"Müller"'),
    ):
        assert [e.row.position for e in service.list_rows(version_id, wanted)] == [5]
    assert len(service.list_rows(version_id, RowFilter(check=CheckResult.NOT_CHECKED))) == 6
    # A percent sign is text here, not a wildcard.
    assert service.list_rows(version_id, RowFilter(text="%")) == []


@pytest.mark.parametrize("step", [1, 2, 3, 100])
def test_a_search_in_a_large_version_answers_in_time_and_goes_on(
    world: World, monkeypatch: pytest.MonkeyPatch, step: int
) -> None:
    """In a version with millions of rows (NFR-8), a text can be in the last one."""
    here = (4, 9, 10)
    rows = [
        chat(f"Question {i}?", "Yes.", category="Cover" if i in here else "Other")
        for i in range(13)
    ]
    version_id = draft(world, *rows)
    service, wanted = world.service, RowFilter(category="Cover")
    monkeypatch.setattr("nx_engine.modules.datasets.service.FIRST_STEP", step)
    # The time is over after the first step.
    monkeypatch.setattr("nx_engine.modules.datasets.service.LOOK_SECONDS", -1.0)
    for limit in (1, 2, 5):
        found: list[int | None] = []
        after, pages = None, 0
        while True:
            page = service.find_rows(version_id, wanted, after=after, limit=limit)
            pages += 1
            assert len(page.entries) <= limit
            found += [e.row.position for e in page.entries]
            if page.looked_until is None:
                break
            assert page.looked_until > (-1 if after is None else after), "it goes on forever"
            after = page.looked_until
        assert tuple(found) == here
        assert pages <= 13 // step + 1 + len(here)
    # Whoever asks for a list, and not for a page, gets all of it.
    assert tuple(e.row.position for e in service.list_rows(version_id, wanted)) == here
    assert [e.row.position for e in service.list_rows(version_id, wanted, limit=2)] == [4, 9]


# The trail


def test_a_row_shows_its_trail(world: World) -> None:
    chunk = a_chunk(world)
    document = next(
        it
        for it in world.sources.list_documents().items
        if str(it.version) == chunk.document_version
    )
    citation = Citation(
        chunk_id=chunk.id,
        chunk_digest="sample-digest",
        document_id=document.id,
        document_name=document.name,
        document_version=str(document.version),
        document_digest=document.digest or "",
        folder=document.folder,
        page=2,
    )
    version_id = draft(world, chat(citations=(citation,)))
    world.freeze(version_id)
    (row_id,) = row_ids(world, version_id)

    (step,) = world.service.trails.details(version_id, row_id).steps
    assert step.state is PassageState.AVAILABLE
    assert step.chunk_text == chunk.text
    assert (step.start, step.end) == (chunk.position.start, chunk.position.end)
    assert (step.document_name, step.folder, step.page) == (document.name, document.folder, 2)

    world.sources.set_state(document.id, DocumentState.DELETED, "Gone at the source.")
    (step,) = world.service.trails.details(version_id, row_id).steps
    assert step.state is PassageState.DELETED
    assert (step.document_name, step.document_version, step.document_digest) == (
        document.name,
        str(document.version),
        document.digest,
    )


def test_the_trail_survives_when_document_and_chunk_are_unknown(world: World) -> None:
    citation = Citation(
        chunk_id="gone",
        chunk_digest="x",
        document_id="gone",
        document_name="Old policy.pdf",
        document_version="3",
        document_digest="abc",
        folder="/Old",
    )
    version_id = draft(world, chat(citations=(citation,)))
    (row_id,) = row_ids(world, version_id)
    (step,) = world.service.trails.details(version_id, row_id).steps
    assert step.state is PassageState.MISSING
    assert (step.document_name, step.document_version, step.document_digest) == (
        "Old policy.pdf",
        "3",
        "abc",
    )


def test_a_row_written_by_hand_names_its_writer(world: World) -> None:
    version_id = draft(world)
    world.service.write_row(
        version_id,
        messages=(
            Message(role="user", content="Who decides?"),
            Message(role="assistant", content="The team lead."),
        ),
    )
    (row_id,) = row_ids(world, version_id)
    details = world.service.trails.details(version_id, row_id)
    today = datetime.now(UTC).date().isoformat()
    assert details.written == f"Written by Local user on {today}"
    assert details.steps == ()


# Deleting


def test_deleting_a_version_keeps_the_rows_that_another_one_uses(world: World) -> None:
    first = draft(world, *many(4))
    world.freeze(first)
    second = world.service.create_draft(project_id=PROJECT, parent_version_id=first).id
    kept = row_ids(world, second)
    world.service.edit_row(second, kept[0], category="Edited")
    world.service.add_rows(second, [chat("Only here?", "Yes.")])

    world.service.delete_version(second)
    assert row_ids(world, first) == kept
    with world.session() as session:
        assert session.query(RowRecord).count() == 4
        assert session.query(MemberRecord).count() == 4

    world.service.delete_version(first)
    with world.session() as session:
        assert session.query(RowRecord).count() == 0
        # What is left is the note that this version existed.
        assert {v.state for v in session.query(VersionRecord)} == {"deleted"}


def test_a_number_is_never_used_twice(world: World) -> None:
    first = draft(world, chat())
    world.freeze(first)
    second = world.service.create_draft(project_id=PROJECT, parent_version_id=first)
    world.service.delete_version(second.id)
    third = world.service.create_draft(project_id=PROJECT, parent_version_id=first)
    assert (second.number, third.number) == (2, 3)


def test_every_change_is_in_the_activity_log(world: World) -> None:
    version_id = draft(world, *many(2))
    ids = row_ids(world, version_id)
    world.service.edit_row(version_id, ids[0], category="New")
    world.service.leave_out(version_id, ids[1:], LeftOutReason.BY_USER)
    world.service.put_back(version_id, ids[1:])
    world.freeze(version_id)
    world.service.record_use(version_id, user_kind="run", user_id="r", user_name="Sample run")
    other = draft(world, chat())
    world.service.delete_version(other)
    assert world.audit.actions() == [
        "datasets.draft_created",
        "datasets.rows_added",
        "datasets.row_edited",
        "datasets.rows_left_out",
        "datasets.rows_put_back",
        "datasets.version_frozen",
        "datasets.use_recorded",
        "datasets.draft_created",
        "datasets.rows_added",
        "datasets.version_deleted",
    ]


def test_the_files_of_a_frozen_version_stay_as_long_as_the_version(world: World) -> None:
    service = world.service
    draft = service.create_draft(project_id=PROJECT, name="Claims").id
    service.add_rows(draft, [chat("Who files a claim?")])
    (of_draft,) = service.export(draft, ExportFormat.CHAT).files
    assert artifacts.users(of_draft.digest) == ()

    world.freeze(draft)
    (file,) = service.export(draft, ExportFormat.CHAT).files
    (use,) = artifacts.users(file.digest)
    assert (use.label, use.file_name) == ("Claims, version 1", "train.jsonl")
    with service.open_export(file.digest) as opened:
        assert b"Who files a claim?" in opened.read()
    service.delete_version(draft)
    assert artifacts.users(file.digest) == ()


def test_the_export_route_opens_no_other_file(world: World) -> None:
    other = artifacts.put(io.BytesIO(b"A made-up document"), "documents")
    with pytest.raises(artifacts.FileMissingError):
        world.service.open_export(other)


def test_a_version_waits_for_a_decision_before_it_is_trained_on(world: World) -> None:
    world.gates = FakeGates(on=True)
    service = world.service
    draft = service.create_draft(project_id=PROJECT, line_id=LINE, name="Claims").id
    service.add_rows(draft, [chat("Who files a claim?")])
    first = world.freeze(draft)
    assert service.require_trainable(first.id, ask=False) == first
    assert not world.gates.list_gates().items, "a list to choose from asks nobody"
    with pytest.raises(GateOpenError):
        service.require_trainable(first.id)
    (gate,) = world.gates.list_gates().items
    (subject,) = gate.request.subjects
    assert (gate.request.kind, subject.version) == (GateKind.DATASET, first.digest)
    assert gate.request.changes[0].after == "1"
    world.gates.approve_all()
    assert service.require_trainable(first.id) == first

    # The decision holds for exactly these rows.
    second = service.create_draft(project_id=PROJECT, parent_version_id=first.id).id
    service.add_rows(second, [chat("Who pays?")])
    world.freeze(second)
    with pytest.raises(GateOpenError):
        service.require_trainable(second)
    changes = world.gates.list_gates(states=(GateState.OPEN,)).items[0].request.changes
    assert (changes[0].before, changes[0].after) == ("1", "2")


# On the team server, the database shows each person only the rows of their projects (#191).
# `security` tests that itself, with PostgreSQL. These tests keep two promises that it needs.


def test_the_text_that_nothing_uses_is_looked_for_in_the_whole_server(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    inside: list[bool] = []
    clean = world.service._clean_all

    class WholeServer(FakeIdentity):
        opened = False

        @contextmanager
        def whole_server(self, session: Any = None) -> Iterator[None]:
            self.opened = True
            yield
            self.opened = False

    identity = WholeServer()
    registry.current().provide(Identity, identity)

    def note_and_clean() -> None:
        inside.append(identity.opened)
        clean()

    monkeypatch.setattr(world.service, "_clean_all", note_and_clean)
    version = world.service.create_draft(project_id=PROJECT, name="SAMPLE")
    world.service.add_rows(version.id, [chat("One?", "Yes.")])
    world.service.delete_version(version.id)
    assert inside == [True]
    with world.session() as session:
        assert session.scalar(select(func.count()).select_from(RowRecord)) == 0


def test_a_row_is_in_its_version_before_something_points_to_it(world: World) -> None:
    written: list[str] = []

    def note(_c: Any, _u: Any, statement: str, *_: Any) -> None:
        found = re.match(r"INSERT INTO (datasets_(?:member|preference))\b", statement)
        if found:
            written.append(found[1])

    event.listen(world.engine, "before_cursor_execute", note)
    version = world.service.create_draft(project_id=PROJECT, name="SAMPLE")
    pair = NewRow(
        kind=RowKind.PREFERENCE,
        messages=(Message(role="user", content="How much?"),),
        chosen=(Message(role="assistant", content="Up to 5,000 euros."),),
        rejected=(Message(role="assistant", content="Up to 9,000 euros."),),
        origin=RowOrigin.PERSON,
    )
    world.service.add_rows(version.id, [pair])
    assert written == ["datasets_member", "datasets_preference"]


def test_a_row_can_be_only_a_question_for_on_policy_distillation(world: World) -> None:
    """The model writes the answer itself while it trains (#117, dev12)."""
    ask, answer = Message(role="user", content="How long?"), Message(role="assistant", content="10")
    draft = world.service.create_draft(project_id=PROJECT, name="Sample questions")
    only_asks = NewRow(
        kind=RowKind.CHAT,
        messages=(ask,),
        origin=RowOrigin.PERSON,
        purpose=RowPurpose.QUESTION,
        citations=(cite(a_chunk(world)),),
    )
    assert world.service.add_rows(draft.id, [only_asks]) == 1
    status = world.service.support.status(draft.id)
    assert (status.waiting, status.without_passage) == (0, 1), "there is no answer to check"
    for wrong in ((ask, answer), (answer,), ()):
        with pytest.raises(RowNotValidError, match="ends with a question"):
            world.service.add_rows(draft.id, [replace(only_asks, messages=wrong)])
    with pytest.raises(RowNotValidError, match="no answer to learn from"):
        world.service.add_rows(draft.id, [replace(only_asks, purpose=RowPurpose.ANSWER)])
    both = replace(only_asks, kind=RowKind.PREFERENCE, chosen=(answer,), rejected=(answer,))
    with pytest.raises(RowNotValidError, match="a better and a worse answer"):
        world.service.add_rows(draft.id, [both])
    frozen = world.service.freeze(draft.id)
    [row] = world.service.iter_rows(frozen.id)
    assert (row.messages, row.purpose) == ((ask,), RowPurpose.QUESTION)
    assert world.service.support_result(frozen.id).waiting == 0
