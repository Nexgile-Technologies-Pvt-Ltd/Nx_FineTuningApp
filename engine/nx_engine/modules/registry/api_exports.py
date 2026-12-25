"""Routes to take a version out of the app, and to bring one in (REG-9)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, BinaryIO
from urllib.parse import quote

import anyio.to_thread
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import Field
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header

from nx_engine.contracts.evaluation import BlindState, TestSet
from nx_engine.core.types import ContractModel, Id, UtcDatetime
from nx_engine.modules.registry import views
from nx_engine.modules.registry.api_gates import Reason, real_registry
from nx_engine.modules.registry.archive import NotAnExportError
from nx_engine.modules.registry.export_list import (
    ListedDataset,
    ListedFile,
    ListedLicence,
    ListedTests,
    NotInExport,
)
from nx_engine.modules.registry.exports import Export, Part, Wanted, exporter
from nx_engine.modules.registry.receive import Received, receiver
from nx_engine.modules.registry.signing import KeyState

if TYPE_CHECKING:
    from python_multipart.multipart import MultipartCallbacks

router = APIRouter()


class PartView(ContractModel):
    name: str
    size_bytes: int | None
    reason: str | None
    """Why it cannot be in the export. ``null`` when it can."""


class TestSetChoice(ContractModel):
    name: str
    version: int
    open_cases: int
    blind_cases: int
    can_open_blind: bool
    """Its blind cases were never seen, and an export with them uses them up."""


class ExportChoice(ContractModel):
    version_name: str
    line_name: str
    model: list[PartView]
    base: PartView
    datasets: list[PartView]
    tests: list[TestSetChoice]
    licences: list[ListedLicence]


class ExportRequest(ContractModel):
    base: bool = False
    datasets: bool = True
    tests: bool = True
    blind_reason: Annotated[str, Field(max_length=2000)] | None = None
    """Only after a warning: the blind cases do not count as blind any more, for good."""


class ExportView(ContractModel):
    id: str
    file_name: str
    size_bytes: int
    made_at: UtcDatetime
    files: list[ListedFile]
    datasets: list[ListedDataset]
    tests: list[ListedTests]
    left_out: list[NotInExport]
    is_signed: bool


class ReceivedView(ContractModel):
    id: str
    size_bytes: int
    line_name: str
    number: int
    made_at: UtcDatetime
    made_with: str
    sample_data: bool
    base_name: str
    owner_name: str
    file_count: int
    datasets: list[ListedDataset]
    tests: list[ListedTests]
    licences: list[ListedLicence]
    key_fingerprint: str | None
    key_state: KeyState | None


class ImportRequestBody(ContractModel):
    line_id: Id
    note: Reason
    """Where the file came from. The page of the version shows it."""
    with_datasets: bool = True
    with_tests: bool = True


class ReceivedDatasetView(ContractModel):
    name: str
    version_id: str | None
    has_same_digest: bool
    problem: str | None


class ReceivedTestSetView(ContractModel):
    name: str
    test_set_id: str | None
    """The test set in this workspace. ``null`` when it was not made."""
    problem: str | None


class ImportedView(ContractModel):
    version_id: str
    version_name: str
    needs_decision: bool
    """It is not loaded before the user confirms its key, or accepts it."""
    datasets: list[ReceivedDatasetView]
    tests: list[ReceivedTestSetView]


# Out


@router.get("/versions/{version_id}/export")
def get_export_choice(version_id: Id) -> ExportChoice:
    """What an export of this version can hold, and why something cannot be in it."""
    choice = exporter().choice(version_id)
    version = real_registry().get(version_id)
    return ExportChoice(
        version_name=version.name,
        line_name=views.line_names()(version.line_id),
        model=[_part(part) for part in choice.model],
        base=_part(choice.base),
        datasets=[_part(part) for part in choice.datasets],
        tests=[_test_set(test_set) for test_set in choice.tests],
        licences=list(choice.licences),
    )


@router.post(
    "/versions/{version_id}/export",
    status_code=201,
    openapi_extra={"x-audit": ["registry.version_exported"]},
)
def prepare_export(version_id: Id, body: ExportRequest) -> ExportView:
    """Put an export together. The answer has its size. Then get the file."""
    wanted = Wanted(
        base=body.base, datasets=body.datasets, tests=body.tests, blind_reason=body.blind_reason
    )
    return _export(exporter().prepare(version_id, wanted))


@router.get("/exports/{export_id}")
def get_export(export_id: Id) -> ExportView:
    """How far an export is, what is in it and what is missing."""
    return _export(exporter().get(export_id))


@router.get("/exports/{export_id}/file", response_class=StreamingResponse)
def get_export_file(export_id: Id) -> StreamingResponse:
    """The ZIP file. It is not complete when the answer breaks off."""
    service = exporter()
    name = service.get(export_id).file_name
    return StreamingResponse(
        service.stream(export_id),
        media_type="application/zip",
        headers={"Content-Disposition": disposition(name)},
    )


# In


@router.post(
    "/imports",
    status_code=201,
    openapi_extra={
        "x-audit": "Changes no data: the file waits until the user has decided.",
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "properties": {"file": {"type": "string", "format": "binary"}},
                    }
                }
            },
        },
    },
)
async def receive_export(request: Request) -> ReceivedView:
    """Send an export as a form with one file. Nothing is imported yet."""
    service = receiver()
    import_id, path = await anyio.to_thread.run_sync(service.new_file)
    try:
        await _save_file(request.headers.get("content-type", ""), request.stream(), path)
        return _received(await anyio.to_thread.run_sync(service.check, import_id))
    except BaseException:
        path.unlink(missing_ok=True)
        raise


@router.get("/imports/{import_id}")
def get_import(import_id: Id) -> ReceivedView:
    """What an uploaded export holds, who signed it, and what stands against its import."""
    return _received(receiver().look(import_id))


@router.post(
    "/imports/{import_id}",
    openapi_extra={"x-audit": ["registry.version_registered"]},
)
def run_import(import_id: Id, body: ImportRequestBody) -> ImportedView:
    """Register the version as a candidate, and bring in its datasets and test sets."""
    done = receiver().run(
        import_id,
        line_id=body.line_id,
        note=body.note,
        with_datasets=body.with_datasets,
        with_tests=body.with_tests,
    )
    signature = views.detail(real_registry(), done.version.id).signature
    return ImportedView(
        version_id=done.version.id,
        version_name=done.version.name,
        needs_decision=signature.state != "signed",
        datasets=[
            ReceivedDatasetView(
                name=it.name,
                version_id=it.version_id,
                has_same_digest=it.has_same_digest,
                problem=it.problem,
            )
            for it in done.datasets
        ],
        tests=[
            ReceivedTestSetView(name=it.name, test_set_id=it.test_set_id, problem=it.problem)
            for it in done.tests
        ],
    )


@router.delete(
    "/imports/{import_id}",
    status_code=204,
    openapi_extra={"x-audit": "Changes no data: it forgets a file that was not imported."},
)
def forget_import(import_id: Id) -> None:
    """Delete an uploaded export that nobody wants to bring in."""
    receiver().forget(import_id)


async def _save_file(content_type: str, body: AsyncIterator[bytes], path: Path) -> None:
    """Writes the first file of a form to the disk while it arrives."""
    kind, options = parse_options_header(content_type)
    boundary = options.get(b"boundary")
    if kind != b"multipart/form-data" or not boundary:
        raise NotAnExportError("The upload is not in the form that the app expects.")
    with path.open("xb") as target:
        form = _FirstFile(target)
        parser = MultipartParser(boundary, form.callbacks())
        try:
            async for block in body:
                await anyio.to_thread.run_sync(parser.write, block)
        except MultipartParseError as error:
            raise NotAnExportError("The upload arrived incomplete.") from error
    if not form.is_complete:
        raise NotAnExportError("The upload arrived incomplete.")


class _FirstFile:
    def __init__(self, target: BinaryIO) -> None:
        self._target = target
        self._parts = 0
        self.is_complete = False

    def callbacks(self) -> MultipartCallbacks:
        return {
            "on_part_begin": self._begin,
            "on_part_data": self._data,
            "on_end": self._end,
        }

    def _begin(self) -> None:
        self._parts += 1

    def _data(self, data: bytes, start: int, end: int) -> None:
        if self._parts == 1:
            self._target.write(data[start:end])

    def _end(self) -> None:
        self.is_complete = self._parts > 0


# Views


def _part(part: Part) -> PartView:
    return PartView(name=part.name, size_bytes=part.size_bytes, reason=part.reason)


def _test_set(test_set: TestSet) -> TestSetChoice:
    return TestSetChoice(
        name=test_set.name,
        version=test_set.version,
        open_cases=test_set.open_cases,
        blind_cases=test_set.blind_cases,
        can_open_blind=test_set.blind_state is BlindState.BLIND and test_set.blind_cases > 0,
    )


def _export(export: Export) -> ExportView:
    content = export.content
    return ExportView(
        id=export.id,
        file_name=export.file_name,
        size_bytes=export.size_bytes,
        made_at=export.made_at,
        files=content.files,
        datasets=content.datasets,
        tests=content.tests,
        left_out=content.left_out,
        is_signed=content.signature is not None,
    )


def _received(received: Received) -> ReceivedView:
    content = received.content
    version = content.version
    return ReceivedView(
        id=received.id,
        size_bytes=received.size_bytes,
        line_name=version.line_name,
        number=version.number,
        made_at=content.made_at,
        made_with=content.made_with,
        sample_data=content.sample_data,
        base_name=version.base.name,
        owner_name=version.owner_name,
        file_count=len(content.files),
        datasets=content.datasets,
        tests=content.tests,
        licences=content.licences,
        key_fingerprint=received.key_fingerprint,
        key_state=received.key_state,
    )


def disposition(name: str) -> str:
    """The name for old programs in ASCII, and the real one as RFC 6266 wants it."""
    plain = name.encode("ascii", "replace").decode().replace("?", "_")
    return f"attachment; filename=\"{plain}\"; filename*=UTF-8''{quote(name)}"
