"""The files of the three tools, from ``fixtures/traces``, and what becomes of them."""

from __future__ import annotations

import gzip
import json
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.traces import (
    AgentTrace,
    AnswerState,
    ConsentBasis,
    LeftOut,
    Origin,
    PartKind,
    TraceFilter,
    TracesError,
)
from nx_engine.core import jobs
from nx_engine.modules.traces import tasks, wiring
from nx_engine.modules.traces.imports.choices import find
from nx_engine.modules.traces.imports.detect import UnknownLayoutError, open_file
from nx_engine.modules.traces.imports.entries import Entry, Field, Unit
from nx_engine.modules.traces.imports.files import FileTooLargeError, NotAnImportError
from nx_engine.modules.traces.imports.messages import hear
from nx_engine.modules.traces.imports.opentelemetry import UnknownVersionError
from nx_engine.modules.traces.imports.work import (
    CannotCleanError,
    FileGoneError,
    ImportNotFoundError,
    ImportStartedError,
    ImportState,
    Look,
)
from nx_engine.modules.traces.models import TraceRow
from nx_engine.modules.traces.shape import NotReadableError
from nx_engine.modules.traces.tests.contract_checks import AGENT, PROJECT
from nx_engine.modules.traces.tests.standins import World
from nx_engine.testing import JobInTest

FILES = Path(__file__).parents[5] / "fixtures" / "traces"
PERSONAL = ("Mara Beispiel", "mara.beispiel@example.com", "+49 170 5550123", "sample-user-1")


@pytest.fixture
def world() -> World:
    world = World.with_agents()
    world.time = datetime(2026, 11, 3, tzinfo=UTC)
    return world


def add(world: World, name: str) -> tuple[str, Look]:
    import_id = world.traces.imports.add(AGENT, name, (FILES / name).read_bytes())
    return import_id, world.traces.imports.look(import_id)


def run(world: World, name: str, **choice: Any) -> Mapping[str, int]:
    """Imports a file with what the app proposes, and gives the counts."""
    import_id, look = add(world, name)
    world.traces.imports.start(import_id, replace(look.proposed, **choice))
    world.work()
    row = world.traces.imports.row(import_id)
    assert row.state == ImportState.DONE, row.problem
    return row.counts


def stored(world: World, **where: Any) -> list[AgentTrace]:
    """The oldest first."""
    return list(world.traces.list_traces(TraceFilter(**where)).items)[::-1]


# Each tool

CALLS = {
    "langfuse-observations.jsonl": Origin.LANGFUSE,
    "langfuse-observations.csv": Origin.LANGFUSE,
    "langfuse-api.json": Origin.LANGFUSE,
    "braintrust-logs.jsonl": Origin.BRAINTRUST,
    "braintrust-api.json": Origin.BRAINTRUST,
    "opentelemetry-spans.jsonl": Origin.OPENTELEMETRY,
}


@pytest.mark.parametrize(("name", "origin"), CALLS.items())
def test_a_file_of_each_tool(world: World, name: str, origin: Origin) -> None:
    counts = run(world, name)
    traces = stored(world)
    assert counts["no_consent"] == 1
    assert counts["stored"] == len(traces) == counts["read"] - 1
    assert {trace.origin for trace in traces} == {origin}
    assert {trace.consent for trace in traces} == {ConsentBasis.REQUEST}

    first, second, third = traces[:3]
    assert "Which papers does a storm claim need?" in first.question
    assert first.answer_text == "SAMPLE: The claim form and photos of the damage."
    assert [message.role for message in first.messages] == ["system", "user"]
    assert (first.model, first.input_tokens, first.output_tokens) == ("sample-model", 40, 20)
    assert first.total_ms == 1500
    assert second.question == "SAMPLE: And how long does it take?"
    assert second.conversation_id == first.conversation_id != third.conversation_id
    assert third.answer is not None
    [call] = third.answer.parts
    assert (call.kind, call.name) == (PartKind.TOOL_CALL, "look_up_claim")
    assert json.loads(call.text) == {"claim": "SAMPLE-17", "phone": "[PHONE]"}

    failed = [trace for trace in traces if trace.state is AnswerState.FAILED]
    assert [trace.question for trace in failed] == ["SAMPLE: Is hail damage to a car covered?"]
    assert "did not agree" not in repr(traces)
    for value in PERSONAL:
        assert value not in repr(traces)


def test_a_long_answer_that_was_cut(world: World) -> None:
    run(world, "langfuse-observations.jsonl")
    [cut] = stored(world, states=frozenset({AnswerState.CUT_OFF}))
    assert cut.answer_text == "SAMPLE: Dear"


def test_the_result_of_a_tool_keeps_its_place(world: World) -> None:
    run(world, "opentelemetry-spans.jsonl")
    after = next(trace for trace in stored(world) if trace.answer_text == "SAMPLE: It is open.")
    assert [message.role for message in after.messages] == ["user", "assistant", "tool"]
    [result] = after.messages[2].parts
    assert (result.kind, result.call_id) == (PartKind.TOOL_RESULT, "call_1")
    assert json.loads(result.text) == {"state": "open"}


def test_older_ways_of_opentelemetry(world: World) -> None:
    run(world, "opentelemetry-older.jsonl", everybody_agreed="Our own test. Made up.")
    first, second, third = stored(world)
    for trace in (first, second):
        assert [message.role for message in trace.messages] == ["system", "user"]
        assert trace.answer_text == "SAMPLE: The claim form and photos of the damage."
        assert trace.consent is ConsentBasis.FILE
    assert first.state is AnswerState.CUT_OFF
    assert third.question == "SAMPLE: And how long does it take?"


def test_one_downloaded_trace(world: World) -> None:
    import_id, look = add(world, "langfuse-trace.json")
    assert (look.calls, look.runs) == (1, 1)
    # The person is named at the trace only, and its calls get it from there.
    assert look.proposed.paths[Field.USER] == "/user_id"
    world.traces.imports.start(import_id, look.proposed)
    world.work()
    [trace] = stored(world)
    assert trace.task == "claims"
    assert world.traces.reading.row(trace.id).user_digest


def test_whole_runs_and_not_each_call(world: World) -> None:
    _, look = add(world, "langfuse-traces.jsonl")
    assert (look.calls, look.runs, look.proposed.unit) == (0, 2, Unit.RUNS)
    run(
        world,
        "langfuse-traces.jsonl",
        everybody_agreed="Our own test. Made up.",
        paths=dict(look.proposed.paths)
        | {Field.INPUT: "/input/question", Field.OUTPUT: "/output/answer"},
    )
    first, second = stored(world)
    assert first.answer_text == "SAMPLE: The claim form and photos of the damage."
    assert second.question == "SAMPLE: And how long does it take?"
    assert first.conversation_id == second.conversation_id
    counts = run(world, "opentelemetry-spans.jsonl", unit=Unit.RUNS)
    assert counts["read"] == 6, "the outermost step of each trace"
    assert counts["no_consent"] == 2, "one of them is a call of a web page, which says nothing"


def test_a_packed_file(world: World) -> None:
    data = gzip.compress((FILES / "braintrust-logs.jsonl").read_bytes())
    import_id = world.traces.imports.add(AGENT, "logs.jsonl.gz", data)
    assert world.traces.imports.look(import_id).calls == 5


# What cannot be read


def test_an_unknown_version_is_refused_and_named(world: World) -> None:
    with pytest.raises(UnknownVersionError, match=r"version 1\.99\.0 .* up to version 1\.41\.0"):
        add(world, "opentelemetry-unknown-version.jsonl")
    assert world.traces.imports.rows() == []


@pytest.mark.parametrize(
    ("url", "named"),
    [
        ("https://opentelemetry.io/schemas/2.0.0", "2.0.0"),
        ("https://opentelemetry.io/schemas/gen-ai/1.60.0", "1.60.0"),
        ("https://example.com/other/7.1-beta", "7.1-beta"),
        ("https://example.com/other", "without a number"),
    ],
)
def test_versions_of_opentelemetry(url: str, named: str) -> None:
    data = (FILES / "opentelemetry-unknown-version.jsonl").read_text()
    data = data.replace("https://opentelemetry.io/schemas/1.99.0", url)
    with pytest.raises(UnknownVersionError) as problem:
        list(open_file(data.encode()).entries())
    assert problem.value.version == named


@pytest.mark.parametrize(
    ("data", "words"),
    [
        (b"", "is empty"),
        (b"  \n ", "is empty"),
        (b"[]", "no entry"),
        (b'{"events": []}', "no entry"),
        (b"[1, 2]", "Entry 1 of this file is not an object"),
        (b"[{]", "damaged in line 1"),
        (b'{"_xact_id": 1}\n{"a": ', "Line 2 of this file is not valid JSON"),
        (b"[" * 200_000, "nested too deeply"),
        (b"\xff\xfe\x00", "not a text file"),
        (b"PAR1....", "Parquet"),
        (b"PK\x03\x04", "ZIP"),
        (b"\x1f\x8b\x08broken", "GZIP file is damaged"),
        (b'{"resourceLogs": []}', "has logs and no traces"),
        (b'{"resourceMetrics": []}', "has metrics and no traces"),
        (b'{"resourceSpans": []}', "no request of an agent"),
    ],
)
def test_files_that_cannot_be_read(world: World, data: bytes, words: str) -> None:
    with pytest.raises(NotAnImportError, match=words):
        world.traces.imports.add(AGENT, "x.json", data)


def test_a_file_of_another_tool_is_refused_without_its_values(world: World) -> None:
    data = json.dumps({"run_id": "Mara Beispiel", "inputs": {"secret": 1}}).encode()
    with pytest.raises(UnknownLayoutError) as problem:
        world.traces.imports.add(AGENT, "x.json", data)
    assert "run_id, inputs" in problem.value.detail
    assert "Mara" not in problem.value.detail


def test_a_damaged_end_is_found_before_anything_is_stored(world: World) -> None:
    data = (FILES / "braintrust-logs.jsonl").read_bytes()[:-30]
    with pytest.raises(NotAnImportError, match="Line 6"):
        world.traces.imports.add(AGENT, "x.jsonl", data)


def test_too_large(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    from nx_engine.modules.traces.imports import files, work

    monkeypatch.setattr(work, "MAX_BYTES", 10)
    with pytest.raises(FileTooLargeError):
        world.traces.imports.add(AGENT, "x", b"x" * 11)
    monkeypatch.setattr(files, "MAX_UNPACKED", 1000)
    with pytest.raises(FileTooLargeError):
        open_file(gzip.compress(b" " * 5_000_000))


# The choice


def test_a_trial_stores_nothing_and_shows_no_personal_data(world: World) -> None:
    import_id, look = add(world, "langfuse-observations.jsonl")
    trial = world.traces.imports.try_out(import_id, look.proposed)
    assert (trial.total, trial.left_out) == (6, {LeftOut.NO_CONSENT: 1})
    assert len(trial.examples) == 3
    assert "I am [PERSON], [EMAIL]." in trial.examples[0].messages[1].text
    assert world.traces.counts().stored == 0
    world.cleaner.trouble = "It is not there yet."
    trial = world.traces.imports.try_out(import_id, look.proposed)
    assert (trial.examples, trial.problem) == ([], "It is not there yet.")


def test_the_time_of_a_request_counts_from_its_day(world: World) -> None:
    world.time = datetime(2026, 11, 2, tzinfo=UTC) + timedelta(days=30, hours=9, minutes=8)
    counts = run(world, "langfuse-observations.jsonl", keep_days=30)
    assert (counts["time_is_over"], counts["stored"]) == (2, 3)


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"paths": {}}, "with the question"),
        ({"paths": {Field.INPUT: "/input"}}, "with the answer"),
        ({"paths": {Field.INPUT: "/input", Field.OUTPUT: "/output"}}, "holds the consent"),
        ({"yes_value": " "}, "means yes"),
        ({"keep_days": 0}, "from 1 to"),
    ],
)
def test_a_choice_that_cannot_be(world: World, changes: dict[str, Any], words: str) -> None:
    with pytest.raises(TracesError, match=words):
        run(world, "langfuse-observations.jsonl", **changes)
    assert world.traces.counts().stored == 0


def test_a_field_deep_inside() -> None:
    fields = {"a/b": {"c~d": '{"e": [1]}'}}
    assert find(fields, "/a~1b/c~0d/e") == [1]
    assert find(fields, "/a~1b/nothing/e") is None
    assert find(fields, "") is None


# The import


def test_the_same_file_twice_is_stored_once(world: World) -> None:
    first = run(world, "langfuse-observations.jsonl")
    again = run(world, "langfuse-api.json")
    assert (first["stored"], again["stored"], again["known"]) == (5, 0, 5)
    assert world.traces.counts().stored == 5


def test_what_was_agreed_is_in_the_log(world: World) -> None:
    import_id, look = add(world, "opentelemetry-older.jsonl")
    choice = replace(look.proposed, everybody_agreed="They signed\n a paper. Made up.")
    world.traces.imports.start(import_id, choice)
    started = world.security.audit.entries[-1]
    assert (started.action, started.project_id) == ("traces.import_started", PROJECT)
    assert started.details["everybody_agreed"] == "They signed a paper. Made up."
    world.work()
    ended = world.security.audit.entries[-1]
    assert (ended.action, ended.details["stored_count"]) == ("traces.import_ended", 3)
    [row] = world.traces.imports.rows(PROJECT)
    assert (row.file_name, row.made_by) == (
        "opentelemetry-older.jsonl",
        world.security.identity.current().name,
    )


def test_nothing_of_the_file_is_kept(world: World, tmp_path: Path) -> None:
    world = World.with_agents(tmp_path)
    world.time = datetime(2026, 11, 3, tzinfo=UTC)
    run(world, "langfuse-observations.jsonl")
    said = repr(world.security.audit.entries) + repr(world.published)
    world.database.close()
    written = b"".join(path.read_bytes() for path in tmp_path.rglob("*") if path.is_file())
    assert b"Which papers does a storm claim need" in written
    for value in PERSONAL:
        assert value.encode() not in written, value
        assert value not in said, value


def test_when_the_clean_up_ends_the_import_stops(world: World) -> None:
    import_id, look = add(world, "langfuse-observations.jsonl")
    world.traces.imports.start(import_id, look.proposed)
    world.cleaner.fails_for = ""
    world.work()
    row = world.traces.imports.row(import_id)
    assert (row.state, world.traces.counts().stored) == (ImportState.FAILED, 0)
    assert row.problem is not None
    assert "could not be removed" in row.problem
    import_id, look = add(world, "langfuse-observations.jsonl")
    with pytest.raises(CannotCleanError):
        world.traces.imports.start(import_id, look.proposed)


def test_an_import_starts_once(world: World) -> None:
    import_id, look = add(world, "langfuse-observations.jsonl")
    world.traces.imports.start(import_id, look.proposed)
    with pytest.raises(ImportStartedError):
        world.traces.imports.start(import_id, look.proposed)
    assert world.traces.of_a_project.project_blockers(PROJECT, "delete")  # type: ignore[arg-type]


def test_a_file_that_nobody_uses_goes(world: World) -> None:
    import_id, look = add(world, "langfuse-observations.jsonl")
    started, _ = add(world, "langfuse-observations.jsonl")
    world.traces.imports.start(started, look.proposed)
    world.time += timedelta(minutes=31)
    world.traces.imports.drop_old()
    with pytest.raises(ImportNotFoundError):
        world.traces.imports.look(import_id)
    assert world.traces.imports.look(started), "this one is in use"
    another, _ = add(world, "langfuse-observations.jsonl")
    world.traces.imports.forget(another)
    with pytest.raises(ImportNotFoundError):
        world.traces.imports.look(another)


def test_an_import_does_not_outlive_the_app(world: World) -> None:
    import_id, look = add(world, "langfuse-observations.jsonl")
    waiting, _ = add(world, "langfuse-observations.jsonl")
    world.traces.imports.start(import_id, look.proposed)
    world.traces.imports._held.clear()
    with pytest.raises(FileGoneError):
        world.traces.imports.look(import_id)
    world.traces.imports.end_lost()
    assert world.traces.imports.row(import_id).state == ImportState.RUNNING, "its job says so"
    world.jobs.waiting.clear()
    world.traces.imports.end_lost()
    world.traces.imports.drop_old()
    row = world.traces.imports.row(import_id)
    assert (row.state, row.problem) == (
        ImportState.FAILED,
        "The import was stopped before the end.",
    )
    with pytest.raises(ImportNotFoundError):
        world.traces.imports.row(waiting)


def test_the_job_ends_with_the_import(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(wiring, "service", lambda: world.traces)

    def ended(*, stopping: bool = False) -> tuple[str, JobInTest]:
        import_id, look = add(world, "langfuse-observations.jsonl")
        world.traces.imports.start(import_id, look.proposed)
        job = JobInTest(tmp_path, None, PROJECT)
        job.stopping = stopping
        with suppress(jobs.JobFailedError):
            tasks.import_file(job, {"import_id": import_id})
        return world.traces.imports.row(import_id).state, job

    assert ended(stopping=True)[0] == ImportState.CANCELLED
    assert world.traces.counts().stored == 0
    state, job = ended()
    assert (state, job.steps) == (ImportState.DONE, [(6, 6, None)])
    world.traces.forgetting.remove(TraceRow.at < world.time, "traces.deleted", PROJECT)
    world.cleaner.fails_for = ""
    assert ended()[0] == ImportState.FAILED


def test_an_agent_that_is_not_there(world: World) -> None:
    with pytest.raises(TracesError, match="not there"):
        world.traces.imports.add("nobody", "x", b"{}")


# What programs note as their input and output

TEXT = "SAMPLE"


@pytest.mark.parametrize(
    ("given", "roles"),
    [
        (TEXT, ["user"]),
        (json.dumps([{"role": "user", "content": TEXT}]), ["user"]),
        ({"question": TEXT}, ["user"]),
        ({"question": TEXT, "language": "en"}, ["user"]),
        ({"role": "user", "content": TEXT}, ["user"]),
        (
            [[{"type": "system", "content": "x"}, {"type": "human", "content": TEXT}]],
            ["system", "user"],
        ),
        ({"system": "x", "messages": [{"role": "user", "content": TEXT}]}, ["system", "user"]),
        ({"instructions": "x", "input": TEXT}, ["system", "user"]),
        (
            {
                "messages": [
                    {"role": "user", "content": TEXT},
                    {
                        "role": "assistant",
                        "content": [{"type": "tool_use", "id": "1", "name": "f", "input": {}}],
                    },
                    {
                        "role": "user",
                        "content": [{"type": "tool_result", "tool_use_id": "1", "content": "x"}],
                    },
                ]
            },
            ["user", "assistant", "tool"],
        ),
        (
            {
                "input": [
                    {"role": "user", "content": [{"type": "input_text", "text": TEXT}]},
                    {"type": "reasoning", "summary": []},
                    {"type": "function_call", "call_id": "1", "name": "f", "arguments": "{}"},
                    {"type": "function_call_output", "call_id": "1", "output": "x"},
                ]
            },
            ["user", "assistant", "assistant", "tool"],
        ),
        ([TEXT], ["user"]),
        (42, ["user"]),
        ({"a": {"b": [TEXT]}}, ["user"]),
    ],
)
def test_ways_to_ask(given: object, roles: list[str]) -> None:
    said = hear(given, None).said
    assert [message.role for message in said.messages] == roles
    assert said.answer is None


@pytest.mark.parametrize(
    ("answered", "reason"),
    [
        (TEXT, None),
        ({"content": TEXT}, None),
        ({"answer": TEXT}, None),
        (
            {
                "choices": [
                    {"message": {"role": "assistant", "content": TEXT}, "finish_reason": "stop"}
                ]
            },
            "stop",
        ),
        (
            [
                {"message": {"content": TEXT}, "finish_reason": "length"},
                {"message": {"content": "b"}},
            ],
            "length",
        ),
        (
            {
                "role": "assistant",
                "content": [{"type": "text", "text": TEXT}],
                "stop_reason": "end_turn",
            },
            "end_turn",
        ),
        (
            [
                {
                    "role": "assistant",
                    "parts": [{"type": "text", "content": TEXT}],
                    "finish_reason": "stop",
                }
            ],
            "stop",
        ),
        (
            {
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": TEXT}],
                    }
                ]
            },
            None,
        ),
        ([{"type": "text", "text": TEXT}], None),
    ],
)
def test_ways_to_answer(answered: object, reason: str | None) -> None:
    heard = hear("x", answered)
    assert heard.said.answer is not None
    assert heard.said.answer.role == "assistant"
    assert heard.said.answer.text == TEXT
    assert heard.finish_reason == reason


@pytest.mark.parametrize("given", [None, "", [], {}])
def test_without_a_question(given: object) -> None:
    with pytest.raises(NotReadableError):
        hear(given, "x")


def test_times_and_ids_that_are_not_there() -> None:
    rows = [
        {"id": "1", "trace_id": "t", "type": "GENERATION", "start_time": "2026-11-02 09:00:00"},
        {"id": "", "trace_id": "t", "type": "GENERATION", "start_time": "2026-11-02 09:00:00"},
        {"id": "3", "trace_id": "t", "type": "GENERATION", "start_time": "yesterday"},
    ]
    entries = list(open_file(json.dumps(rows).encode()).entries())
    assert [isinstance(entry, Entry) for entry in entries] == [True, False, False]
