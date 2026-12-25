"""Routes for tuning jobs in the format of OpenAI (INT-6), and for the choices of a person that they need."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import timedelta
from typing import Annotated, Any, Literal

from anyio import from_thread, to_thread
from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field

from nx_engine.contracts.api import AccessState, Api
from nx_engine.core import host, registry
from nx_engine.core.api import API_PREFIX
from nx_engine.core.types import ContractModel, Id, UtcDatetime

from .models import TuningFileRow, TuningJobRow
from .tuning import files, jobs, show, wire
from .tuning.form import parts
from .tuning.lines import TuningChoices, TuningSettings, change, settings_of

router = APIRouter()
scripts = APIRouter(prefix="/openai/{line_id}", route_class=wire.AsOpenAI)
"""The address that a script gets as `base_url`."""

type FileId = Annotated[str, Path(max_length=100)]
type JobId = Annotated[str, Path(max_length=100)]
type After = Annotated[str | None, Query(max_length=100)]
type Limit = Annotated[int, Query(ge=1, le=wire.MOST_ON_A_PAGE)]

BLOCK = 1024 * 1024


# --- the page of the app ---


class TuningJobSummary(ContractModel):
    """One tuning job, for the page of the app."""

    id: str
    model: str = Field(description="As the script wrote it")
    model_id: str
    status: str
    dataset_version_id: str | None
    run_id: str | None
    version_id: str | None
    waits_for: str | None = Field(description="What a person has to do")
    next_step: str | None
    place: str | None = Field(description="The page in the app where they do it")
    problem: str | None
    created_at: UtcDatetime
    ended_at: UtcDatetime | None


class TuningOverview(ContractModel):
    settings: TuningSettings
    address: str | None = Field(
        description="The `base_url` for a script on this computer. Empty on a team server, where it begins with the "
        "address of the server"
    )
    is_on: bool = Field(description="False while the app answers no scripts")
    jobs: Sequence[TuningJobSummary] = Field(description="The newest 100")


@router.get("/lines/{line_id}/tuning", openapi_extra={"x-right": "look"})
def get_tuning(line_id: Id) -> TuningOverview:
    """Return what a person chose for the tuning jobs of a model line, and the jobs of scripts."""
    settings = settings_of(line_id)
    found, _ = jobs.listed(line_id, after=None, limit=wire.MOST_ON_A_PAGE)
    address, is_on = None, True
    if not host.current().is_server:
        access = registry.get(Api).access()
        address = f"{access.address}{API_PREFIX}{settings.path}"
        is_on = access.state is AccessState.RUNNING
    return TuningOverview(
        settings=settings, address=address, is_on=is_on, jobs=[_summary(row) for row in found]
    )


@router.put(
    "/lines/{line_id}/tuning",
    openapi_extra={"x-right": "build", "x-audit": ["api.tuning_settings_changed"]},
)
def change_tuning(line_id: Id, body: TuningChoices) -> TuningSettings:
    """Say which model stands for a name in a script, who wrote the answers, and what allows their use. It counts
    for jobs that are made after that."""
    return change(line_id, body)


@router.post(
    "/lines/{line_id}/tuning/{job_id}/go-on",
    openapi_extra={
        "x-right": "build",
        "x-audit": "Each step is noted by the part of the app that does it.",
    },
)
def go_on(line_id: Id, job_id: JobId, request: Request) -> TuningJobSummary:
    """Take a tuning job as far as it gets now, for example after somebody has approved its dataset. The desktop app
    does this by itself. On a team server a script does it each time when it asks for its job."""
    return _summary(_moved(line_id, job_id, request))


def _summary(row: TuningJobRow) -> TuningJobSummary:
    waits = row.waits or {}
    return TuningJobSummary(
        id=row.id,
        model=row.asked["model"],
        model_id=row.model_id,
        status=show.job_view(row).status,
        dataset_version_id=row.work.get("dataset_id"),
        run_id=row.work.get("run_id"),
        version_id=row.work.get("version_id"),
        waits_for=waits.get("detail"),
        next_step=waits.get("next_step"),
        place=waits.get("place"),
        problem=row.error["message"] if row.error else None,
        created_at=row.created_at,
        ended_at=row.ended_at,
    )


def _moved(line_id: str, job_id: str, request: Request) -> TuningJobRow:
    from .service import inside

    row = jobs.find(line_id, job_id)
    if row.ended_at is None:
        jobs.advance(job_id, inside(request))
        row = jobs.find(line_id, job_id)
    return row


# --- files, as a script sends and reads them ---

_FORM = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["purpose", "file"],
                    "properties": {
                        "purpose": {"type": "string", "enum": ["fine-tune"]},
                        "file": {"type": "string", "format": "binary"},
                        "expires_after[anchor]": {"type": "string", "enum": ["created_at"]},
                        "expires_after[seconds]": {"type": "integer"},
                    },
                }
            }
        },
    }
}


@scripts.post(
    "/files", openapi_extra={"x-right": "build", "x-audit": ["api.tuning_file_added"], **_FORM}
)
async def send_tuning_file(line_id: Id, request: Request) -> wire.TuningFile:
    """Keep a file with examples, one JSON object in each line. A file with a line that no tuning job can use is
    refused, with the number of the line."""
    blocks = request.stream()

    async def following() -> bytes | None:
        return await anext(blocks, None)

    def store() -> TuningFileRow:
        content_type = request.headers.get("content-type", "")
        return _store(line_id, content_type, lambda: from_thread.run(following))

    return show.file_view(await to_thread.run_sync(store))


def _store(line_id: str, content_type: str, block: Any) -> TuningFileRow:
    purpose = row = None
    keep = files.KEPT
    for part in parts(content_type, block):
        if part.name == "file" and row is None:
            # The official client sends the other fields first.
            row = files.add(line_id, part.file_name or "file.jsonl", part.content, keep)
            continue
        value = part.content.read(1000).decode("utf-8", "replace")
        if part.name == "purpose":
            purpose = value
            if value != "fine-tune":
                raise wire.RefusedOrderError(
                    "purpose",
                    f"The app takes files for the purpose `fine-tune` only, and not for `{value[:40]}`.",
                    'Send the file with `purpose="fine-tune"`.',
                    "purpose_not_supported",
                )
        elif part.name == "expires_after[seconds]" and row is None:
            keep = _time(value)
        elif part.name != "expires_after[anchor]" or value != "created_at":
            name = part.name.partition("[")[0][:60]
            raise wire.RefusedOrderError(
                name,
                f"The app does not know the setting `{name}` for a file.",
                "Take it out. The guide “Tuning jobs of OpenAI” lists every setting that the app follows.",
                "setting_not_supported",
            )
    for name, found in (("purpose", purpose), ("file", row)):
        if found is None:
            raise wire.RefusedOrderError(
                name, f"`{name}` is missing.", "Send it too.", "setting_missing"
            )
    assert row is not None
    return row


def _time(value: str) -> timedelta:
    keep = timedelta(seconds=int(value[:9])) if value.isdecimal() else timedelta()
    if not files.SHORTEST <= keep <= files.LONGEST:
        raise wire.RefusedOrderError(
            "expires_after",
            "A file can stay from 1 hour to 30 days.",
            "Send 3600 to 2592000 seconds.",
            "setting_not_valid",
        )
    return keep


@scripts.get("/files", openapi_extra={"x-right": "look"})
def list_tuning_files(
    line_id: Id,
    purpose: Annotated[str | None, Query(max_length=40)] = None,
    after: After = None,
    limit: Annotated[int, Query(ge=1, le=10_000)] = wire.MOST_ON_A_PAGE,
    order: Literal["asc", "desc"] = "desc",
) -> wire.TuningFilePage:
    """List the files of a model line, 100 at most at a time."""
    rows, more = (
        ([], False)
        if purpose not in (None, "fine-tune")
        else files.listed(
            line_id,
            after=after,
            limit=min(limit, wire.MOST_ON_A_PAGE),
            newest_first=order == "desc",
        )
    )
    return wire.TuningFilePage(
        data=[show.file_view(row) for row in rows],
        first_id=rows[0].id if rows else None,
        last_id=rows[-1].id if rows else None,
        has_more=more,
    )


@scripts.get("/files/{file_id}", openapi_extra={"x-right": "look"})
def get_tuning_file(line_id: Id, file_id: FileId) -> wire.TuningFile:
    """Return the name and the size of a file."""
    return show.file_view(files.find(line_id, file_id))


@scripts.get(
    "/files/{file_id}/content",
    response_class=StreamingResponse,
    openapi_extra={"x-right": "read_content"},
)
def read_tuning_file(line_id: Id, file_id: FileId) -> StreamingResponse:
    """Return a file as it was sent."""
    content = files.content_of(files.find(line_id, file_id))

    def blocks() -> Any:
        with content:
            while block := content.read(BLOCK):
                yield block

    return StreamingResponse(blocks(), media_type="application/jsonl")


@scripts.delete(
    "/files/{file_id}",
    openapi_extra={"x-right": "build", "x-audit": ["api.tuning_file_deleted"]},
)
def delete_tuning_file(line_id: Id, file_id: FileId) -> wire.TuningFileDeleted:
    """Delete a file. A dataset that was made from it stays."""
    files.remove(line_id, file_id)
    return wire.TuningFileDeleted(id=file_id)


# --- jobs, as a script makes and reads them ---


@scripts.post(
    "/fine_tuning/jobs",
    openapi_extra={"x-right": "build", "x-audit": ["api.tuning_job_made"]},
)
def create_tuning_job(line_id: Id, body: wire.NewTuningJob, request: Request) -> wire.TuningJob:
    """Make a dataset of the files and train the model that stands for the name. A setting that the app cannot follow
    is refused, and nothing starts."""
    row = jobs.create(line_id, body)
    return show.job_view(_moved(line_id, row.id, request))


@scripts.get("/fine_tuning/jobs", openapi_extra={"x-right": "look"})
def list_tuning_jobs(
    line_id: Id, request: Request, after: After = None, limit: Limit = 20
) -> wire.TuningJobPage:
    """List the tuning jobs of a model line, the newest first."""
    wanted = {
        key[len("metadata[") : -1]: value
        for key, value in request.query_params.items()
        if key.startswith("metadata[") and key.endswith("]")
    }
    rows, more = jobs.listed(line_id, after=after, limit=limit, metadata=wanted)
    return wire.TuningJobPage(data=[show.job_view(row) for row in rows], has_more=more)


@scripts.get("/fine_tuning/jobs/{job_id}", openapi_extra={"x-right": "look"})
def get_tuning_job(line_id: Id, job_id: JobId, request: Request) -> wire.TuningJob:
    """Return a tuning job. When something can be done for it now, that is done first."""
    return show.job_view(_moved(line_id, job_id, request))


@scripts.post(
    "/fine_tuning/jobs/{job_id}/cancel",
    openapi_extra={"x-right": "build", "x-audit": ["api.tuning_job_ended"]},
)
def cancel_tuning_job(line_id: Id, job_id: JobId, request: Request) -> wire.TuningJob:
    """Stop a tuning job for good. Its dataset and the best checkpoint so far stay in the app."""
    from .service import inside

    jobs.cancel(line_id, job_id, inside(request))
    return show.job_view(jobs.find(line_id, job_id))


@scripts.post(
    "/fine_tuning/jobs/{job_id}/pause",
    openapi_extra={"x-right": "build", "x-audit": "Noted by the training."},
)
def pause_tuning_job(line_id: Id, job_id: JobId, request: Request) -> wire.TuningJob:
    """Save a checkpoint and stop until the job is resumed. The graphics card is free after that."""
    return _paused(line_id, job_id, request, on=True)


@scripts.post(
    "/fine_tuning/jobs/{job_id}/resume",
    openapi_extra={"x-right": "build", "x-audit": "Noted by the training."},
)
def resume_tuning_job(line_id: Id, job_id: JobId, request: Request) -> wire.TuningJob:
    """Go on from the last checkpoint."""
    return _paused(line_id, job_id, request, on=False)


def _paused(line_id: str, job_id: str, request: Request, *, on: bool) -> wire.TuningJob:
    from .service import inside

    jobs.pause(line_id, job_id, inside(request), on=on)
    return show.job_view(jobs.find(line_id, job_id))


@scripts.get("/fine_tuning/jobs/{job_id}/events", openapi_extra={"x-right": "look"})
def list_tuning_events(
    line_id: Id, job_id: JobId, request: Request, after: After = None, limit: Limit = 20
) -> wire.TuningEventPage:
    """List what happened to a job, the newest first, with the loss of each step."""
    found = show.events_of(_moved(line_id, job_id, request))
    shown, more = _page(found, after, limit)
    return wire.TuningEventPage(data=shown, has_more=more)


@scripts.get("/fine_tuning/jobs/{job_id}/checkpoints", openapi_extra={"x-right": "look"})
def list_tuning_checkpoints(
    line_id: Id, job_id: JobId, after: After = None, limit: Limit = 10
) -> wire.TuningCheckpointPage:
    """List the checkpoints that the training saved, with the loss at each one."""
    found = show.checkpoints_of(jobs.find(line_id, job_id))
    shown, more = _page(found, after, limit)
    return wire.TuningCheckpointPage(
        data=shown,
        first_id=shown[0].id if shown else None,
        last_id=shown[-1].id if shown else None,
        has_more=more,
    )


def _page[T: wire.TuningEvent | wire.TuningCheckpoint](
    found: Sequence[T], after: str | None, limit: int
) -> tuple[Sequence[T], bool]:
    start = next((n for n, it in enumerate(found, 1) if it.id == after), len(found)) if after else 0
    return found[start : start + limit], len(found) > start + limit


# --- everything else ---


def _no_such_call(call: str) -> wire.RefusedOrderError:
    return wire.RefusedOrderError(
        None,
        f"The address for tuning jobs has no call `{call}`. It knows files and `fine_tuning.jobs`.",
        "For answers of a model use the address of the router. The guide “Tuning jobs of OpenAI” says what is "
        "supported.",
        "call_not_supported",
    )


@scripts.post("/chat/{call}", openapi_extra={"x-right": "look", "x-audit": "Does nothing."})
def refuse_chat(line_id: Id, call: Annotated[str, Path(max_length=100)]) -> None:
    """Say that no model answers here, and where it does."""
    raise _no_such_call(f"/chat/{call}")


def _refusing(call: str) -> Callable[[], None]:
    def refuse() -> None:
        raise _no_such_call(call)

    return refuse


# What a script for OpenAI often does next. It gets a sentence, and not only "not found".
for method, call in (
    ("GET", "/models"),
    ("GET", "/batches"),
    ("POST", "/batches"),
    ("POST", "/completions"),
    ("POST", "/embeddings"),
    ("POST", "/responses"),
    ("POST", "/uploads"),
):
    scripts.add_api_route(
        call,
        _refusing(call),
        methods=[method],
        name=f"refuse_{method}{call}".lower().replace("/", "_"),
        description="Say that there is no such call here, and which ones there are.",
        openapi_extra={"x-right": "look"}
        | ({"x-audit": "Does nothing."} if method == "POST" else {}),
    )

router.include_router(scripts)
