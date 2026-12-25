"""Routes of `traces`. The app adds `/api/v1/traces` in front of each path."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, cast

import anyio.to_thread
from fastapi import APIRouter, Query, Request
from pydantic import Field as Limits

from nx_engine.contracts.traces import (
    AgentTrace,
    AnswerState,
    ConsentBasis,
    LeftOut,
    Origin,
    Part,
    PartKind,
    TraceFilter,
    TraceMessage,
    Traces,
)
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery
from nx_engine.modules.traces.capture import (
    LONGEST_REASON,
    MOST_KEEP_DAYS,
    AgentCapture,
    CaptureChoice,
)
from nx_engine.modules.traces.imports.choices import ImportChoice
from nx_engine.modules.traces.imports.entries import Field, Unit
from nx_engine.modules.traces.imports.files import MAX_BYTES, FileTooLargeError
from nx_engine.modules.traces.imports.work import ImportState, Look
from nx_engine.modules.traces.models import ImportRow, TraceRow
from nx_engine.modules.traces.reading import trace_of
from nx_engine.modules.traces.service import TracesService
from nx_engine.modules.traces.upload import in_form

router = APIRouter()

LOOK = {"x-right": "look"}
READ = {"x-right": "read_content"}
_SHORT = 200


def _service() -> TracesService:
    return cast(TracesService, registry.get(Traces))


# What goes over the wire

# The description of the API names a type by its class, and other modules have an ``AnswerState``
# and a ``LeftOut`` too. So these two have names of their own, with the values of the contract.


class TraceState(StrEnum):
    COMPLETE = "complete"
    CUT_OFF = "cut_off"
    FAILED = "failed"


class TraceLeftOut(StrEnum):
    NO_CONSENT = "no_consent"
    CLEANING_FAILED = "cleaning_failed"
    HELD_BACK = "held_back"
    LANGUAGE_NOT_CHECKED = "language_not_checked"
    TOO_LARGE = "too_large"
    NO_ROOM = "no_room"
    NOT_READABLE = "not_readable"
    TIME_IS_OVER = "time_is_over"


class CaptureSettings(ContractModel):
    """What is captured of one agent."""

    is_on: bool
    needs_yes: bool
    """Each request has to say yes. Else `reason` says why everybody agreed."""
    reason: Annotated[str, Limits(max_length=LONGEST_REASON + 100)] = ""
    keep_days: Annotated[int, Limits(ge=1, le=MOST_KEEP_DAYS)]
    local_only: bool
    """The texts may not go to a model outside of the company."""


class CapturedAgent(ContractModel):
    agent_id: str
    agent_name: str
    project_id: str
    settings: CaptureSettings
    changed_by: str | None
    changed_at: UtcDatetime | None


class CaptureOverview(ContractModel):
    problem: str | None
    """Why nothing is captured now, although agents are switched on."""
    agents: list[CapturedAgent]


class TracePart(ContractModel):
    kind: PartKind
    text: str
    name: str
    call_id: str


class MessageView(ContractModel):
    role: str
    parts: list[TracePart]


class TraceSummary(ContractModel):
    id: str
    project_id: str
    agent_id: str
    at: UtcDatetime
    question: str
    """The start of it."""
    answer: str
    """The start of it. Empty when the model called a tool, or gave no answer."""
    state: TraceState
    origin: Origin
    consent: ConsentBasis
    keep_until: UtcDatetime
    is_text_only: bool


class SameConversation(ContractModel):
    id: str
    at: UtcDatetime
    question: str


class TraceDetails(TraceSummary):
    messages: list[MessageView]
    full_answer: MessageView | None
    conversation: list[SameConversation]
    """All requests of the conversation, the oldest first, with this one."""
    local_only: bool
    task: str | None
    line_id: str | None
    version_id: str | None
    model: str | None
    error_code: str | None
    input_tokens: int | None
    output_tokens: int | None
    total_ms: float | None
    redactions: dict[str, int]
    language_known: bool
    """False when the app was not sure about the language, so it may have missed more."""


class TraceNumbers(ContractModel):
    stored: int
    left_out: dict[TraceLeftOut, int]
    why_none: str | None
    """Why the project gets no new traces now."""


class TraceImportSettings(ContractModel):
    unit: Unit
    paths: dict[Field, Annotated[str, Limits(max_length=300)]]
    """Where each field is, such as `/metadata/user`."""
    yes_value: Annotated[str, Limits(max_length=100)] = "true"
    everybody_agreed: Annotated[str, Limits(max_length=LONGEST_REASON + 100)] = ""
    keep_days: Annotated[int, Limits(ge=1, le=MOST_KEEP_DAYS)]
    local_only: bool = True


class ImportFile(ContractModel):
    """What the app found in a file."""

    id: str
    agent_id: str
    file_name: str
    origin: Origin
    layout: str
    calls: int
    runs: int
    skipped: int
    first_at: UtcDatetime
    last_at: UtcDatetime
    paths: list[str]
    proposed: TraceImportSettings


class ImportExample(ContractModel):
    at: UtcDatetime
    messages: list[MessageView]
    answer: MessageView | None
    state: TraceState


class ImportTrial(ContractModel):
    total: int
    left_out: dict[TraceLeftOut, int]
    examples: list[ImportExample]
    problem: str | None


class TraceImport(ContractModel):
    id: str
    project_id: str
    agent_id: str
    file_name: str
    origin: Origin
    layout: str
    state: ImportState
    problem: str | None
    read: int
    stored: int
    known: int
    """Those that were stored before."""
    left_out: dict[TraceLeftOut, int]
    everybody_agreed: str
    made_by: str
    made_at: UtcDatetime
    done_at: UtcDatetime | None
    job_id: str | None


# Capture


@router.get("/agents", openapi_extra=LOOK)
def list_captured_agents(project_id: str | None = None) -> CaptureOverview:
    """Every agent, and what is captured of it."""
    service = _service()
    return CaptureOverview(
        problem=service.capture.problem(),
        agents=[_agent(it) for it in service.agents(project_id)],
    )


@router.put(
    "/agents/{agent_id}/capture",
    openapi_extra={"x-right": "build", "x-audit": ["traces.capture_changed"]},
)
def change_capture(agent_id: Id, body: CaptureSettings) -> CapturedAgent:
    """Switch capture on or off. A shorter time also counts for the traces that are there."""
    service = _service()
    service.change_capture(agent_id, CaptureChoice(**body.model_dump()))
    return next(_agent(it) for it in service.agents() if it.agent_id == agent_id)


# Traces


@router.get("/counts", openapi_extra=LOOK)
def count_traces(
    project_id: str | None = None,
    agent_id: str | None = None,
    since: UtcDatetime | None = None,
    until: UtcDatetime | None = None,
) -> TraceNumbers:
    """How many are stored, and how many were left out for which reason."""
    service = _service()
    found = service.counts(
        TraceFilter(project_id=project_id, agent_id=agent_id, since=since, until=until)
    )
    why = service.why_none(project_id) if project_id is not None else None
    return TraceNumbers(stored=found.stored, left_out=_left_out(found.left_out), why_none=why)


@router.get("/items", openapi_extra=READ)
def list_traces(
    page: PageQuery,
    project_id: str | None = None,
    agent_id: str | None = None,
    since: UtcDatetime | None = None,
    until: UtcDatetime | None = None,
    state: Annotated[list[TraceState], Query()] = [],  # noqa: B006 - FastAPI copies it
    origin: Annotated[list[Origin], Query()] = [],  # noqa: B006
) -> Page[TraceSummary]:
    """The newest first, with the start of each question and answer."""
    found = _service().list_traces(
        TraceFilter(
            project_id=project_id,
            agent_id=agent_id,
            since=since,
            until=until,
            states=frozenset(AnswerState(it) for it in state),
            origins=frozenset(origin),
        ),
        cursor=page.cursor,
        limit=page.limit,
    )
    items = [TraceSummary(**_summary(trace)) for trace in found.items]
    return Page(items=items, next_cursor=found.next_cursor)


@router.get("/items/{trace_id}", openapi_extra=READ)
def get_trace(trace_id: Id) -> TraceDetails:
    """One trace with everything that is stored of it."""
    row, conversation = _service().open_trace(trace_id)
    return _details(row, conversation)


@router.delete(
    "/items/{trace_id}",
    status_code=204,
    openapi_extra={"x-right": "build", "x-audit": ["traces.deleted"]},
)
def delete_trace(trace_id: Id) -> None:
    """Delete one trace, for example because something personal is still in it."""
    _service().delete_trace(trace_id)


# Import


@router.post(
    "/agents/{agent_id}/files",
    status_code=201,
    openapi_extra={
        "x-right": "build",
        "x-audit": "Changes nothing: the file stays in the memory until its import starts.",
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}},
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "properties": {"file": {"type": "string", "format": "binary"}},
                    }
                },
            },
        },
    },
)
async def choose_trace_file(
    agent_id: Id, request: Request, name: Annotated[str, Query(max_length=400)] = "file"
) -> ImportFile:
    """Look at a file of Langfuse, Braintrust or OpenTelemetry.

    A browser sends the file as the body, with its `name`. The desktop app sends a form.
    """
    parts, size = [], 0
    async for part in request.stream():
        size += len(part)
        # A form is a little longer than the file in it.
        if size > MAX_BYTES + 10_000:
            raise FileTooLargeError(f"This file has more than {MAX_BYTES // 1_000_000} MB.")
        parts.append(part)
    content_type = request.headers.get("content-type", "")

    def look() -> ImportFile:
        data, file_name = b"".join(parts), name
        parts.clear()
        if content_type.lower().startswith("multipart/form-data"):
            file_name, data = in_form(content_type, data)
        imports = _service().imports
        import_id = imports.add(agent_id, file_name, data)
        return _file(imports.row(import_id), imports.look(import_id))

    return await anyio.to_thread.run_sync(look)


@router.get("/imports", openapi_extra=LOOK)
def list_trace_imports(project_id: str | None = None) -> list[TraceImport]:
    """The last 100, the newest first."""
    return [_import(row) for row in _service().imports.rows(project_id)]


@router.get("/imports/{import_id}", openapi_extra=LOOK)
def get_trace_import(import_id: Id) -> TraceImport:
    """How far one import is, and what it stored and left out."""
    return _import(_service().imports.row(import_id))


@router.post(
    "/imports/{import_id}/trial",
    openapi_extra={
        "x-right": "build",
        "x-audit": "Changes nothing: it shows what the import would do.",
    },
)
def try_trace_import(import_id: Id, body: TraceImportSettings) -> ImportTrial:
    """Read the whole file with these fields, and show three entries without personal data."""
    trial = _service().imports.try_out(import_id, _choice(body))
    return ImportTrial(
        total=trial.total,
        left_out=_left_out(trial.left_out),
        examples=[
            ImportExample(
                at=it.at,
                messages=[_message(message) for message in it.messages],
                answer=_message(it.answer) if it.answer is not None else None,
                state=TraceState(it.state),
            )
            for it in trial.examples
        ],
        problem=trial.problem,
    )


@router.post(
    "/imports/{import_id}/start",
    status_code=202,
    openapi_extra={
        "x-right": "build",
        "x-audit": ["traces.import_started", "traces.import_ended"],
    },
)
def start_trace_import(import_id: Id, body: TraceImportSettings) -> TraceImport:
    """Store the traces of the file, in the background."""
    imports = _service().imports
    imports.start(import_id, _choice(body))
    return _import(imports.row(import_id))


@router.delete(
    "/imports/{import_id}",
    status_code=204,
    openapi_extra={
        "x-right": "build",
        "x-audit": "Lets go of a file that was not imported, or cancels the job. The job notes it.",
    },
)
def cancel_trace_import(import_id: Id) -> None:
    """Let go of the file, or stop the import. What it has stored stays."""
    _service().imports.forget(import_id)


# From the module to the wire


def _agent(it: AgentCapture) -> CapturedAgent:
    choice = it.choice
    return CapturedAgent(
        agent_id=it.agent_id,
        agent_name=it.agent_name,
        project_id=it.project_id,
        settings=CaptureSettings(
            is_on=choice.is_on,
            needs_yes=choice.needs_yes,
            reason=choice.reason,
            keep_days=choice.keep_days,
            local_only=choice.local_only,
        ),
        changed_by=it.changed_by,
        changed_at=it.changed_at,
    )


def _left_out(counts: Mapping[LeftOut, int]) -> dict[TraceLeftOut, int]:
    return {TraceLeftOut(reason): count for reason, count in counts.items()}


def _short(text: str) -> str:
    text = " ".join(text[: _SHORT * 3].split())
    return text if len(text) <= _SHORT else f"{text[: _SHORT - 1]}…"


def _summary(trace: AgentTrace) -> dict[str, Any]:
    return {
        "id": trace.id,
        "project_id": trace.project_id,
        "agent_id": trace.agent_id,
        "at": trace.at,
        "question": _short(trace.question),
        "answer": _short(trace.answer_text),
        "state": TraceState(trace.state),
        "origin": trace.origin,
        "consent": trace.consent,
        "keep_until": trace.keep_until,
        "is_text_only": trace.is_text_only,
    }


def _details(row: TraceRow, conversation: list[tuple[str, datetime, str]]) -> TraceDetails:
    trace = trace_of(row)
    return TraceDetails(
        **_summary(trace),
        messages=[_message(message) for message in trace.messages],
        full_answer=_message(trace.answer) if trace.answer is not None else None,
        conversation=[
            SameConversation(id=trace_id, at=at, question=_short(question))
            for trace_id, at, question in conversation
        ],
        local_only=trace.local_only,
        task=trace.task,
        line_id=trace.line_id,
        version_id=trace.version_id,
        model=trace.model,
        error_code=trace.error_code,
        input_tokens=trace.input_tokens,
        output_tokens=trace.output_tokens,
        total_ms=trace.total_ms,
        redactions=dict(trace.redactions),
        language_known=row.language_known,
    )


def _message(message: TraceMessage) -> MessageView:
    return MessageView(role=message.role, parts=[_part(part) for part in message.parts])


def _part(part: Part) -> TracePart:
    return TracePart(kind=part.kind, text=part.text, name=part.name, call_id=part.call_id)


def _choice(body: TraceImportSettings) -> ImportChoice:
    return ImportChoice(
        unit=body.unit,
        paths={which: path for which, path in body.paths.items() if path},
        yes_value=body.yes_value,
        everybody_agreed=body.everybody_agreed,
        keep_days=body.keep_days,
        local_only=body.local_only,
    )


def _file(row: ImportRow, look: Look) -> ImportFile:
    proposed = look.proposed
    return ImportFile(
        id=row.id,
        agent_id=row.agent_id,
        file_name=row.file_name,
        origin=Origin(row.origin),
        layout=row.layout,
        calls=look.calls,
        runs=look.runs,
        skipped=look.skipped,
        first_at=look.first_at,
        last_at=look.last_at,
        paths=list(look.paths),
        proposed=TraceImportSettings(
            unit=proposed.unit,
            paths=dict(proposed.paths),
            yes_value=proposed.yes_value,
            keep_days=proposed.keep_days,
            local_only=proposed.local_only,
        ),
    )


def _import(row: ImportRow) -> TraceImport:
    counts: Mapping[str, int] = row.counts
    return TraceImport(
        id=row.id,
        project_id=row.project_id,
        agent_id=row.agent_id,
        file_name=row.file_name,
        origin=Origin(row.origin),
        layout=row.layout,
        state=ImportState(row.state),
        problem=row.problem,
        read=counts.get("read", 0),
        stored=counts.get("stored", 0),
        known=counts.get("known", 0),
        left_out={it: counts[it] for it in TraceLeftOut if counts.get(it)},
        everybody_agreed=row.settings.get("everybody_agreed", ""),
        made_by=row.made_by,
        made_at=row.made_at,
        done_at=row.done_at,
        job_id=row.job_id,
    )
