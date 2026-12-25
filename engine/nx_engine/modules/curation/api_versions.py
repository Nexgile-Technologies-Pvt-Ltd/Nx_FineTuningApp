"""Routes for old versions of documents, below `/api/v1/curation/versions`."""

from __future__ import annotations

import base64
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.sources import DocumentFilter, Sources, iter_documents
from nx_engine.core import registry
from nx_engine.core.errors import InvalidError
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from .api_shared import CurationProject, CurationRun, run_info, service
from .chunks import DatasetWithDocument
from .models import VersionDecisionRow
from .old_versions import (
    OUT_OF_USE,
    TO_CONFIRM,
    DocumentVersionState,
    Family,
    FamilyFilter,
    Member,
    VersionDecisionKind,
    facts_of,
)
from .runs import RunKind
from .versions.order import VersionQuestionKind

router = APIRouter()

ProjectId = Annotated[str, Query(min_length=1)]


def _needs(right: str, *actions: str) -> dict[str, Any]:
    """Who may use a route, and which entries it leaves in the activity log."""
    return {"x-right": right} | ({"x-audit": list(actions)} if actions else {})


# What goes over the wire


type SaidBy = Literal["document", "person"]


class VersionFacts(ContractModel):
    """What is known about a document, and the words of the document that say it."""

    effective_from: date | None
    date_said_by: SaidBy | None
    date_quotes: list[str]
    version: str | None
    version_said_by: SaidBy | None
    version_quote: str | None
    areas: list[str]
    """Where it applies, such as "Germany". Empty when nobody says it."""
    areas_said_by: SaidBy | None
    area_quotes: list[str]


class VersionQuestion(ContractModel):
    """Something that a person has to say, because the app does not guess."""

    question: VersionQuestionKind
    text: str


class VersionDecision(ContractModel):
    """What the owner of a document confirmed, with the evidence of that moment."""

    id: Id
    kind: VersionDecisionKind
    owner_name: str
    entered_by: str
    """Who typed it in. `owner_name` is the person who is responsible for the document."""
    decided_at: UtcDatetime
    reason: str
    retired_from: date | None
    successor_id: Id | None
    successor_name: str | None
    document_facts: VersionFacts
    successor_facts: VersionFacts | None


class VersionDataset(ContractModel):
    """A version of a dataset that was made from a document."""

    dataset_version_id: Id
    name: str
    chunks: int
    """How many of its passages come from the document."""


class DocumentVersion(ContractModel):
    """One version of a document, compared with the others."""

    document_id: Id
    name: str
    path: str
    source_name: str
    state: DocumentVersionState
    facts: VersionFacts
    questions: list[VersionQuestion]
    successor_id: Id | None
    """The version that takes its place, by decision or as the app suggests."""
    successor_name: str | None
    replaced_from: date | None
    """The first day on which the successor applies."""
    successor_is_gone: bool
    """It was retired, and the version that took its place is not used any more."""
    changed_since: bool
    """The file changed after the last decision about it."""
    partly_replaced_by: list[str]
    """Names of later versions that cover only a part of its area."""
    elsewhere: list[str]
    """Names of versions for other areas."""
    history: list[VersionDecision]
    """Every decision about it, the newest first."""
    datasets: list[VersionDataset]


class VersionFamily(ContractModel):
    """Versions of one document, the oldest first."""

    id: Id
    title: str
    documents: list[DocumentVersion]
    to_confirm: int
    to_answer: int


class VersionReport(ContractModel):
    """What the last look at the documents did."""

    finished_at: UtcDatetime
    documents: int
    held: int
    not_readable: int


class DatasetWithRetired(ContractModel):
    """A version of a dataset that was made from documents that are retired today."""

    dataset_version_id: Id
    name: str
    documents: list[str]
    """The names of the retired documents."""
    chunks: int


class VersionsOverview(ContractModel):
    report: VersionReport | None
    not_read: int
    """Documents that are new or have changed since the last look."""
    families: int
    to_confirm: int
    """Documents that another version replaces. They stay in use until you confirm it."""
    to_answer: int
    retired: int
    retire_later: int
    datasets: list[DatasetWithRetired]
    run: CurationRun | None


class VersionFactsChange(ContractModel):
    """What a person says about a document. `null` means: as the app read it."""

    project_id: str = Field(min_length=1)
    effective_from: date | None = None
    version: str | None = Field(default=None, max_length=40)
    areas: list[Annotated[str, Field(max_length=100)]] | None = Field(default=None, max_length=60)


class VersionLink(ContractModel):
    project_id: str = Field(min_length=1)
    one_id: Id
    two_id: Id


class DocumentRetirement(ContractModel):
    """The owner confirms what was shown: this version takes its place from that day on."""

    project_id: str = Field(min_length=1)
    successor_id: Id
    retired_from: date
    owner_name: str = Field(max_length=200)


class VersionsKept(ContractModel):
    project_id: str = Field(min_length=1)
    document_ids: list[Id] = Field(min_length=1, max_length=500)
    owner_name: str = Field(max_length=200)
    reason: str = Field(default="", max_length=2000)


class DocumentReturn(ContractModel):
    project_id: str = Field(min_length=1)
    owner_name: str = Field(max_length=200)
    reason: str = Field(max_length=2000)


QUESTION_TEXTS = {
    VersionQuestionKind.DATE_MISSING: "From when does it apply? The document does not say it.",
    VersionQuestionKind.DATE_SEVERAL: "From when does it apply? The document names several days.",
    VersionQuestionKind.DATE_UNCLEAR: "From when does it apply? The date can be read in more than one way.",
    VersionQuestionKind.AREA_MISSING: "Where does it apply? Only one of the versions names an area.",
    VersionQuestionKind.AREAS_NOT_COMPARED: "Do the areas overlap? The app does not know how they relate.",
    VersionQuestionKind.ORDER: "Which one is newer? The later date has the lower version number.",
    VersionQuestionKind.SAME_DATE: "Which one is newer? Two versions start on the same day.",
    VersionQuestionKind.CHANGED: "The file changed. Look for old versions again.",
}


@router.get("", openapi_extra=_needs("look"))
def get_versions(project_id: ProjectId) -> VersionsOverview:
    """How many documents were replaced, wait for an answer, or are retired."""
    here = service()
    report = here.old_versions.report(project_id)
    families = here.old_versions.families(project_id)
    retired = sorted(here.old_versions.retired(project_id))
    run = here.runs.latest(RunKind.VERSIONS, project_id)
    return VersionsOverview(
        report=None
        if report is None
        else VersionReport.model_validate(
            {name: getattr(report, name) for name in VersionReport.model_fields}
        ),
        not_read=here.old_versions.not_read(project_id),
        families=len(families),
        to_confirm=sum(family.count(TO_CONFIRM) for family in families),
        to_answer=sum(family.count([DocumentVersionState.ASK]) for family in families),
        retired=len(retired),
        retire_later=sum(family.count([DocumentVersionState.RETIRES_LATER]) for family in families),
        datasets=_datasets(here.chunks.used_in(retired), _names(project_id, retired)),
        run=None if run is None else run_info(run),
    )


@router.post("/runs", status_code=202, openapi_extra=_needs("build", "curation.settings_changed"))
def start_versions(body: CurationProject) -> CurationRun:
    """Read dates, areas and version numbers of new and changed documents. It retires nothing."""
    return run_info(service().runs.start(RunKind.VERSIONS, body.project_id))


@router.get("/families", openapi_extra=_needs("read_content"))
def list_families(
    project_id: ProjectId, page: PageQuery, show: FamilyFilter = FamilyFilter.OPEN
) -> Page[VersionFamily]:
    """Documents that are versions of each other, with what replaces what, and why."""
    found = [f for f in service().old_versions.families(project_id) if f.matches(show)]
    if page.cursor is not None:
        after = _read_cursor(page.cursor)
        found = [family for family in found if family.place > after]
    shown = found[: page.limit]
    more = len(found) > page.limit
    return Page(
        items=_families(project_id, shown),
        next_cursor=_write_cursor(shown[-1].place) if more else None,
    )


@router.get("/families/{document_id}", openapi_extra=_needs("read_content"))
def get_family(document_id: Id, project_id: ProjectId) -> VersionFamily:
    """All versions of the document with this ID."""
    return _families(project_id, [service().old_versions.family_of(project_id, document_id)])[0]


@router.put(
    "/documents/{document_id}/facts",
    status_code=204,
    openapi_extra=_needs("build", "curation.version_facts_changed"),
)
def change_version_facts(document_id: Id, body: VersionFactsChange) -> None:
    """Say from when and where a document applies, or which version it is."""
    service().old_versions.answer(
        body.project_id,
        document_id,
        effective_from=body.effective_from,
        version=body.version,
        typed_regions=body.areas,
    )


@router.post("/links", status_code=204, openapi_extra=_needs("build", "curation.versions_linked"))
def link_versions(body: VersionLink) -> None:
    """Say that two documents are versions of one, although their names differ."""
    service().old_versions.link(body.project_id, body.one_id, body.two_id)


@router.post(
    "/documents/{document_id}/retire",
    status_code=204,
    openapi_extra=_needs("build", "curation.document_retired"),
)
def retire_document(document_id: Id, body: DocumentRetirement) -> None:
    """Retire a document that another version replaces, with the name of its owner.

    Until the day on which the new version applies, the old one stays in use. It works only for
    what the app suggests from dates, areas and versions, and only as it was shown.
    """
    service().old_versions.retire(
        body.project_id,
        document_id,
        successor_id=body.successor_id,
        retired_from=body.retired_from,
        owner_name=body.owner_name,
    )


@router.post("/keep", status_code=204, openapi_extra=_needs("build", "curation.versions_kept"))
def keep_versions(body: VersionsKept) -> None:
    """These documents stay in use next to each other. The app does not ask again."""
    service().old_versions.keep(
        body.project_id, body.document_ids, owner_name=body.owner_name, reason=body.reason
    )


@router.post(
    "/documents/{document_id}/bring-back",
    status_code=204,
    openapi_extra=_needs("build", "curation.document_brought_back"),
)
def bring_back_document(document_id: Id, body: DocumentReturn) -> None:
    """Use a retired document again, for example for old cases. It needs a reason."""
    service().old_versions.bring_back(
        body.project_id, document_id, owner_name=body.owner_name, reason=body.reason
    )


# From rows to the wire


def _write_cursor(place: tuple[str, str]) -> str:
    return base64.urlsafe_b64encode(json.dumps(place).encode()).decode()


def _read_cursor(cursor: str) -> tuple[str, str]:
    try:
        title, family_id = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        return str(title), str(family_id)
    except ValueError as error:
        raise InvalidError(
            "The position in this list is not valid.",
            next_step="Load the list again from the start, without a cursor.",
            code="core.bad_cursor",
        ) from error


def _families(project_id: str, families: list[Family]) -> list[VersionFamily]:
    members = [member for family in families for member in family.members]
    ids = [member.id for member in members]
    here = service()
    history = here.old_versions.history(ids)
    datasets = here.chunks.used_in(ids)
    names = {member.id: member.document.name for member in members}
    in_use = {member.id for member in members if member.state is not DocumentVersionState.RETIRED}
    gone = {member.successor_id for member in members if member.successor_id} - names.keys()
    names |= _names(project_id, gone)
    return [
        VersionFamily(
            id=family.id,
            title=family.title,
            documents=[
                _document(
                    member,
                    names,
                    history.get(member.id, []),
                    datasets.get(member.id, []),
                    is_covered=_is_covered(member, family, in_use),
                )
                for member in family.members
            ],
            to_confirm=family.count(TO_CONFIRM),
            to_answer=family.count([DocumentVersionState.ASK]),
        )
        for family in families
    ]


def _is_covered(member: Member, family: Family, in_use: set[str]) -> bool:
    """Whether the version that took its place, or one that took the place of that, is used."""
    after = {other.id: other.successor_id for other in family.members}
    seen, now = {member.id}, member.successor_id
    while now is not None and now not in seen:
        if now in in_use:
            return True
        seen.add(now)
        now = after.get(now)
    return False


def _document(
    member: Member,
    names: Mapping[str, str],
    history: list[VersionDecisionRow],
    datasets: list[DatasetWithDocument],
    *,
    is_covered: bool,
) -> DocumentVersion:
    document, judgement = member.document, member.judgement
    out = member.state in OUT_OF_USE
    decision = member.decision
    asks = member.state is DocumentVersionState.ASK
    successor_id = member.successor_id
    return DocumentVersion(
        document_id=document.id,
        name=document.name,
        path=document.path,
        source_name=document.source_name,
        state=member.state,
        facts=VersionFacts.model_validate(facts_of(member)),
        questions=[
            VersionQuestion(question=question, text=QUESTION_TEXTS[question])
            for question in (judgement.questions if asks else ())
        ],
        successor_id=successor_id,
        successor_name=names.get(successor_id) if successor_id else None,
        replaced_from=decision.retired_from if out and decision else judgement.replaced_from,
        successor_is_gone=out and not is_covered,
        changed_since=decision is not None and decision.document_version != document.version,
        partly_replaced_by=[names[key] for key in judgement.partly_replaced_by],
        elsewhere=[names[key] for key in judgement.elsewhere],
        history=[_decision(row) for row in history],
        datasets=[
            VersionDataset(
                dataset_version_id=row.dataset_version_id, name=row.name, chunks=row.chunks
            )
            for row in datasets
        ],
    )


def _decision(row: VersionDecisionRow) -> VersionDecision:
    successor = row.evidence["successor"]
    return VersionDecision(
        id=row.id,
        kind=VersionDecisionKind(row.kind),
        owner_name=row.owner_name,
        entered_by=row.entered_by,
        decided_at=row.decided_at,
        reason=row.reason,
        retired_from=row.retired_from,
        successor_id=row.successor_id,
        successor_name=row.evidence["successor_name"],
        document_facts=VersionFacts.model_validate(row.evidence["document"]),
        successor_facts=None if successor is None else VersionFacts.model_validate(successor),
    )


def _datasets(
    used: Mapping[str, list[DatasetWithDocument]], names: Mapping[str, str]
) -> list[DatasetWithRetired]:
    titles: dict[str, str] = {}
    documents: defaultdict[str, list[str]] = defaultdict(list)
    chunks: Counter[str] = Counter()
    for document_id, datasets in used.items():
        for row in datasets:
            titles[row.dataset_version_id] = row.name
            documents[row.dataset_version_id].append(
                names.get(document_id, "A document that is gone")
            )
            chunks[row.dataset_version_id] += row.chunks
    return [
        DatasetWithRetired(
            dataset_version_id=key, name=title, documents=sorted(documents[key]), chunks=chunks[key]
        )
        for key, title in sorted(titles.items(), key=lambda item: (item[1].casefold(), item[0]))
    ]


def _names(project_id: str, document_ids: Iterable[str]) -> dict[str, str]:
    """Also of documents that are not there any more."""
    ids = list(document_ids)
    found: dict[str, str] = {}
    for first in range(0, len(ids), 200):
        some = tuple(ids[first : first + 200])
        wanted = DocumentFilter(project_id=project_id, document_ids=some, states=())
        found |= {d.id: d.name for d in iter_documents(registry.get(Sources), wanted)}
    return found
