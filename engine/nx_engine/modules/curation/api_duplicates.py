"""Routes for copies, below `/api/v1/curation/duplicates`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.sources import Document, DocumentFilter, Sources, iter_documents
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from .api_shared import CurationProject, CurationRun, logs, run_info, service
from .copies.clusters import KeepReason
from .copies.difference import Side
from .duplicates import (
    ClusterFilter,
    DuplicateSettings,
    Effect,
    LookReason,
    MemberState,
    Report,
)
from .models import DuplicateClusterRow, DuplicateMemberRow, TemplatePartRow
from .runs import RunKind

router = APIRouter()

ProjectId = Annotated[str, Query(min_length=1)]


# What goes over the wire


class DuplicateLimits(ContractModel):
    near: float
    """Share of common word groups from which two texts are near copies, from 0.6 to 1."""
    meaning: float
    """Likeness from which two texts mean the same, from 0.7 to 1."""
    use_meaning: bool
    across_languages: bool
    """Also show the same content in two languages as copies."""


class DuplicateReport(ContractModel):
    """What the last look for copies did."""

    finished_at: UtcDatetime
    documents: int
    held: int
    not_readable: int
    same_text: int
    near: int
    meaning: int | None
    """`null` means that the meaning was not compared. The next two fields say why."""
    meaning_skipped: str | None
    meaning_next_step: str | None
    seconds: dict[str, float]
    outdated: bool
    """The rules, the languages or the ignored template parts changed since then."""


class DuplicateEffect(ContractModel):
    limit: float
    groups: int
    copies: int
    """Documents that are more than the one to keep of each group."""


class DuplicateOverview(ContractModel):
    limits: DuplicateLimits
    report: DuplicateReport | None
    groups: int
    suggested: int
    """Copies that the app suggests to remove. Nothing is removed before you confirm."""
    look: int
    """Documents that a person has to compare first."""
    removed: int
    state: str
    """Send it back to remove everything that is suggested. It changes with the suggestions."""
    near_effects: list[DuplicateEffect]
    meaning_effects: list[DuplicateEffect]
    ignored_template_parts: int
    run: CurationRun | None


class DuplicateLimitsChange(ContractModel):
    project_id: str = Field(min_length=1)
    limits: DuplicateLimits


class DuplicateDocument(ContractModel):
    """A document of a group, compared with the one to keep."""

    document_id: Id
    name: str
    path: str
    source_name: str
    modified_at: UtcDatetime | None
    state: MemberState
    look_because: LookReason | None
    look_text: str | None
    same_text: bool
    overlap: float | None
    meaning: float | None


class DuplicateWeakestLink(ContractModel):
    one_id: Id
    one_name: str
    two_id: Id
    two_name: str
    likeness: float
    scale: str
    """`text` or `meaning`."""


class DuplicateGroup(ContractModel):
    id: Id
    number: int
    kept_document_id: Id
    kept_because: KeepReason
    kept_text: str
    documents: list[DuplicateDocument]
    """The one to keep first. At most 50, see `document_count`."""
    document_count: int
    suggested: int
    look: int
    removed: int
    weakest: DuplicateWeakestLink


class DuplicateSegment(ContractModel):
    side: Side
    text: str
    matters: bool
    """A number or a "not" is different here."""


class DuplicateDifference(ContractModel):
    one_id: Id
    two_id: Id
    segments: list[DuplicateSegment]
    cut_short: bool


class DuplicatesRemoval(ContractModel):
    """Remove everything that is suggested."""

    project_id: str = Field(min_length=1)
    state: str
    """From the overview that the user saw. A changed list is refused."""


class DuplicateGroupRemoval(ContractModel):
    kept_document_id: Id
    """The one that the user saw as the one to keep."""
    document_ids: list[Id] = Field(min_length=1, max_length=1000)


class DuplicatesUndo(ContractModel):
    project_id: str = Field(min_length=1)
    step_id: Id | None = None
    group_id: Id | None = None


class DuplicateStep(ContractModel):
    """Copies that were removed together."""

    id: Id
    created_at: UtcDatetime
    documents: int
    removed: int
    """How many of them are still removed."""


class DuplicatesChanged(ContractModel):
    documents: int
    step_id: Id | None = None


class DuplicateKeep(ContractModel):
    project_id: str = Field(min_length=1)
    document_id: Id


class LostDocument(ContractModel):
    """Copies were removed because this document stays, and now it is gone."""

    kept_document_id: Id
    removed_documents: int
    suggested_id: Id
    suggested_name: str


class TemplatePart(ContractModel):
    id: Id
    text: str
    documents: int
    ignored: bool


class TemplatePartsChange(ContractModel):
    project_id: str = Field(min_length=1)
    ignored_ids: list[Id] = Field(max_length=1000)
    add_text: str = Field(default="", max_length=100_000)
    """More text to ignore, one paragraph in each line."""


LOOK_TEXTS = {
    LookReason.NUMBERS: "A number is different",
    LookReason.NEGATIONS: "A “not” is different",
    LookReason.VERSIONS: "The names say that these are two versions. See “Old versions”",
    LookReason.MEANING_ONLY: "Other words, and probably the same meaning",
    LookReason.INDIRECT: "Only like another document of this group",
}
KEEP_TEXTS = {
    KeepReason.BY_HAND: "You chose it",
    KeepReason.HAS_CATEGORY: "It has a category already",
    KeepReason.NAME_SAYS_COPY: "The names of the others say that they are copies",
    KeepReason.NEWEST: "It is the newest",
    KeepReason.LONGEST: "It has the most text",
    KeepReason.FIRST: "It has the shortest path",
}


@router.get("")
def get_duplicates(project_id: ProjectId) -> DuplicateOverview:
    """What was found, what the limits would do, and what is removed."""
    here = service()
    totals = here.duplicates.totals(project_id)
    report = here.duplicates.report(project_id)
    near, meaning = here.duplicates.effects(project_id)
    run = here.runs.latest(RunKind.DUPLICATES, project_id)
    return DuplicateOverview(
        limits=_limits(here.duplicates.settings(project_id)),
        report=None if report is None else _report(report, here.duplicates.made_with(project_id)),
        groups=totals["groups"],
        suggested=totals[MemberState.SUGGESTED],
        look=totals[MemberState.LOOK],
        removed=len(here.duplicates.removed(project_id)),
        state=here.duplicates.state(project_id),
        near_effects=[_effect(effect) for effect in near],
        meaning_effects=[_effect(effect) for effect in meaning],
        ignored_template_parts=sum(row.ignored for row in here.duplicates.templates(project_id)),
        run=None if run is None else run_info(run),
    )


@router.post("/runs", status_code=202, openapi_extra=logs("curation.settings_changed"))
def start_duplicates(body: CurationProject) -> CurationRun:
    """Compare all documents. This removes nothing."""
    return run_info(service().runs.start(RunKind.DUPLICATES, body.project_id))


@router.put("/limits", openapi_extra=logs("curation.settings_changed"))
def change_limits(body: DuplicateLimitsChange) -> DuplicateLimits:
    """Change the limits. The groups follow at once, and nothing is removed."""
    new = DuplicateSettings(**body.limits.model_dump())
    return _limits(service().duplicates.save_settings(body.project_id, new))


@router.get("/groups")
def list_groups(
    project_id: ProjectId, page: PageQuery, show: ClusterFilter = ClusterFilter.OPEN
) -> Page[DuplicateGroup]:
    """The groups of copies, with the document to keep and the reason."""
    here = service().duplicates
    found = here.clusters(project_id, page, show)
    groups = [(cluster, here.cluster(cluster.id)[1]) for cluster in found.items]
    documents = _documents(
        project_id, [member.document_id for _, members in groups for member in members]
    )
    return Page(
        items=[_group(cluster, members, documents) for cluster, members in groups],
        next_cursor=found.next_cursor,
    )


@router.get("/groups/{group_id}")
def get_group(group_id: Id) -> DuplicateGroup:
    """One group."""
    cluster, members = service().duplicates.cluster(group_id)
    documents = _documents(cluster.project_id, [member.document_id for member in members])
    return _group(cluster, members, documents)


@router.get("/difference")
def compare_documents(one_id: Id, two_id: Id) -> DuplicateDifference:
    """What two documents do not have in common, redacted."""
    segments, cut_short = service().duplicates.compare(one_id, two_id)
    return DuplicateDifference(
        one_id=one_id,
        two_id=two_id,
        segments=[
            DuplicateSegment(side=segment.side, text=segment.text, matters=segment.matters)
            for segment in segments
        ],
        cut_short=cut_short,
    )


@router.post("/removals", status_code=201, openapi_extra=logs("curation.duplicates_removed"))
def remove_suggested(body: DuplicatesRemoval) -> DuplicatesChanged:
    """Remove every suggested copy, exactly as it was shown. It can be undone."""
    here = service().duplicates
    step_id = here.remove_suggested(body.project_id, body.state)
    return _changed(body.project_id, step_id)


@router.post(
    "/groups/{group_id}/removals",
    status_code=201,
    openapi_extra=logs("curation.duplicates_removed"),
)
def remove_from_group(group_id: Id, body: DuplicateGroupRemoval) -> DuplicatesChanged:
    """Remove the chosen documents of one group. It can be undone."""
    here = service().duplicates
    cluster, _ = here.cluster(group_id)
    step_id = here.remove(group_id, body.kept_document_id, body.document_ids)
    return _changed(cluster.project_id, step_id)


@router.post("/groups/{group_id}/keep-all", openapi_extra=logs("curation.duplicates_all_kept"))
def keep_all(group_id: Id) -> DuplicateGroup:
    """All documents of this group stay. They still count as copies for the test split."""
    service().duplicates.keep_all(group_id)
    return get_group(group_id)


@router.post("/keep", status_code=204, openapi_extra=logs("curation.duplicate_kept"))
def keep_document(body: DuplicateKeep) -> None:
    """Keep this document of its group. When it was removed, it comes back."""
    service().duplicates.keep(body.project_id, body.document_id)


@router.get("/steps")
def list_steps(project_id: ProjectId) -> list[DuplicateStep]:
    """Every removal, the newest first."""
    return [
        DuplicateStep(
            id=batch.id,
            created_at=batch.created_at,
            documents=batch.documents,
            removed=batch.removed,
        )
        for batch in service().duplicates.batches(project_id)
    ]


@router.post("/undo", openapi_extra=logs("curation.duplicates_brought_back"))
def undo_removal(body: DuplicatesUndo) -> DuplicatesChanged:
    """Bring back what one step removed, or a whole group, or everything."""
    count = service().duplicates.undo(
        body.project_id, batch_id=body.step_id, cluster_id=body.group_id
    )
    return DuplicatesChanged(documents=count, step_id=body.step_id)


@router.get("/lost")
def list_lost(project_id: ProjectId) -> list[LostDocument]:
    """Removed copies whose kept document is gone, with the one to bring back."""
    lost = service().duplicates.lost(project_id)
    documents = _documents(project_id, [row.suggested_document_id for row in lost])
    return [
        LostDocument(
            kept_document_id=row.kept_document_id,
            removed_documents=len(row.removed_document_ids),
            suggested_id=row.suggested_document_id,
            suggested_name=documents[row.suggested_document_id].name,
        )
        for row in lost
    ]


@router.get("/template-parts")
def list_template_parts(project_id: ProjectId) -> list[TemplatePart]:
    """Paragraphs that stand in many documents, such as the text of a form."""
    return [_part(row) for row in service().duplicates.templates(project_id)]


@router.put("/template-parts", openapi_extra=logs("curation.template_parts_changed"))
def change_template_parts(body: TemplatePartsChange) -> list[TemplatePart]:
    """Choose what to leave out when documents are compared. Look for copies again after it."""
    here = service().duplicates
    here.ignore_templates(body.project_id, set(body.ignored_ids), [body.add_text])
    return [_part(row) for row in here.templates(body.project_id)]


# From rows to the wire


def _limits(now: DuplicateSettings) -> DuplicateLimits:
    return DuplicateLimits(
        near=now.near,
        meaning=now.meaning,
        use_meaning=now.use_meaning,
        across_languages=now.across_languages,
    )


def _report(report: Report, made_with: str) -> DuplicateReport:
    return DuplicateReport.model_validate(
        {name: getattr(report, name) for name in DuplicateReport.model_fields if name != "outdated"}
        | {"outdated": report.made_with != made_with}
    )


def _effect(effect: Effect) -> DuplicateEffect:
    return DuplicateEffect(limit=effect.limit, groups=effect.groups, copies=effect.copies)


def _changed(project_id: str, step_id: str) -> DuplicatesChanged:
    batches = service().duplicates.batches(project_id)
    count = next((batch.documents for batch in batches if batch.id == step_id), 0)
    return DuplicatesChanged(documents=count, step_id=step_id)


def _documents(project_id: str, document_ids: list[str]) -> dict[str, Document]:
    found: dict[str, Document] = {}
    for first in range(0, len(document_ids), 200):
        some = tuple(document_ids[first : first + 200])
        wanted = DocumentFilter(project_id=project_id, document_ids=some, states=())
        found |= {d.id: d for d in iter_documents(registry.get(Sources), wanted)}
    return found


SHOWN = 50


def _group(
    cluster: DuplicateClusterRow,
    members: list[DuplicateMemberRow],
    documents: Mapping[str, Document],
) -> DuplicateGroup:
    def name(document_id: str) -> str:
        document = documents.get(document_id)
        return document.name if document else "A document that is gone"

    kept_because = KeepReason(cluster.kept_because)
    return DuplicateGroup(
        id=cluster.id,
        number=cluster.number,
        kept_document_id=cluster.kept_document_id,
        kept_because=kept_because,
        kept_text=KEEP_TEXTS[kept_because],
        documents=[_member(member, documents[member.document_id]) for member in members[:SHOWN]],
        document_count=cluster.member_count,
        suggested=cluster.suggested_count,
        look=cluster.look_count,
        removed=cluster.removed_count,
        weakest=DuplicateWeakestLink(
            one_id=cluster.weakest_one_id,
            one_name=name(cluster.weakest_one_id),
            two_id=cluster.weakest_two_id,
            two_name=name(cluster.weakest_two_id),
            likeness=cluster.weakest_likeness,
            scale=cluster.weakest_scale,
        ),
    )


def _member(member: DuplicateMemberRow, document: Document) -> DuplicateDocument:
    look = None if member.look_because is None else LookReason(member.look_because)
    return DuplicateDocument(
        document_id=member.document_id,
        name=document.name,
        path=document.path,
        source_name=document.source_name,
        modified_at=document.modified_at,
        state=MemberState(member.state),
        look_because=look,
        look_text=None if look is None else LOOK_TEXTS[look],
        same_text=member.same_text,
        overlap=member.overlap,
        meaning=member.meaning,
    )


def _part(row: TemplatePartRow) -> TemplatePart:
    return TemplatePart(id=row.id, text=row.text, documents=row.document_count, ignored=row.ignored)
