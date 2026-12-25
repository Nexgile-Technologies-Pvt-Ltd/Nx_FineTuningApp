"""Whole imports and exports: nothing is lost, and everything that is left out has a note."""

from __future__ import annotations

import csv
import io
import json
import tracemalloc
import zipfile
from collections.abc import Iterator
from dataclasses import replace
from typing import BinaryIO, cast

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.datasets import (
    CheckResult,
    DatasetRow,
    ExportFormat,
    FormatNotPossibleError,
    Message,
    NewRow,
    OverlapCause,
    RowKind,
    RowOrigin,
    RowPurpose,
    Split,
    TeacherRecord,
    TestCase,
    ToolCall,
    VersionFrozenError,
    VersionNotReadyError,
)
from nx_engine.core import jobs
from nx_engine.fakes.catalogue import LOCKED_TEACHER_ID, OPEN_TEACHER_ID
from nx_engine.modules.datasets import imports, reading
from nx_engine.modules.datasets.digest import content_digest
from nx_engine.modules.datasets.export import jsonl_lines, write
from nx_engine.modules.datasets.imports import (
    ImportSettings,
    OriginUnknownError,
    WrittenBy,
    understand,
)
from nx_engine.modules.datasets.service import ModelNotAllowedError
from nx_engine.modules.datasets.tests.conftest import World
from nx_engine.modules.datasets.tests.samples import LINE, PROJECT, chat, passage
from nx_engine.testing import run_job

IN_FILE = ImportSettings(written_by=WrittenBy.IN_FILE)


def draft(world: World, *rows: NewRow) -> str:
    version = world.service.create_draft(project_id=PROJECT, line_id=LINE, name="Sample").id
    if rows:
        world.service.add_rows(version, rows)
    return version


def line(question: str = "How long?", answer: str = "Ten days.") -> str:
    return json.dumps({"question": question, "answer": answer}) + "\n"


# Round trips

TEXT = st.text(alphabet=st.characters(exclude_categories=["Cs"]), min_size=1).filter(
    lambda t: bool(t.strip())
)
TEACHER = TeacherRecord(
    model_id="m", provider="p", terms_version="1", prompt_version="x", approver="Kim"
)
CALL = Message(
    role="assistant",
    content=None,
    tool_calls=(ToolCall(id="call_7", name="look", arguments='{"a":  1}'),),
)


def stored(row: NewRow, position: int = 0) -> DatasetRow:
    values = {name: getattr(row, name) for name in NewRow.__slots__}
    return DatasetRow(
        row_id=f"r{position}", position=position, content_digest=content_digest(row), **values
    )


def there_and_back(row: NewRow, format: ExportFormat, said: ImportSettings | None = None) -> NewRow:
    file = io.BytesIO()
    write([stored(row)], format, file)
    file.seek(0)
    layout = reading.look(file)
    (record,) = reading.records(file, layout)
    found = understand(record, layout, said or ImportSettings())
    assert found.row is not None, found.problem
    return found.row


@st.composite
def full_rows(draw: st.DrawFn) -> NewRow:
    preference = draw(st.booleans())
    turns = [
        Message(role=role, content=draw(TEXT), learn=role != "assistant" or draw(st.booleans()))
        for role in ("system", "user", "assistant", "user")
    ]
    answer = (Message(role="assistant", content=draw(TEXT), name=draw(st.none() | TEXT)),)
    called = (CALL, Message(role="tool", content=draw(TEXT), tool_call_id="call_7"))
    messages = (*turns, *(called if draw(st.booleans()) else ()))
    # A row that is only a question has no answer at the end.
    purposes = [p for p in RowPurpose if p is not RowPurpose.QUESTION]
    return NewRow(
        kind=RowKind.PREFERENCE if preference else RowKind.CHAT,
        messages=messages if preference else (*messages, *answer),
        chosen=answer if preference else (),
        rejected=(Message(role="assistant", content=draw(TEXT)),) if preference else (),
        tools=draw(st.none() | st.just('[{"type":"function","function":{"name":"look"}}]')),
        category=draw(st.none() | TEXT),
        split=draw(st.sampled_from(Split)),
        origin=draw(st.sampled_from([RowOrigin.PERSON, RowOrigin.IMPORT, RowOrigin.TEACHER])),
        purpose=draw(st.sampled_from(purposes)),
        synthetic=draw(st.booleans()),
        citations=tuple(
            passage(f"d{i}", "p") for i in range(draw(st.integers(min_value=0, max_value=2)))
        ),
        teacher=TEACHER,
        written_by=draw(st.none() | TEXT),
    )


@settings(max_examples=60, deadline=None)
@given(row=full_rows(), format=st.sampled_from([ExportFormat.ROWS, ExportFormat.PARQUET]))
def test_our_own_formats_keep_everything(row: NewRow, format: ExportFormat) -> None:
    back = there_and_back(row, format, IN_FILE)
    assert replace(back, tools=None) == replace(row, tools=None)
    # The digest is the same too, also when the tools are written with other spaces.
    assert content_digest(back) == content_digest(row)


@pytest.mark.parametrize("format", list(ExportFormat))
def test_a_row_that_is_only_a_question_stays_one_or_the_format_says_no(
    format: ExportFormat,
) -> None:
    ask = NewRow(
        kind=RowKind.CHAT,
        messages=(Message(role="user", content="How long is the cover?"),),
        origin=RowOrigin.PERSON,
        purpose=RowPurpose.QUESTION,
    )
    if format in (ExportFormat.ROWS, ExportFormat.PARQUET):
        assert there_and_back(ask, format, IN_FILE) == ask
        return
    with pytest.raises(FormatNotPossibleError, match="only a question") as told:
        there_and_back(ask, format)
    assert "as rows" in str(told.value.next_step)


@settings(max_examples=80, deadline=None)
@given(
    row=full_rows(),
    plain=st.booleans(),
    format=st.sampled_from(
        [
            ExportFormat.CHAT,
            ExportFormat.PREFERENCE,
            ExportFormat.ALPACA,
            ExportFormat.SHAREGPT,
            ExportFormat.CSV,
        ]
    ),
)
def test_the_usual_formats_keep_the_text_or_say_no(
    row: NewRow, plain: bool, format: ExportFormat
) -> None:
    if plain:
        # A row that every format can hold.
        answers = [replace(m, name=None) for m in (*row.chosen, *row.messages[-1:])][:1]
        row = replace(
            row,
            tools=None,
            messages=(*row.messages[:2], *([] if row.chosen else answers)),
            chosen=tuple(answers) if row.chosen else (),
        )
        if not row.chosen and row.messages[-1].role != "assistant":
            row = replace(row, messages=(*row.messages[:2], Message(role="assistant", content="A")))
    try:
        back = there_and_back(row, format)
    except FormatNotPossibleError as error:
        assert not plain or format in (ExportFormat.CHAT, ExportFormat.PREFERENCE)
        assert error.next_step
        return
    assert (back.kind, back.messages, back.chosen, back.rejected) == (
        row.kind,
        row.messages,
        row.chosen,
        row.rejected,
    )
    if format is ExportFormat.CSV:
        assert (back.synthetic, back.split) == (row.synthetic, row.split)


def test_an_exported_version_that_is_imported_again_has_the_same_digest(world: World) -> None:
    rows = [
        chat(
            f"Question {i}?",
            f"Answer {i}.",
            split=list(Split)[i % 3],
            category="Hail",
            origin=RowOrigin.PERSON,
            written_by="Kim",
        )
        for i in range(9)
    ]
    first = world.freeze(draft(world, *rows))
    for format in (ExportFormat.ROWS, ExportFormat.PARQUET):
        export = world.service.export(first.id, format)
        parts = []
        for part in export.files:
            with world.service.open_export(part.digest) as file:
                file.seek(0)
                data = io.BytesIO(file.read())
            layout = reading.look(data)
            parts += [r.value for r in reading.records(data, layout) if r.value]
        # The position puts the parts of the split together again.
        parts.sort(key=lambda value: value["position"])
        second = draft(world)
        world.read_file(
            second,
            "".join(json.dumps(p) + "\n" for p in parts),
            written_by=WrittenBy.IN_FILE,
        )
        result = world.service.freeze_or_find(second)
        assert (result.already_there, result.version.id) == (True, first.id)


def test_an_exported_file_can_be_uploaded_again_and_an_uploaded_one_exported(world: World) -> None:
    # The store keeps the same content once, under the name that it had first.
    version = draft(world, chat("One?", "Yes, one.", origin=RowOrigin.PERSON))
    (file,) = world.service.export(version, ExportFormat.ROWS).files
    with world.service.open_export(file.digest) as stream:
        data = stream.read()
    second = draft(world)
    assert world.read_file(second, data, written_by=WrittenBy.IN_FILE).added == 1

    third = draft(world, chat("Two?", "Yes, two.", origin=RowOrigin.PERSON))
    lines = b"".join(jsonl_lines(world.service.iter_rows(third), ExportFormat.CHAT))
    uploaded = world.store(lines)
    (file,) = world.service.export(third, ExportFormat.CHAT).files
    assert file.digest == uploaded
    with world.service.open_export(file.digest) as stream:
        assert stream.read() == lines


# Imports


def test_bad_records_never_stop_an_import_and_each_has_a_note(world: World) -> None:
    version = draft(world)
    data = (
        line()
        + "{broken\n"
        + json.dumps({"messages": [{"role": "ghost", "content": "Boo"}]})
        + "\n"
        + json.dumps({"instruction": "Hi", "output": "Hello"})
        + "\n"
        + line(answer="")
    )
    done = world.read_file(version, data)
    assert (done.state, done.read) == (jobs.JobState.SUCCEEDED, 5)
    assert (done.added, done.skipped, done.noted) == (2, 3, 0)
    assert done.shapes == {"table": 2, "chat": 1, "alpaca": 1}
    notes = world.service.imports.notes(done.id, after=None, limit=10)
    assert [(n.place, n.skipped) for n in notes] == [(2, True), (3, True), (5, True)]
    assert "no valid JSON" in notes[0].reason
    assert "ghost" in notes[1].reason
    assert [n.number for n in world.service.imports.notes(done.id, after=0, limit=1)] == [1]

    row = world.service.list_rows(version)[0].row
    assert (row.origin, row.teacher) == (RowOrigin.IMPORT, None)
    assert world.service.trails.details(version, row.row_id).written == (
        "Imported from “SAMPLE.jsonl”"
    )
    entries = [(e.action, e.result.value) for e in world.audit.entries]
    assert ("datasets.import_started", "started") in entries
    assert ("datasets.import_ended", "succeeded") in entries

    # An edit keeps the way back to the file, and the notes go with the version.
    edited = world.service.edit_row(version, row.row_id, category="Claims")
    assert "SAMPLE.jsonl" in world.service.trails.details(version, edited.row_id).written
    world.service.delete_version(version)
    assert world.service.imports.notes(done.id, after=None, limit=10) == []


def test_a_file_from_before_the_last_page_was_kept_can_be_read(world: World) -> None:
    source = passage("d1", "p")
    row = chat("One?", "Yes, one.", origin=RowOrigin.PERSON, citations=(source,))
    (file,) = world.service.export(draft(world, row), ExportFormat.ROWS).files
    with world.service.open_export(file.digest) as stream:
        record = json.loads(stream.read())
    (cited,) = record["citations"]
    assert cited.pop("last_page") is None
    version = draft(world)
    done = world.read_file(version, json.dumps(record), written_by=WrittenBy.IN_FILE)
    assert (done.added, done.skipped) == (1, 0)
    assert next(world.service.iter_rows(version)).citations == (source,)


def test_half_a_character_in_json_stops_nothing(world: World) -> None:
    # JSON can hold it as an escape, and a column of the database cannot.
    half = "\ud83d"
    call = {"id": "1", "type": "function", "function": {"name": "look", "arguments": half}}
    lines = [
        {"question": f"One {half}?", "answer": f"Yes {half}.", "category": f"Hail {half}"},
        {"prompt": "Two?", "chosen": f"Yes {half}.", "rejected": "No.", "why_better": half},
        {
            "messages": [
                {"role": "user", "content": "Three?"},
                {"role": "assistant", "content": None, "tool_calls": [call]},
            ],
            "tools": [{"type": "function", "function": {"name": "look", "description": half}}],
        },
    ]
    version = draft(world)
    done = world.read_file(version, "\n".join(map(json.dumps, lines)))
    assert (done.reason, done.added, done.skipped) == (None, 3, 0)
    one, two, three = world.service.iter_rows(version)
    # The text that a model learns from stays as it was.
    assert one.messages[1].content == f"Yes {half}."
    assert one.category == "Hail \ufffd"
    assert two.preference is not None
    assert two.preference.reason == "\ufffd"
    assert "\ufffd" in (three.tools or "")
    again = draft(world)
    (file,) = world.service.export(version, ExportFormat.ROWS).files
    with world.service.open_export(file.digest) as stream:
        world.read_file(again, stream.read(), written_by=WrittenBy.IN_FILE)
    assert [r.content_digest for r in world.service.iter_rows(again)] == [
        r.content_digest for r in (one, two, three)
    ]


def test_a_large_file_comes_in_several_batches(world: World) -> None:
    version = draft(world)
    done = world.read_file(version, "".join(line(f"Question {i}?", "Yes.") for i in range(2500)))
    assert (done.added, done.percent) == (2500, 100)
    assert world.service.get_version(version).row_count == 2500


def test_after_a_stop_no_row_comes_in_twice(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(imports, "BATCH", 10)
    version = draft(world)
    data = "".join(line(f"Question {i}?") for i in range(35))
    monkeypatch.setattr(jobs, "submit", lambda *_, **__: "no-job")
    monkeypatch.setattr(world.service.imports, "get", lambda import_id: import_id)
    import_id = str(
        world.service.imports.start(
            version,
            world.store(data),
            "SAMPLE.jsonl",
            ImportSettings(written_by=WrittenBy.PEOPLE, licence="Made up"),
        )
    )
    # A version waits for a file that is still being read.
    with pytest.raises(VersionNotReadyError, match="still being read"):
        world.service.freeze(version)
    save, calls = world.service.imports.save, []

    def failing(import_id: str, batch: imports.Batch) -> None:
        calls.append(batch.read)
        save(import_id, batch)
        if len(calls) == 2:
            # Saved, and the job did not hear it any more.
            raise ConnectionError

    monkeypatch.setattr(world.service.imports, "save", failing)
    with pytest.raises(ConnectionError):
        run_job("datasets.import", {"import_id": import_id})
    run_job("datasets.import", {"import_id": import_id})
    assert calls == [10, 20, 30, 35]
    questions = [e.row.messages[0].content for e in world.service.list_rows(version, limit=100)]
    assert questions == [f"Question {i}?" for i in range(35)]


def test_the_user_has_to_say_who_wrote_it(world: World) -> None:
    version, file = draft(world), world.store(line())
    start = world.service.imports.start
    for said in (
        ImportSettings(licence="Our own"),
        ImportSettings(licence="Our own", written_by=WrittenBy.MODEL),
        ImportSettings(written_by=WrittenBy.PEOPLE, licence=" "),
    ):
        with pytest.raises(OriginUnknownError):
            start(version, file, "a.jsonl", said)
    model = ImportSettings(written_by=WrittenBy.MODEL, licence="Contract 7")
    for model_id in (LOCKED_TEACHER_ID, "a-model-that-nobody-knows"):
        with pytest.raises(ModelNotAllowedError):
            start(version, file, "a.jsonl", model.model_copy(update={"model_id": model_id}))
    done = world.read_file(
        version, line(), written_by=WrittenBy.MODEL, model_id=OPEN_TEACHER_ID, licence="Contract 7"
    )
    assert done.added == 1
    (teacher,) = world.service.get_version(version).teachers
    decision = world.catalogue.licence_check(OPEN_TEACHER_ID, Purpose.TEACHER)
    assert (teacher.model_id, teacher.terms_version) == (OPEN_TEACHER_ID, decision.terms_version)


def test_the_licence_gate_looks_at_each_writer_in_the_file(world: World) -> None:
    teachers = (OPEN_TEACHER_ID, LOCKED_TEACHER_ID, None)
    rows = [
        chat(f"Question {i}?", teacher=None if t is None else replace(TEACHER, model_id=t))
        for i, t in enumerate(teachers)
    ]
    file = io.BytesIO()
    write([stored(row, i) for i, row in enumerate(rows)], ExportFormat.ROWS, file)
    look = world.service.imports.look(world.store(file.getvalue()), IN_FILE)
    assert look.models[OPEN_TEACHER_ID] is None
    assert look.models[LOCKED_TEACHER_ID]
    version = draft(world)
    done = world.read_file(version, file.getvalue() + line().encode(), written_by="in_file")
    assert (done.added, done.skipped) == (1, 3)
    reasons = [n.reason for n in world.service.imports.notes(done.id, after=None, limit=9)]
    assert "The licence gate says no" in reasons[0]
    assert reasons[1] == "The file does not say which model wrote it."
    assert reasons[2] == "The file does not say who wrote this row. Say it for the whole file."


def test_rows_of_the_test_set_are_found(world: World) -> None:
    question = "How many days do I have to report a broken window?"
    case = TestCase(case_id="c1", question=question)
    world.service.check_overlap(LINE, [case], test_set_id="t1")
    version = draft(world)
    world.read_file(version, line(question) + line("What is hail?"))
    world.service.wait_for_checks()
    (overlap,) = world.service.overlaps.list(version)
    assert (overlap.cause, overlap.case_id) == (OverlapCause.SAME_TEXT, "c1")
    with pytest.raises(VersionNotReadyError):
        world.service.freeze(version)


def test_the_preview_shows_what_the_import_will_do(world: World) -> None:
    data = "".join(line(f"Question {i}?") for i in range(1200))
    look = world.service.imports.look(world.store("{oops\n" + data), ImportSettings())
    assert (len(look.records), look.looked_at, look.skipped) == (20, 1000, 1)
    assert look.records[0].reading.problem
    assert look.shapes == {"table": 999}
    table = "Frage,Antwort,Thema\nWie lange?,Zehn Tage,Fristen\n"
    look = world.service.imports.look(world.store(table), ImportSettings())
    assert (look.skipped, look.columns) == (1, ("Frage", "Antwort", "Thema"))
    assert look.suggested is not None
    assert (look.suggested.question, look.suggested.answer) == ("Frage", "Antwort")
    look = world.service.imports.look(world.store(table), ImportSettings(columns=look.suggested))
    assert look.skipped == 0


def test_a_frozen_version_and_a_damaged_file_say_so(world: World) -> None:
    said = ImportSettings(written_by=WrittenBy.PEOPLE, licence="Made up")
    version = draft(world, chat())
    with pytest.raises(reading.FileNotReadableError):
        world.service.imports.start(version, world.store("Only text"), "a.txt", said)
    broken = world.read_file(version, b"PAR1 is not enough", "a.parquet")
    assert broken.state is jobs.JobState.FAILED
    assert "damaged" in (broken.reason or "")
    assert broken.next_step
    world.freeze(version)
    with pytest.raises(VersionFrozenError):
        world.service.imports.start(version, world.store(line()), "a.jsonl", said)


def test_a_huge_file_is_read_as_a_stream(world: World) -> None:
    """The memory does not grow with the file. See E11.9.md for five million."""

    class Endless(io.RawIOBase):
        def __init__(self) -> None:
            self.left = 40_000 * len(row)
            self.at = 0

        def readable(self) -> bool:
            return True

        def seekable(self) -> bool:
            return True

        def seek(self, offset: int, whence: int = 0) -> int:
            self.at = 0
            return 0

        def readinto(self, buffer: bytearray) -> int:  # type: ignore[override]
            size = min(len(buffer) // len(row) * len(row), self.left - self.at)
            buffer[:size] = row * (size // len(row))
            self.at += size
            return size

    row, said = line().encode(), ImportSettings(written_by=WrittenBy.PEOPLE)
    file = cast(BinaryIO, io.BufferedReader(Endless()))
    layout = reading.look(io.BytesIO(row))
    tracemalloc.start()
    count = sum(understand(r, layout, said).problem is None for r in reading.records(file, layout))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert count == 40_000
    assert peak < 10_000_000


# Exports


def exported(world: World, version: str, format: ExportFormat) -> str:
    (part,) = world.service.export(version, format).files
    with world.service.open_export(part.digest) as file:
        return file.read().decode("utf-8-sig")


def test_a_cell_of_a_table_is_never_a_formula(world: World) -> None:
    evil = ["=HYPERLINK(1)", "+1", "-1", "@SUM(A1)", "\t=1", "'=already", "fine = fine"]
    version = draft(world, *(chat(text, text, category=text) for text in evil))
    rows = list(csv.reader(io.StringIO(exported(world, version, ExportFormat.CSV))))
    for cells in rows[1:]:
        assert not any(cell.startswith(("=", "+", "-", "@", "\t", "\r")) for cell in cells)
    assert rows[7][0] == "fine = fine"


def test_a_row_that_a_format_cannot_hold_stops_the_export(world: World) -> None:
    turns = (*chat().messages, *chat("And then?").messages)
    version = draft(world, chat(), replace(chat(), messages=turns))
    with pytest.raises(FormatNotPossibleError, match=r"row 2: it has several questions"):
        world.service.export(version, ExportFormat.CSV)
    assert '"history"' in exported(world, version, ExportFormat.ALPACA)


def test_the_package_describes_the_dataset(world: World) -> None:
    version = draft(world, chat("Q?", "A.", citations=(passage("d1", "p"),)))
    world.read_file(version, line(), licence="CC BY 4.0")
    package = world.service.package(version, ExportFormat.CHAT)
    assert package.name == "Sample-v1-chat.zip"
    with world.service.open_export(package.digest) as file:
        pack = zipfile.ZipFile(io.BytesIO(file.read()))
    assert pack.namelist() == ["train.jsonl", "dataset.json"]
    about = json.loads(pack.read("dataset.json"))
    assert (about["dataset"], about["version"], about["row_count"]) == ("Sample", 1, 2)
    imported, document = about["sources"]
    assert (imported["name"], imported["licence"], imported["written_by"], imported["rows"]) == (
        "SAMPLE.jsonl",
        "CC BY 4.0",
        "people",
        1,
    )
    assert (document["name"], document["rows"]) == ("Sample d1.pdf", 1)


# Uploads


def blocks(data: bytes, size: int) -> Iterator[bytes]:
    for start in range(0, len(data), size):
        yield data[start : start + size]


@pytest.mark.parametrize("size", [1, 7, 1000])
def test_the_form_of_the_desktop_app(size: int) -> None:
    content = b"line one\r\n--not the end\r\nline two\r\n"
    form = (
        b'--b0\r\nContent-Disposition: form-data; name="file"; filename="M\xc3\xbcll \\"1\\".csv"\r\n'
        b"Content-Type: text/csv\r\n\r\n" + content + b"\r\n--b0--\r\n"
    )
    source = blocks(form, size)
    name, stream = imports.file_in_form(
        'multipart/form-data; boundary="b0"', lambda: next(source, None)
    )
    assert (name, stream.read()) == ('Müll "1".csv', content)
    cut = blocks(form[:-20], size)
    _, stream = imports.file_in_form("multipart/form-data; boundary=b0", lambda: next(cut, None))
    with pytest.raises(reading.FileNotReadableError, match="incomplete"):
        stream.read()


def test_the_routes(client: TestClient) -> None:
    base = "/api/v1/datasets"
    data = (line() + "{oops\n").encode()
    raw = client.post(f"{base}/files", params={"name": "C:\\data\\rows.jsonl"}, content=data)
    form = client.post(f"{base}/files", files={"file": ("rows.jsonl", data)})
    assert (raw.status_code, raw.json()) == (201, form.json())
    assert raw.json()["name"] == "rows.jsonl"
    digest = raw.json()["digest"]
    preview = client.post(f"{base}/files/{digest}/preview", json={"settings": {}}).json()
    assert (preview["looked_at"], preview["skipped"], preview["shapes"]) == (2, 1, {"table": 1})
    assert preview["records"][0]["messages"][1]["content"] == "Ten days."
    version = client.post(f"{base}/versions", json={"project_id": PROJECT, "name": "S"}).json()
    body = {"digest": digest, "name": "rows.jsonl", "settings": {"licence": "Own"}}
    refused = client.post(f"{base}/versions/{version['id']}/imports", json=body)
    assert (refused.status_code, refused.json()["code"]) == (422, "datasets.origin_unknown")
    body["settings"] = {"licence": "Own", "written_by": "people"}
    started = client.post(f"{base}/versions/{version['id']}/imports", json=body)
    assert started.status_code == 201, started.text
    jobs.wait(started.json()["job_id"])
    (item,) = client.get(f"{base}/versions/{version['id']}/imports").json()
    assert (item["state"], item["added"], item["skipped"]) == ("succeeded", 1, 1)
    notes = client.get(f"{base}/imports/{item['id']}/notes").json()
    assert (notes["items"][0]["place"], notes["next_cursor"]) == (2, None)
    made = client.post(f"{base}/versions/{version['id']}/package", json={"format": "csv"})
    assert (made.status_code, made.json()["name"]) == (201, "S-v1-csv.zip")
    assert client.get(f"{base}/exports/{made.json()['digest']}").content[:2] == b"PK"
    # A stored file that is no export stays inside.
    assert client.get(f"{base}/exports/{digest}").status_code == 404


def test_checks_start_fresh_after_an_import(world: World) -> None:
    row = stored(chat(citations=(passage("d1", "p"),), teacher=TEACHER))
    file = io.BytesIO()
    write([replace(row, check=CheckResult.PASSED)], ExportFormat.ROWS, file)
    found = there_and_back(chat(citations=(passage("d1", "p"),)), ExportFormat.ROWS)
    assert found.citations == row.citations
    version = draft(world)
    world.service.add_rows(version, [found])
    assert world.service.list_rows(version)[0].row.check is CheckResult.NOT_CHECKED
