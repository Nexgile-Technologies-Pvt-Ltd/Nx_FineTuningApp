"""Routes of `datasets`. The app adds `/api/v1/datasets` in front of each path."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import asdict
from typing import Annotated, Any, BinaryIO

from anyio import from_thread, to_thread
from fastapi import APIRouter, Path, Query, Request
from fastapi.responses import StreamingResponse

from nx_engine.contracts.datasets import CheckResult, Datasets, ReviewState, RowPurpose, Split
from nx_engine.core import registry
from nx_engine.core.errors import InvalidError
from nx_engine.core.types import Id, Page
from nx_engine.core.web import PageQuery
from nx_engine.modules.datasets import views as v
from nx_engine.modules.datasets.compare import Change
from nx_engine.modules.datasets.comparing import CompareSettings
from nx_engine.modules.datasets.copies import Choice, GroupKind
from nx_engine.modules.datasets.fill import MadeUpSettings, UnansweredSettings
from nx_engine.modules.datasets.imports import StoredFile, file_in_form, whole_body
from nx_engine.modules.datasets.mix import MixSettings
from nx_engine.modules.datasets.pairs import PairSettings
from nx_engine.modules.datasets.refusals import RefusalSettings
from nx_engine.modules.datasets.review import SampleSettings
from nx_engine.modules.datasets.service import DatasetsService, LeftOutReason, RowFilter
from nx_engine.modules.datasets.shared_plan import NewSharedAnswer
from nx_engine.modules.datasets.support import SupportSettings
from nx_engine.modules.datasets.token_service import DEFAULT_LIMIT
from nx_engine.modules.datasets.worse import WorseSettings

router = APIRouter()


def _service() -> DatasetsService:
    found = registry.get(Datasets)
    if not isinstance(found, DatasetsService):
        raise TypeError("The routes of datasets need the real module.")
    return found


def _logs(*entries: str, right: str | None = None) -> dict[str, list[str] | str]:
    """Names the entries of the activity log that a route makes (ADM-4), and who may call it.

    The rights of the older routes are in `rights.toml` of the module `security`.
    """
    return {"x-audit": list(entries)} | ({} if right is None else {"x-right": right})


def _after(cursor: str | None) -> int | None:
    """A cursor is the position of the last item on the page before."""
    if cursor is None:
        return None
    if not cursor.isascii() or not cursor.isdigit() or len(cursor) > 15:
        raise InvalidError(
            "The position in this list is not valid.",
            next_step="Load the list again from the start, without a cursor.",
            code="core.bad_cursor",
        )
    return int(cursor)


@router.get("/model-place", openapi_extra={"x-right": "look"})
def get_model_place(
    model_id: Annotated[str, Query(min_length=1, max_length=300)],
) -> v.DatasetModelPlace:
    """Say where a teacher or a judge would run, and whether that needs a connection."""
    return v.DatasetModelPlace(**asdict(_service().model_place(model_id)))


# Versions


@router.get("/versions")
def list_dataset_versions(
    page: PageQuery, project_id: Id | None = None, line_id: Id | None = None
) -> Page[v.DatasetVersionView]:
    """List the versions of a project or of a model line, newest first."""
    start = _after(page.cursor) or 0
    found = _service().list_versions(project_id=project_id, line_id=line_id)
    end = start + page.limit
    return Page[v.DatasetVersionView](
        items=[v.version_view(version) for version in found[start:end]],
        next_cursor=str(end) if end < len(found) else None,
    )


@router.post("/versions", status_code=201)
def create_dataset_version(body: v.NewDatasetVersion) -> v.DatasetVersionView:
    """Start a new dataset, or a draft of its next version."""
    return v.version_view(
        _service().create_draft(
            project_id=body.project_id,
            name=body.name,
            line_id=body.line_id,
            parent_version_id=body.parent_version_id,
        )
    )


@router.get("/versions/{version_id}")
def get_dataset_version(version_id: Id) -> v.DatasetVersionDetails:
    """Return a version with everything its screen shows above the rows."""
    service = _service()
    version = service.get_version(version_id)
    settings = service.splits.settings(version_id)
    return v.DatasetVersionDetails(
        version=v.version_view(version),
        blockers=[v.DatasetBlocker(**asdict(b)) for b in service.blockers_of(version_id)],
        uses=[v.DatasetUseView(**asdict(u)) for u in service.uses(version_id)],
        overlap=v.overlap_status_view(service.overlaps.status(version_id)),
        kept_overlap_reasons=list(version.accepted_overlaps),
        split=None
        if settings is None
        else v.DatasetSplitSettings(seed=settings[0], shares=v.shares_view(settings[1])),
    )


@router.delete("/versions/{version_id}", status_code=204)
def delete_dataset_version(version_id: Id) -> None:
    """Delete a version that nothing was built on."""
    _service().delete_version(version_id)


@router.post("/versions/{version_id}/freeze")
def freeze_dataset_version(version_id: Id) -> v.DatasetFreezeResult:
    """Freeze a draft for good, or point to an earlier version with the same content."""
    result = _service().freeze_or_find(version_id)
    return v.DatasetFreezeResult(
        version=v.version_view(result.version),
        already_there=result.already_there,
        left_out_for_testing=result.for_testing,
    )


# Rows


@router.get("/versions/{version_id}/rows")
def list_dataset_rows(
    version_id: Id,
    page: PageQuery,
    split: Split | None = None,
    category: str | None = None,
    check: CheckResult | None = None,
    review: ReviewState | None = None,
    synthetic: bool | None = None,
    purpose: RowPurpose | None = None,
    left_out: bool | None = None,
    flagged: bool = False,
    text: Annotated[str | None, Query(max_length=500)] = None,
) -> Page[v.DatasetRowView]:
    """List the rows of a version in their fixed order.

    In a very large version, a page can have fewer rows than asked for, or none, and still a
    cursor: the search looked at a part of the version, and goes on from there.
    """
    service = _service()
    found = service.find_rows(
        version_id,
        RowFilter(
            split=split,
            category=category,
            check=check,
            review=review,
            synthetic=synthetic,
            purpose=purpose,
            left_out=left_out,
            flagged=flagged,
            text=text,
        ),
        after=_after(page.cursor),
        limit=page.limit,
    )
    hidden = service.hidden_rows()
    flags = service.documents.flags(e.row for e in found.entries)
    return Page[v.DatasetRowView](
        items=[
            v.row_view(e.row, hidden, e.left_out, flags.get(e.row.row_id)) for e in found.entries
        ],
        next_cursor=None if found.looked_until is None else str(found.looked_until),
    )


@router.get("/versions/{version_id}/documents/changed")
def list_changed_documents_of_dataset(version_id: Id) -> v.DatasetFlaggedDocuments:
    """Documents that were deleted, excluded or changed since the rows were made from them."""
    return v.flagged_view(_service().documents.of_version(version_id))


@router.post("/versions/{version_id}/rows", status_code=201)
def write_dataset_row(version_id: Id, body: v.NewDatasetRow) -> v.DatasetCount:
    """Add a row that a person typed to a draft."""
    _service().write_row(
        version_id,
        messages=v.from_messages(body.messages),
        chosen=v.from_messages(body.chosen),
        rejected=v.from_messages(body.rejected),
        category=body.category,
        split=body.split,
        preference=body.to_preference(),
    )
    return v.DatasetCount(count=1)


@router.get("/versions/{version_id}/rows/{row_id}")
def get_dataset_row(version_id: Id, row_id: Id) -> v.DatasetRowDetails:
    """Return a row with its trail: chunk, document and folder."""
    service = _service()
    return v.details_view(service.trails.details(version_id, row_id), service.hidden_rows())


@router.patch("/versions/{version_id}/rows/{row_id}")
def edit_dataset_row(version_id: Id, row_id: Id, body: v.DatasetRowEdit) -> v.DatasetRowDetails:
    """Change a row of a draft. The original is kept, and the row is checked again."""
    service = _service()
    service.edit_row(
        version_id,
        row_id,
        messages=None if body.messages is None else v.from_messages(body.messages),
        chosen=None if body.chosen is None else v.from_messages(body.chosen),
        rejected=None if body.rejected is None else v.from_messages(body.rejected),
        category=body.category,
        reason=body.reason,
        harmful=body.harmful,
    )
    return get_dataset_row(version_id, row_id)


@router.post("/versions/{version_id}/rows/leave-out")
def leave_out_dataset_rows(version_id: Id, body: v.DatasetRowChoice) -> v.DatasetCount:
    """Keep rows of a draft out of the version. They can be put back."""
    return v.DatasetCount(
        count=_service().leave_out(version_id, body.row_ids, LeftOutReason.BY_USER)
    )


@router.post("/versions/{version_id}/rows/put-back")
def put_back_dataset_rows(version_id: Id, body: v.DatasetRowChoice) -> v.DatasetCount:
    """Take rows into the version again."""
    return v.DatasetCount(count=_service().put_back(version_id, body.row_ids))


# Split and overlap


@router.post("/versions/{version_id}/split")
def split_dataset_version(version_id: Id, body: v.DatasetSplitRequest) -> v.DatasetSplitResult:
    """Divide the rows of a draft by document, never by single row."""
    return v.split_view(
        _service().splits.split(
            version_id,
            body.to_shares(),
            seed=body.seed,
            start_over=body.start_over,
            preview=body.preview,
        )
    )


@router.post("/versions/{version_id}/overlaps/check")
def check_dataset_overlaps(version_id: Id) -> v.DatasetOverlapStatus:
    """Look for training rows that are in the test data too."""
    return v.overlap_status_view(_service().overlaps.check(version_id))


@router.get("/versions/{version_id}/overlaps")
def list_dataset_overlaps(
    version_id: Id, page: PageQuery, only_open: bool = False
) -> Page[v.DatasetOverlap]:
    """List each overlap with its cause."""
    service = _service()
    found = service.overlaps.list(
        version_id, only_open=only_open, after=_after(page.cursor) or 0, limit=page.limit + 1
    )
    hidden = service.hidden_rows()
    shown = found[: page.limit]
    return Page[v.DatasetOverlap](
        items=[v.overlap_view(entry, hidden) for entry in shown],
        next_cursor=str(shown[-1].number) if len(found) > page.limit else None,
    )


@router.post("/versions/{version_id}/overlaps/keep")
def keep_dataset_overlaps(version_id: Id, body: v.KeepDatasetOverlaps) -> v.DatasetCount:
    """Keep overlaps on purpose. The evidence pack shows the reason."""
    return v.DatasetCount(count=_service().overlaps.keep(version_id, body.reason, body.numbers))


@router.post("/versions/{version_id}/overlaps/reopen")
def reopen_dataset_overlaps(version_id: Id, body: v.ReopenDatasetOverlaps) -> v.DatasetCount:
    """Take back the decision to keep overlaps."""
    return v.DatasetCount(count=_service().overlaps.take_back(version_id, body.numbers))


# Copies and contradictions


@router.get("/versions/{version_id}/copies", openapi_extra={"x-right": "look"})
def get_dataset_copies(version_id: Id) -> v.DatasetCopies:
    """Return what the last look for copies and contradictions found."""
    copies = _service().copies
    return v.copies_view(copies.status(version_id))


@router.post(
    "/versions/{version_id}/copies/check",
    openapi_extra={
        "x-audit": "Changes nothing. It groups the rows, and applies decisions that are there "
        "already.",
        "x-right": "build",
    },
)
def find_dataset_copies(version_id: Id) -> v.DatasetCopies:
    """Look for copies and contradictions again, when something changed."""
    copies = _service().copies
    return v.copies_view(copies.check(version_id))


@router.get("/versions/{version_id}/copies/groups", openapi_extra={"x-right": "read_content"})
def list_dataset_row_groups(
    version_id: Id,
    page: PageQuery,
    kind: Annotated[list[GroupKind], Query(min_length=1)],
    merged: bool | None = None,
) -> Page[v.DatasetRowGroup]:
    """List rows that ask the same: copies, contradictions, or answers nobody has compared."""
    service = _service()
    found = service.copies.groups(
        version_id, kind, merged=merged, after=_after(page.cursor) or 0, limit=page.limit + 1
    )
    hidden = service.hidden_rows()
    shown = found[: page.limit]
    return Page[v.DatasetRowGroup](
        items=[v.row_group_view(group, hidden) for group in shown],
        next_cursor=str(shown[-1].number) if len(found) > page.limit else None,
    )


@router.post(
    "/versions/{version_id}/copies/merge",
    openapi_extra=_logs("datasets.rows_left_out", "datasets.rows_put_back", right="build"),
)
def merge_dataset_copies(version_id: Id, body: v.MergeDatasetCopies) -> v.DatasetCount:
    """Keep one row of each group, and leave its copies out."""
    return v.DatasetCount(count=_service().copies.merge(version_id, body.groups))


@router.post(
    "/versions/{version_id}/copies/unmerge",
    openapi_extra=_logs("datasets.rows_put_back", right="build"),
)
def unmerge_dataset_copies(version_id: Id, body: v.DatasetGroupNames) -> v.DatasetCount:
    """Put copies back that a merge left out."""
    return v.DatasetCount(count=_service().copies.unmerge(version_id, body.names))


@router.post(
    "/versions/{version_id}/copies/groups/{name}/decide",
    openapi_extra=_logs("datasets.contradiction_decided", right="build"),
)
def decide_dataset_contradiction(
    version_id: Id, name: Annotated[str, Path(max_length=64)], body: Choice
) -> v.DatasetRuling:
    """Say which answers stay. It also holds for rows that come later."""
    service = _service()
    return v.ruling_view(service.copies.decide(version_id, name, body), service.hidden_rows())


@router.post(
    "/versions/{version_id}/copies/dismiss",
    openapi_extra=_logs("datasets.contradiction_decided", right="build"),
)
def dismiss_dataset_contradictions(version_id: Id, body: v.DismissDatasetGroups) -> v.DatasetCount:
    """Say that these answers do not contradict each other. They do not come back."""
    return v.DatasetCount(count=_service().copies.dismiss(version_id, body.names, body.comment))


@router.post(
    "/versions/{version_id}/copies/note",
    openapi_extra={"x-audit": "Changes nothing. It only writes a text.", "x-right": "read_content"},
)
def write_dataset_note(version_id: Id, body: v.NewDatasetNote) -> v.DatasetNote:
    """Write a text for the owners of the documents: what disagrees, and what was decided."""
    return v.DatasetNote(text=_service().copies.note(version_id, body.names, body.decisions))


@router.get("/versions/{version_id}/copies/decisions", openapi_extra={"x-right": "read_content"})
def list_dataset_rulings(version_id: Id) -> list[v.DatasetRuling]:
    """List the decisions that hold for rows of this version, the newest first. At most 200."""
    service = _service()
    hidden = service.hidden_rows()
    return [v.ruling_view(it, hidden) for it in service.copies.rulings(version_id)]


@router.post(
    "/versions/{version_id}/copies/decisions/{ruling_id}/undo",
    status_code=204,
    openapi_extra=_logs("datasets.contradiction_reopened", right="build"),
)
def undo_dataset_ruling(version_id: Id, ruling_id: Id) -> None:
    """Take a decision back. The contradiction then opens again."""
    _service().copies.undo(version_id, ruling_id)


@router.get("/versions/{version_id}/copies/to-compare", openapi_extra={"x-right": "look"})
def count_dataset_answers_to_compare(version_id: Id) -> v.DatasetToCompare:
    """Count the pairs of rows that a judge could compare now."""
    return v.DatasetToCompare(**asdict(_service().comparing.to_compare(version_id)))


@router.post(
    "/versions/{version_id}/copies/compare",
    status_code=201,
    openapi_extra=_logs("datasets.run_started", right="build"),
)
def compare_dataset_answers(version_id: Id, body: CompareSettings) -> v.DatasetRun:
    """Let a judge say whether answers contradict each other."""
    return v.run_view(_service().comparing.start(version_id, body))


# Comparison


@router.post("/comparisons", status_code=201)
def compare_dataset_versions(body: v.NewDatasetComparison) -> v.DatasetComparison:
    """Compare two versions: added, removed and changed rows."""
    return v.comparison_view(
        _service().comparisons.compare(body.old_version_id, body.new_version_id)
    )


@router.get("/comparisons/{comparison_id}")
def get_dataset_comparison(comparison_id: Id) -> v.DatasetComparison:
    """Return the counts of a comparison."""
    return v.comparison_view(_service().comparisons.get(comparison_id))


@router.get("/comparisons/{comparison_id}/rows")
def list_dataset_row_changes(
    comparison_id: Id, change: Change, page: PageQuery
) -> Page[v.DatasetRowChange]:
    """List the rows that were added, removed or changed."""
    service = _service()
    after = _after(page.cursor) or 0
    found = service.comparisons.rows(comparison_id, change, after=after, limit=page.limit + 1)
    hidden = service.hidden_rows()
    return Page[v.DatasetRowChange](
        items=[v.change_view(c, hidden) for c in found[: page.limit]],
        next_cursor=str(after + page.limit) if len(found) > page.limit else None,
    )


# Export


@router.post("/versions/{version_id}/exports", status_code=201)
def export_dataset_version(version_id: Id, body: v.NewDatasetExport) -> v.DatasetExportView:
    """Write one file for each part of the split."""
    export = _service().export(version_id, body.format, splits=body.splits)
    return v.DatasetExportView(
        version_id=export.version_id,
        format=export.format,
        files=[v.DatasetExportFile(**asdict(f)) for f in export.files],
        blind_rows_left_out=int(str(export.description["blind_rows_left_out"])),
    )


@router.post(
    "/versions/{version_id}/package",
    status_code=201,
    openapi_extra=_logs("datasets.version_exported"),
)
def package_dataset_version(version_id: Id, body: v.NewDatasetPackage) -> v.DatasetFile:
    """Write one ZIP file with all parts of the split and a description of the dataset."""
    return v.file_view(_service().package(version_id, body.format))


def _blocks(file: BinaryIO) -> Iterator[bytes]:
    with file:
        while block := file.read(1024 * 1024):
            yield block


@router.get("/exports/{digest}", response_class=StreamingResponse)
def download_dataset_export(
    digest: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$")], project_id: Id | None = None
) -> StreamingResponse:
    """Return an exported file. On a team server each project has its own copy."""
    file = _service().open_export(digest, project_id=project_id)
    return StreamingResponse(_blocks(file), media_type="application/octet-stream")


# Import


_A_FILE: dict[str, Any] = {
    "x-audit": "Changes no dataset. The import of the file is noted.",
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
}
FileName = Annotated[str | None, Query(max_length=400)]


@router.post(
    "/versions/{version_id}/files",
    status_code=201,
    openapi_extra=_A_FILE | {"x-right": "build"},
)
async def store_dataset_version_file(
    version_id: Id, request: Request, name: FileName = None
) -> v.DatasetFile:
    """Keep a file for a preview and an import into this draft.

    A browser sends the file as the body, with its `name`. The desktop app sends a form.
    """
    return await _store(request, name, version_id)


@router.post("/files", status_code=201, openapi_extra=_A_FILE)
async def store_dataset_file(request: Request, name: FileName = None) -> v.DatasetFile:
    """Keep a file before there is a draft for it.

    On a team server it then belongs to no project. So use the route of the draft when there is one.
    """
    return await _store(request, name, None)


async def _store(request: Request, name: str | None, version_id: str | None) -> v.DatasetFile:
    blocks = request.stream()
    content_type = request.headers.get("content-type", "")

    async def following() -> bytes | None:
        return await anext(blocks, None)

    def block() -> bytes | None:
        """The next part of the body, or None at its end."""
        return from_thread.run(following)

    def store() -> StoredFile:
        imports = _service().imports
        if content_type.lower().startswith("multipart/form-data"):
            found, stream = file_in_form(content_type, block)
            return imports.store(name or found, stream, version_id=version_id)
        return imports.store(name or "file", whole_body(block), version_id=version_id)

    return v.file_view(await to_thread.run_sync(store))


@router.post(
    "/files/{digest}/preview",
    openapi_extra={"x-audit": "Changes nothing: it reads the first records."},
)
def preview_dataset_file(digest: v.Digest, body: v.DatasetFileQuestion) -> v.DatasetFilePreview:
    """Read the first 1,000 records, and show 20 of them as the import would read them."""
    return v.look_view(
        _service().imports.look(digest, body.settings, body.project_id, body.line_id)
    )


@router.get("/versions/{version_id}/imports")
def list_dataset_imports(version_id: Id) -> list[v.DatasetImport]:
    """List the files that were read into a version, newest first. There are only a few."""
    return [v.import_view(item) for item in _service().imports.of_version(version_id)]


@router.post(
    "/versions/{version_id}/imports",
    status_code=201,
    openapi_extra=_logs("datasets.import_started", "datasets.import_ended"),
)
def import_dataset_file(version_id: Id, body: v.NewDatasetImport) -> v.DatasetImport:
    """Start to read a stored file into a draft."""
    return v.import_view(
        _service().imports.start(version_id, body.digest, body.name, body.settings)
    )


@router.get("/imports/{import_id}/notes")
def list_dataset_import_notes(import_id: Id, page: PageQuery) -> Page[v.DatasetImportNote]:
    """List the records that were left out or that lost something, in the order of the file."""
    notes = _service().imports.notes(import_id, after=_after(page.cursor), limit=page.limit)
    return Page(
        items=[v.DatasetImportNote(**asdict(note)) for note in notes],
        next_cursor=str(notes[-1].number) if len(notes) == page.limit else None,
    )


# Work with a model


@router.get("/versions/{version_id}/passages")
def count_dataset_passages(version_id: Id) -> list[v.DatasetPassageGroup]:
    """Count the passages that rows can be made from, by category."""
    return [v.group_view(group) for group in _service().pairs.groups(version_id)]


@router.post(
    "/versions/{version_id}/pairs/preview",
    openapi_extra={"x-audit": "Changes nothing. The model client notes the calls and their cost."},
)
def preview_dataset_pairs(version_id: Id, body: PairSettings) -> v.DatasetPreview:
    """Write pairs for five passages, save none of them, and estimate the whole run."""
    return v.preview_view(_service().pairs.preview(version_id, body))


@router.post(
    "/versions/{version_id}/pairs",
    status_code=201,
    openapi_extra=_logs("datasets.run_started"),
)
def write_dataset_pairs(version_id: Id, body: PairSettings) -> v.DatasetRun:
    """Start to write pairs for every chosen passage."""
    return v.run_view(_service().pairs.start(version_id, body))


# Pairs of a better and a worse answer


@router.get("/versions/{version_id}/preferences", openapi_extra={"x-right": "look"})
def get_dataset_preference_report(version_id: Id) -> v.DatasetPreferenceReport:
    """Say what the pairs of a version can teach, and what is wrong with them."""
    return v.report_view(_service().preferences.report(version_id))


@router.post(
    "/versions/{version_id}/worse-answers/preview",
    openapi_extra={
        "x-audit": "Changes nothing. The model client notes the calls and their cost.",
        "x-right": "build",
    },
)
def preview_worse_answers(version_id: Id, body: WorseSettings) -> v.DatasetWorsePreview:
    """Write worse answers for five rows, and count up what all of them cost."""
    return v.worse_view(_service().worse.preview(version_id, body))


@router.post(
    "/versions/{version_id}/worse-answers",
    status_code=201,
    openapi_extra=_logs("datasets.run_started", right="build"),
)
def write_worse_answers(version_id: Id, body: WorseSettings) -> v.DatasetRun:
    """Let a teacher write a worse answer for each good one, and add both as a pair."""
    return v.run_view(_service().worse.start(version_id, body))


@router.post(
    "/versions/{version_id}/edits-as-pairs",
    openapi_extra=_logs("datasets.rows_added", right="build"),
)
def add_dataset_edits_as_pairs(version_id: Id, body: v.NewDatasetEditPairs) -> v.DatasetEditPairs:
    """Turn the answers that reviewers edited into pairs with the original answers."""
    return v.DatasetEditPairs(
        **asdict(_service().preferences.add_edits(version_id, body.source_version_id))
    )


# What a version consists of: thin categories, questions without an answer, refusals

_ASKS = {
    "x-audit": "Changes nothing. The model client notes the calls and their cost.",
    "x-right": "build",
}


@router.get("/versions/{version_id}/mix", openapi_extra={"x-right": "read_content"})
def get_dataset_mix(version_id: Id) -> v.DatasetMix:
    """Say what a version should consist of, what it has, and what is missing."""
    return v.mix_view(_service().mixes.mix(version_id))


@router.put(
    "/versions/{version_id}/mix",
    openapi_extra=_logs("datasets.mix_changed", right="build"),
)
def change_dataset_mix(version_id: Id, body: MixSettings) -> v.DatasetMixPlan:
    """Set the goals, the limits and the list of refusals, for every draft of the model line."""
    return v.plan_view(_service().mixes.set_plan(version_id, body))


@router.post(
    "/versions/{version_id}/made-up/take-out",
    openapi_extra=_logs("datasets.rows_left_out", right="build"),
)
def take_made_up_rows_out(version_id: Id, body: v.DatasetTakeOut) -> v.DatasetCount:
    """Leave made-up rows out, the least trusted ones first. They can be put back."""
    return v.DatasetCount(
        count=_service().mixes.take_out(
            version_id, category=body.category, count=body.count, only_test=body.only_test
        )
    )


@router.put(
    "/versions/{version_id}/made-up/in-test",
    status_code=204,
    openapi_extra=_logs(
        "datasets.made_up_test_rows_allowed",
        "datasets.made_up_test_rows_forbidden",
        right="build",
    ),
)
def allow_made_up_test_rows(version_id: Id, body: v.DatasetTestDecision) -> None:
    """Allow made-up rows in the test data of this version, with a reason, or forbid them."""
    _service().mixes.allow_in_test(version_id, body.reason)


@router.post("/versions/{version_id}/made-up/preview", openapi_extra=_ASKS)
def preview_made_up_rows(version_id: Id, body: MadeUpSettings) -> v.DatasetPreview:
    """Make up rows from five passages, save none of them, and estimate the whole run."""
    return v.preview_view(_service().made_up.preview(version_id, body))


@router.post(
    "/versions/{version_id}/made-up",
    status_code=201,
    openapi_extra=_logs("datasets.run_started", right="build"),
)
def write_made_up_rows(version_id: Id, body: MadeUpSettings) -> v.DatasetRun:
    """Start to make up rows for the categories that miss their goal."""
    return v.run_view(_service().made_up.start(version_id, body))


@router.post("/versions/{version_id}/unanswered/preview", openapi_extra=_ASKS)
def preview_unanswered_questions(version_id: Id, body: UnansweredSettings) -> v.DatasetPreview:
    """Write questions for five passages, save none of them, and estimate the whole run."""
    return v.preview_view(_service().unanswered.preview(version_id, body))


@router.post(
    "/versions/{version_id}/unanswered",
    status_code=201,
    openapi_extra=_logs("datasets.run_started", right="build"),
)
def write_unanswered_questions(version_id: Id, body: UnansweredSettings) -> v.DatasetRun:
    """Start to write questions whose answer is not in the documents."""
    return v.run_view(_service().unanswered.start(version_id, body))


@router.post(
    "/versions/{version_id}/unanswered/look-again",
    openapi_extra=_logs("datasets.questions_to_look_for_again", right="build"),
)
def look_again_for_answers(version_id: Id) -> v.DatasetCount:
    """Let the check look again for questions, because documents came in, changed or went away."""
    return v.DatasetCount(count=_service().lookup.forget_old(version_id))


@router.post("/versions/{version_id}/refusals/preview", openapi_extra=_ASKS)
def preview_dataset_refusals(version_id: Id, body: RefusalSettings) -> v.DatasetRefusalPreview:
    """Show what the list of refusals gives, and save nothing."""
    return v.refusal_preview_view(_service().refusals.preview(version_id, body))


@router.post(
    "/versions/{version_id}/refusals",
    status_code=201,
    openapi_extra=_logs("datasets.rows_added", "datasets.run_started", right="build"),
)
def write_dataset_refusals(version_id: Id, body: RefusalSettings) -> v.DatasetRefusalResult:
    """Add the examples of the list, and let a teacher write more messages like them."""
    return v.refusal_result_view(_service().refusals.start(version_id, body))


@router.get("/versions/{version_id}/support")
def get_dataset_support(version_id: Id) -> v.DatasetSupportStatus:
    """Return what the check of answers against their passages found, and how good it is."""
    return v.support_status_view(_service().support.status(version_id))


@router.post(
    "/versions/{version_id}/support",
    status_code=201,
    openapi_extra=_logs("datasets.run_started"),
)
def check_dataset_support(version_id: Id, body: SupportSettings) -> v.DatasetRun:
    """Start to check whether the cited passages support each answer."""
    return v.run_view(_service().support.start(version_id, body))


@router.get("/versions/{version_id}/support/sample")
def list_dataset_support_sample(version_id: Id) -> list[v.DatasetSampleRow]:
    """Return up to 30 checked rows that nobody has judged yet."""
    return [v.sample_view(row) for row in _service().support.sample(version_id)]


@router.put(
    "/versions/{version_id}/support/sample/{row_id}",
    status_code=204,
    openapi_extra=_logs("datasets.check_judged"),
)
def judge_dataset_row(version_id: Id, row_id: Id, body: v.DatasetJudgement) -> None:
    """Keep what a person says about a row, to measure the check."""
    _service().support.label(version_id, row_id, supported=body.supported)


@router.get("/versions/{version_id}/runs")
def list_dataset_runs(version_id: Id) -> list[v.DatasetRun]:
    """List the runs of a version, newest first. There are only a few."""
    return [v.run_view(run) for run in _service().runs.of_version(version_id)]


@router.get("/runs/{run_id}")
def get_dataset_run(run_id: Id) -> v.DatasetRun:
    """Return how far a run is."""
    return v.run_view(_service().runs.get(run_id))


@router.get("/runs/{run_id}/failures")
def list_dataset_run_failures(run_id: Id) -> list[v.DatasetRunFailure]:
    """List the first 100 steps that gave nothing because something went wrong."""
    return [
        v.DatasetRunFailure(target=target, reason=reason)
        for target, reason in _service().runs.failures(run_id)
    ]


@router.post("/runs/{run_id}/pause", openapi_extra=_logs("datasets.run_paused"))
def pause_dataset_run(run_id: Id) -> v.DatasetRun:
    """Stop after the calls that are under way. It can go on later."""
    return v.run_view(_service().runs.pause(run_id))


@router.post("/runs/{run_id}/resume", openapi_extra=_logs("datasets.run_resumed"))
def resume_dataset_run(run_id: Id) -> v.DatasetRun:
    """Go on where a run stopped."""
    return v.run_view(_service().runs.resume(run_id))


@router.post("/runs/{run_id}/cancel", openapi_extra=_logs("datasets.run_cancelled"))
def cancel_dataset_run(run_id: Id) -> v.DatasetRun:
    """Stop a run for good. The rows that it made stay."""
    return v.run_view(_service().runs.cancel(run_id))


# Review


@router.get("/rubric")
def get_dataset_rubric(project_id: Id, line_id: Id | None = None) -> v.DatasetRubric:
    """The rubric of a model line, or of a project for datasets without a line."""
    return v.rubric_view(_service().reviews.rubric(project_id, line_id))


@router.put("/rubric", openapi_extra=_logs("datasets.rubric_changed"))
def set_dataset_rubric(body: v.NewDatasetRubric) -> v.DatasetRubric:
    """Write a new version of the rubric. Earlier decisions keep theirs."""
    return v.rubric_view(_service().reviews.set_rubric(body.project_id, body.line_id, body.points))


@router.get("/versions/{version_id}/review")
def get_dataset_review(version_id: Id) -> v.DatasetReview:
    """How far the review is, and what it says about the rows."""
    return v.review_view(_service().reviews.status(version_id))


@router.post(
    "/versions/{version_id}/review/samples",
    status_code=201,
    openapi_extra=_logs("datasets.review_started"),
)
def start_dataset_review(version_id: Id, body: SampleSettings) -> v.DatasetReviewSample:
    """Choose rows for a review."""
    return v.review_sample_view(_service().reviews.start(version_id, body))


@router.put(
    "/versions/{version_id}/review/rows/{row_id}",
    openapi_extra=_logs("datasets.row_reviewed", "datasets.run_started"),
)
def review_dataset_row(
    version_id: Id, row_id: Id, body: v.NewDatasetDecision
) -> v.DatasetDecisionResult:
    """Accept, edit or reject a row. After an edit, the check of the row runs again."""
    hint = _service().reviews.decide(
        version_id,
        row_id,
        body,
        messages=v.messages_of(body.messages),
        chosen=v.messages_of(body.chosen),
        rejected=v.messages_of(body.rejected),
        reason=body.reason,
    )
    return v.DatasetDecisionResult(
        hint=None if hint is None else v.DatasetReviewHint(rows=hint.rows, seconds=hint.seconds)
    )


@router.put(
    "/versions/{version_id}/review/samples/{sample_id}/skipped/{row_id}",
    status_code=204,
    openapi_extra=_logs("datasets.row_skipped"),
)
def skip_dataset_row(version_id: Id, sample_id: Id, row_id: Id) -> None:
    """Leave a row of a sample for later."""
    _service().reviews.skip(version_id, sample_id, row_id)


# Several experts


@router.get("/shared-review/plan", openapi_extra={"x-right": "look"})
def get_dataset_shared_plan(project_id: Id, line_id: Id | None = None) -> v.DatasetSharedPlan:
    """Which experts judge which categories, for a model line, or for a project without lines."""
    return v.shared_plan_view(_service().shared.plan(project_id, line_id))


@router.put(
    "/shared-review/plan",
    openapi_extra=_logs("datasets.shared_plan_changed", right="set_rules"),
)
def set_dataset_shared_plan(body: v.NewDatasetSharedPlan) -> v.DatasetSharedPlan:
    """Say who judges what, and how much they must agree before a version can be frozen."""
    return v.shared_plan_view(_service().shared.set_plan(body.project_id, body.line_id, body.plan))


@router.get("/shared-review/mine", openapi_extra={"x-right": "review"})
def list_dataset_shared_work(project_id: Id) -> list[v.DatasetSharedWork]:
    """The drafts in which rows wait for the person who asks."""
    return [v.DatasetSharedWork(**asdict(it)) for it in _service().shared.my_work(project_id)]


@router.get("/versions/{version_id}/shared-review", openapi_extra={"x-right": "look"})
def get_dataset_shared_review(version_id: Id) -> v.DatasetSharedReview:
    """How far the experts are, and how much they agree. It never says what somebody answered."""
    return v.shared_review_view(_service().shared_results.status(version_id))


@router.post(
    "/versions/{version_id}/shared-review/rounds",
    status_code=201,
    openapi_extra=_logs("datasets.shared_review_started", right="build"),
)
def start_dataset_shared_round(
    version_id: Id, body: v.NewDatasetSharedRound
) -> v.DatasetSharedRound:
    """Choose rows of each category and give them to the experts."""
    return v.DatasetSharedRound(**asdict(_service().shared.start(version_id, body.categories)))


@router.post(
    "/versions/{version_id}/shared-review/permits",
    status_code=204,
    openapi_extra=_logs("datasets.shared_category_allowed", right="approve"),
)
def allow_dataset_shared_category(version_id: Id, body: v.NewDatasetSharedPermit) -> None:
    """Release a category below the minimum, where the measure misleads."""
    _service().shared_results.allow(version_id, body.category, body.reason)


@router.get("/versions/{version_id}/shared-review/tasks", openapi_extra={"x-right": "review"})
def list_dataset_shared_tasks(version_id: Id) -> v.DatasetSharedTasks:
    """The rows of this version that wait for the person who asks."""
    found = _service().shared.mine(version_id)
    return v.DatasetSharedTasks(
        tasks=[v.DatasetSharedTask(**asdict(it)) for it in found.tasks], answered=found.answered
    )


@router.get(
    "/versions/{version_id}/shared-review/rows/{row_id}", openapi_extra={"x-right": "review"}
)
def get_dataset_shared_row(version_id: Id, row_id: Id) -> v.DatasetSharedRow:
    """A row that waits for the person who asks. Whoever judges it sees no other answer."""
    service = _service()
    return v.shared_row_view(service.shared.row(version_id, row_id), service.hidden_rows())


@router.put(
    "/versions/{version_id}/shared-review/rows/{row_id}/answer",
    status_code=204,
    openapi_extra=_logs("datasets.shared_answer_sent", "datasets.row_reviewed", right="review"),
)
def answer_dataset_shared_row(version_id: Id, row_id: Id, body: NewSharedAnswer) -> None:
    """Accept or reject a row. The answer stands, and nobody sees it before all others are there."""
    _service().shared.answer(version_id, row_id, body)


@router.put(
    "/versions/{version_id}/shared-review/rows/{row_id}/decision",
    openapi_extra=_logs("datasets.row_reviewed", "datasets.run_started", right="review"),
)
def decide_dataset_shared_row(
    version_id: Id, row_id: Id, body: v.NewDatasetDecision
) -> v.DatasetDecisionResult:
    """Decide about a row on which the experts disagree."""
    hint = _service().shared.decide(
        version_id,
        row_id,
        body,
        messages=v.messages_of(body.messages),
        chosen=v.messages_of(body.chosen),
        rejected=v.messages_of(body.rejected),
        reason=body.reason,
    )
    return v.DatasetDecisionResult(
        hint=None if hint is None else v.DatasetReviewHint(rows=hint.rows, seconds=hint.seconds)
    )


# Who may see the documents, and who can call the models


@router.get("/versions/{version_id}/audience", openapi_extra={"x-right": "look"})
def get_dataset_audience(version_id: Id) -> v.DatasetAudience:
    """Who may see every document behind this version, and which documents limit it."""
    return v.audience_view(_service().audiences.report(version_id))


@router.get("/versions/{version_id}/audience/parties", openapi_extra={"x-right": "look"})
def list_dataset_parties(version_id: Id) -> list[v.DatasetParty]:
    """The groups and people behind the documents, and the groups of the login service."""
    return [v.party_view(party) for party in _service().audiences.choices(version_id)]


@router.get("/versions/{version_id}/audience/check", openapi_extra={"x-right": "look"})
def check_dataset_audience(version_id: Id, line_id: Id) -> v.DatasetAudienceCheck:
    """May the people who can call the models of this line see everything behind this version?"""
    return v.audience_check_view(_service().audiences.check(version_id, line_id))


@router.post(
    "/versions/{version_id}/audience/overrides",
    openapi_extra=_logs("datasets.audience_overridden", right="approve"),
)
def allow_dataset_audience(version_id: Id, body: v.NewDatasetOverride) -> v.DatasetAudienceCheck:
    """Allow with a reason that people call a model although they may not see all of its documents."""
    check = _service().audiences.override(version_id, body.line_id, body.reason)
    return v.audience_check_view(check)


@router.post(
    "/audience/overrides/{override_id}/end",
    openapi_extra=_logs("datasets.audience_override_ended", right="approve"),
)
def end_dataset_override(override_id: Id) -> v.DatasetOverride:
    """Take such a decision back. A live model stays on."""
    return v.override_view(_service().audiences.end_override(override_id))


@router.get("/lines/{line_id}/callers", openapi_extra={"x-right": "look"})
def get_dataset_callers(line_id: Id) -> v.DatasetCallers:
    """Who can call the models of a line, and what was allowed for them."""
    audiences = _service().audiences
    return v.callers_view(audiences.callers(line_id), audiences.overrides(line_id))


@router.put(
    "/lines/{line_id}/callers",
    openapi_extra=_logs("datasets.callers_said", "datasets.audience_overridden", right="build"),
)
def set_dataset_callers(line_id: Id, body: v.NewDatasetCallers) -> v.DatasetCallers:
    """Say who can call the models of a line. While one of them is live, a wider circle needs a reason."""
    audiences = _service().audiences
    parties = [party.to_contract() for party in body.parties]
    callers = audiences.say_who_calls(line_id, parties, reason=body.reason)
    return v.callers_view(callers, audiences.overrides(line_id))


# Tokens

ModelId = Annotated[str, Query(min_length=1, max_length=300)]
MaxLength = Annotated[int, Query(ge=8, le=1_048_576)]


@router.get(
    "/versions/{version_id}/rows/{row_id}/tokens", openapi_extra={"x-right": "read_content"}
)
def preview_dataset_tokens(
    version_id: Id,
    row_id: Id,
    model_id: ModelId,
    max_length: MaxLength = DEFAULT_LIMIT,
    skip: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=v.MOST_TOKENS)] = 2000,
) -> v.DatasetTokenPreview:
    """Show a row as the training gives it to this model: token by token, with the cut and what counts."""
    look = _service().tokens.look(version_id, row_id, model_id, max_length)
    return v.token_preview_view(look, skip, limit)


@router.get("/versions/{version_id}/tokens", openapi_extra={"x-right": "look"})
def get_dataset_token_count(
    version_id: Id, model_id: ModelId, max_length: MaxLength = DEFAULT_LIMIT
) -> v.DatasetTokenCount:
    """Return the last totals of a version for this model and this length limit."""
    return v.token_count_view(_service().tokens.count(version_id, model_id, max_length), max_length)


@router.post(
    "/versions/{version_id}/tokens",
    status_code=202,
    openapi_extra={
        "x-audit": "Changes nothing. It counts in the background.",
        "x-right": "look",
    },
)
def count_dataset_tokens(version_id: Id, body: v.NewDatasetTokenCount) -> v.DatasetTokenCount:
    """Count the tokens of all rows to train and to validate with, as the log of a training does."""
    count = _service().tokens.start(version_id, body.model_id, body.max_length)
    return v.token_count_view(count, body.max_length)
