"""Routes for the concept map, below `/api/v1/curation/map`."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterable, Sequence
from typing import Annotated, Any

from fastapi import APIRouter, Query
from fastapi.responses import Response
from pydantic import Field

from nx_engine.contracts.sources import DocumentFilter, Sources, iter_documents
from nx_engine.core import registry
from nx_engine.core.errors import InvalidError
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime, utc_now
from nx_engine.core.web import PageQuery

from .api_shared import CurationProject, CurationRun, run_info, service
from .concept_map import (
    LONGEST_DEFINITION,
    LONGEST_NAME,
    BackToDraft,
    Entry,
    EntryFilter,
    EntryOrigin,
    EntryState,
    Found,
)
from .concepts.files import ENDINGS, LARGEST, Columns, MapFormat
from .concepts.terms import EntryKind, LinkKind, NameRole
from .map_runs import MOST_PASSAGES, MapSettings, no_model
from .models import MapPassageRow
from .runs import RunKind

router = APIRouter()

ProjectId = Annotated[str, Query(min_length=1)]


def _needs(right: str, *actions: str) -> dict[str, Any]:
    return {"x-right": right} | ({"x-audit": list(actions)} if actions else {})


# What goes over the wire


class ConceptDraftSettings(ContractModel):
    model_id: str | None
    passages: int = Field(ge=1, le=MOST_PASSAGES)
    """How many passages the model reads, spread over all documents."""


class ConceptMapPlan(ContractModel):
    """What a draft would do with the settings that are saved."""

    chunks: int
    passages: int
    documents: int
    questions: int
    """About this many questions to the model. Some more follow for words with two meanings."""


class ConceptMapCount(ContractModel):
    kind: EntryKind
    state: EntryState
    count: int


class ConceptMapOverview(ContractModel):
    settings: ConceptDraftSettings
    plan: ConceptMapPlan
    counts: list[ConceptMapCount]
    not_found: int
    """Terms that no chunk has."""
    changed: int
    """Entries that went back to a draft, because a document or a file changed."""
    not_looked: int
    """Entries that the app has not looked for in the chunks yet."""
    draft_run: CurationRun | None
    look_run: CurationRun | None


class ConceptDraftStart(ContractModel):
    project_id: str = Field(min_length=1)
    settings: ConceptDraftSettings


class ConceptTermRef(ContractModel):
    id: Id
    text: str
    state: EntryState


class ConceptEntry(ContractModel):
    """A term, another name of a term, or a link between two terms."""

    id: Id
    kind: EntryKind
    state: EntryState
    text: str
    """Empty for a link."""
    term: ConceptTermRef | None
    """For another name: its term. For a link: the term where it begins."""
    link_kind: LinkKind | None
    target: ConceptTermRef | None
    definition: str
    language: str | None
    role: NameRole | None
    identifier: str | None
    """What the file calls it that it came from. It never changes."""
    origin: EntryOrigin
    source_name: str
    """The model, the file or the person."""
    reason: BackToDraft | None
    """Why it went back to a draft."""
    confidence: float | None
    """Only for what a model found: `found` of `asked` passages, with some doubt when there are few."""
    found: int
    asked: int
    chunks: int | None
    """So many chunks have it. `null` until the app has looked."""
    same_name: bool
    """Another term has this name too, with another meaning."""
    decided_by: str | None
    decided_at: UtcDatetime | None


class ConceptPassage(ContractModel):
    chunk_id: Id
    document_id: Id
    document_name: str | None
    """`null` when the document is not in the workspace any more."""
    quote: str
    """Redacted. Empty when the rules for personal data have changed since."""
    gone: bool
    """The document does not say this any more."""


class ConceptEntryDetails(ContractModel):
    entry: ConceptEntry
    passages: list[ConceptPassage]
    names: list[ConceptEntry]
    """The other names of this term."""
    links: list[ConceptEntry]


class ConceptDecision(ContractModel):
    project_id: str = Field(min_length=1)
    entry_ids: list[Id] = Field(min_length=1, max_length=200)
    state: EntryState


class ConceptFilter(ContractModel):
    kinds: list[EntryKind] = Field(default=[])
    states: list[EntryState] = Field(default=[])
    origin: EntryOrigin | None = None
    found: Found | None = None
    changed: bool = False
    text: str = Field(default="", max_length=LONGEST_NAME)
    term_id: Id | None = None


class ConceptDecisionForAll(ContractModel):
    """The same decision for everything that a filter shows."""

    project_id: str = Field(min_length=1)
    filter: ConceptFilter
    state: EntryState


class ConceptDecided(ContractModel):
    changed: int
    in_loop: int
    """Links that were not confirmed, because they go round in a circle."""


class NewConceptTerm(ContractModel):
    project_id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=LONGEST_NAME)
    definition: str = Field(default="", max_length=LONGEST_DEFINITION)


class NewConceptName(ContractModel):
    project_id: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=LONGEST_NAME)


class NewConceptLink(ContractModel):
    project_id: str = Field(min_length=1)
    source_id: Id
    kind: LinkKind
    target_id: Id


class ConceptEntryChange(ContractModel):
    """What is left out stays as it is. A change by a person also confirms the entry."""

    project_id: str = Field(min_length=1)
    text: str | None = Field(default=None, min_length=1, max_length=LONGEST_NAME)
    definition: str | None = Field(default=None, max_length=LONGEST_DEFINITION)
    link_kind: LinkKind | None = None
    turn: bool = False
    """Only for a link: let it begin where it ended."""


class ConceptMerge(ContractModel):
    project_id: str = Field(min_length=1)
    into_id: Id


class ConceptEntryId(ContractModel):
    id: Id


class ConceptColumns(ContractModel):
    """Which column of a table has what. Each one is the number of a column, from 0."""

    id: int | None = Field(default=None, ge=0)
    term: int | None = Field(default=None, ge=0)
    language: int | None = Field(default=None, ge=0)
    synonyms: int | None = Field(default=None, ge=0)
    translations: int | None = Field(default=None, ge=0)
    hidden_names: int | None = Field(default=None, ge=0)
    definition: int | None = Field(default=None, ge=0)
    is_a: int | None = Field(default=None, ge=0)
    part_of: int | None = Field(default=None, ge=0)
    broader: int | None = Field(default=None, ge=0)
    related: int | None = Field(default=None, ge=0)


class ConceptFile(ContractModel):
    project_id: str = Field(min_length=1)
    name: str = Field(min_length=1, max_length=500)
    data: str = Field(min_length=1, max_length=LARGEST * 4 // 3 + 4)
    """The file as base64."""
    columns: ConceptColumns | None = None
    """Only for a table. Left out, the app goes by the names of the columns."""


class ConceptTable(ContractModel):
    headers: list[str]
    rows: list[list[str]]
    """The first ones, to look at."""
    columns: ConceptColumns


class ConceptFileTerm(ContractModel):
    text: str
    identifier: str | None
    definition: str


class ConceptLeftOut(ContractModel):
    what: str
    count: int


class ConceptImportPreview(ContractModel):
    """What the app would take from a file. Nothing is saved yet."""

    table: ConceptTable | None
    terms: int
    names: int
    links: int
    already_there: int
    examples: list[ConceptFileTerm]
    left_out: list[ConceptLeftOut]
    refers_to: list[str]
    """Addresses of other files that this one names. The app never opens them."""


class ConceptImported(ContractModel):
    new: int
    changed: int
    as_before: int
    run: CurationRun
    """The app looks for the terms in the chunks now."""


# Look


@router.get(
    "",
    openapi_extra={**_needs("look"), "x-no-training-content": "`passages` is only a number here"},
)
def get_concept_map(project_id: ProjectId) -> ConceptMapOverview:
    """How many entries there are, and what a draft would do."""
    here = service()
    chosen, plan = here.map_runs.settings(project_id), here.map_runs.plan(project_id)
    counts = here.concept_map.counts(project_id)
    drafted = here.runs.latest(RunKind.MAP_DRAFT, project_id)
    looked = here.runs.latest(RunKind.MAP_LOOK, project_id)
    return ConceptMapOverview(
        settings=ConceptDraftSettings(model_id=chosen.model_id, passages=chosen.passages),
        plan=ConceptMapPlan(
            chunks=plan.chunks,
            passages=plan.passages,
            documents=plan.documents,
            questions=plan.questions,
        ),
        counts=[
            ConceptMapCount(kind=kind, state=state, count=count)
            for (kind, state), count in sorted(counts.states.items())
        ],
        not_found=counts.not_found,
        changed=counts.changed,
        not_looked=counts.not_looked,
        draft_run=run_info(drafted) if drafted else None,
        look_run=run_info(looked) if looked else None,
    )


@router.get("/entries", openapi_extra=_needs("read_content"))
def list_concept_entries(
    project_id: ProjectId,
    page: PageQuery,
    kind: Annotated[list[EntryKind] | None, Query()] = None,
    state: Annotated[list[EntryState] | None, Query()] = None,
    origin: EntryOrigin | None = None,
    found: Found | None = None,
    changed: bool = False,
    text: Annotated[str, Query(max_length=LONGEST_NAME)] = "",
    term_id: Annotated[Id | None, Query()] = None,
) -> Page[ConceptEntry]:
    """The entries of the map, the least certain first."""
    wanted = EntryFilter(
        tuple(kind or ()), tuple(state or ()), origin, found, changed, text, term_id
    )
    entries = service().concept_map.page_of(project_id, wanted, page)
    return Page(items=_entries(entries.items), next_cursor=entries.next_cursor)


@router.get("/entries/{entry_id}", openapi_extra=_needs("read_content"))
def get_concept_entry(entry_id: Id, project_id: ProjectId) -> ConceptEntryDetails:
    """An entry with the passages that it comes from. For a term also its names and links."""
    here = service().concept_map
    entry, passages = here.entry(project_id, entry_id)
    around = here.around(project_id, entry_id) if entry.row.kind == EntryKind.TERM else []
    return ConceptEntryDetails(
        entry=_entry(entry),
        passages=_passages(project_id, passages),
        names=_entries(it for it in around if it.row.kind == EntryKind.SYNONYM),
        links=_entries(it for it in around if it.row.kind == EntryKind.LINK),
    )


@router.get("/loops", openapi_extra=_needs("read_content"))
def list_concept_loops(project_id: ProjectId) -> list[list[ConceptEntry]]:
    """Links that go round in a circle. Each one is an error, until one of its links is rejected."""
    return [_entries(loop) for loop in service().concept_map.loops(project_id)]


# Draft with a model, and find in the chunks


@router.put(
    "/settings", status_code=204, openapi_extra=_needs("build", "curation.settings_changed")
)
def save_concept_settings(body: ConceptDraftStart) -> None:
    """Keep the model and the number of passages for the next draft, without starting one."""
    service().map_runs.save_settings(body.project_id, _settings(body.settings))


@router.post(
    "/drafts",
    status_code=202,
    openapi_extra=_needs(
        "build", "curation.settings_changed", "curation.map_drafted", "curation.map_looked_up"
    ),
)
def draft_concept_map(body: ConceptDraftStart) -> CurationRun:
    """Let a model read some chunks and draft the map. What a person decided stays as it is."""
    here = service()
    if body.settings.model_id is None:
        raise no_model()
    here.map_runs.save_settings(body.project_id, _settings(body.settings))
    if not here.map_runs.plan(body.project_id).passages:
        raise InvalidError(
            "There are no chunks that a model could read.",
            next_step="Cut the documents into chunks first.",
            code="curation.no_chunks",
        )
    return run_info(here.runs.start(RunKind.MAP_DRAFT, body.project_id))


@router.post("/look", status_code=202, openapi_extra=_needs("build", "curation.map_looked_up"))
def look_for_concepts(body: CurationProject) -> CurationRun:
    """Find every entry in the chunks again. No model is asked."""
    return run_info(service().runs.start(RunKind.MAP_LOOK, body.project_id))


# Decide


DECIDED = _needs("review", "curation.map_decided")


@router.post("/decisions", openapi_extra=DECIDED)
def decide_concept_entries(body: ConceptDecision) -> ConceptDecided:
    """Confirm entries, reject them, or make them a draft again."""
    done = service().concept_map.decide(body.project_id, body.entry_ids, body.state)
    return ConceptDecided(changed=done.changed, in_loop=done.in_loop)


@router.post("/decisions/all", openapi_extra=DECIDED)
def decide_all_concept_entries(body: ConceptDecisionForAll) -> ConceptDecided:
    """One decision for everything that a filter shows, such as all terms of a file."""
    it = body.filter
    wanted = EntryFilter(
        tuple(it.kinds), tuple(it.states), it.origin, it.found, it.changed, it.text, it.term_id
    )
    done = service().concept_map.decide_all(body.project_id, wanted, body.state)
    return ConceptDecided(changed=done.changed, in_loop=done.in_loop)


# Change by hand


ADDED = _needs("review", "curation.map_entry_added")


@router.post("/terms", status_code=201, openapi_extra=ADDED)
def add_concept_term(body: NewConceptTerm) -> ConceptEntryId:
    """A term that a person adds is confirmed. A second one with the same name has another meaning."""
    here = service().concept_map
    return ConceptEntryId(id=here.add_term(body.project_id, body.text, body.definition))


@router.post("/terms/{term_id}/names", status_code=201, openapi_extra=ADDED)
def add_concept_name(term_id: Id, body: NewConceptName) -> ConceptEntryId:
    """Give a term one more name, such as an abbreviation. It counts as confirmed by a person."""
    return ConceptEntryId(id=service().concept_map.add_synonym(body.project_id, term_id, body.text))


@router.post("/links", status_code=201, openapi_extra=ADDED)
def add_concept_link(body: NewConceptLink) -> ConceptEntryId:
    """Link two terms. A link counts as confirmed by a person."""
    here = service().concept_map
    return ConceptEntryId(
        id=here.add_link(body.project_id, body.source_id, body.kind, body.target_id)
    )


@router.put(
    "/entries/{entry_id}",
    status_code=204,
    openapi_extra=_needs("review", "curation.map_entry_changed"),
)
def change_concept_entry(entry_id: Id, body: ConceptEntryChange) -> None:
    """Change a term, a name or a link, which also confirms it. What is left out of the call stays as it is."""
    service().concept_map.change(
        body.project_id,
        entry_id,
        text=body.text,
        definition=body.definition,
        link_kind=body.link_kind,
        turn=body.turn,
    )


@router.post(
    "/terms/{term_id}/merge",
    status_code=204,
    openapi_extra=_needs("review", "curation.map_terms_merged"),
)
def merge_concept_terms(term_id: Id, body: ConceptMerge) -> None:
    """Both are the same thing: this term becomes another name of the other one."""
    service().concept_map.merge(body.project_id, term_id, body.into_id)


# Files


@router.post(
    "/imports/preview",
    openapi_extra=_needs("build")
    | {"x-audit": "Changes nothing: it reads the file and stores no part of it."},
)
def preview_concept_import(body: ConceptFile) -> ConceptImportPreview:
    """Read a CSV, SKOS or OWL file and say what the app would take from it."""
    found = service().map_import.preview(body.project_id, body.name, _data(body), _columns(body))
    table = None
    if found.table is not None:
        table = ConceptTable(
            headers=list(found.table.heads),
            rows=[list(row) for row in found.table.rows[:3]],
            columns=ConceptColumns.model_validate(found.columns or Columns(), from_attributes=True),
        )
    return ConceptImportPreview(
        table=table,
        terms=found.terms,
        names=found.names,
        links=found.links,
        already_there=found.already_there,
        examples=[
            ConceptFileTerm(text=it.label, identifier=it.identifier, definition=it.definition)
            for it in found.examples
        ],
        left_out=[ConceptLeftOut(what=what, count=n) for what, n in found.left_out.items()],
        refers_to=list(found.refers_to),
    )


@router.post(
    "/imports",
    status_code=202,
    openapi_extra=_needs("build", "curation.map_imported", "curation.map_looked_up"),
)
def import_concept_map(body: ConceptFile) -> ConceptImported:
    """Take the terms of a file as drafts, with the identifiers that they have there."""
    here = service()
    here.runs.refuse_while_active(RunKind.MAP_DRAFT, body.project_id)
    here.runs.refuse_while_active(RunKind.MAP_LOOK, body.project_id)
    counts = here.map_import.save(body.project_id, body.name, _data(body), _columns(body))
    return ConceptImported(
        new=counts["new"],
        changed=counts["changed"],
        as_before=counts["as_before"],
        run=run_info(here.runs.start(RunKind.MAP_LOOK, body.project_id)),
    )


@router.get(
    "/export",
    response_class=Response,
    openapi_extra=_needs("read_content", "curation.map_exported"),
)
def export_concept_map(project_id: ProjectId, format: MapFormat, drafts: bool = False) -> Response:
    """The map as a file, with the identifiers that it came with. `drafts` adds what is not decided."""
    ending, media_type = ENDINGS[format]
    data = service().concept_map.export(project_id, format, only_confirmed=not drafts)
    name = f"concept-map-{utc_now():%Y-%m-%d}{ending}"
    return Response(
        data,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


# From rows to the wire


def _settings(chosen: ConceptDraftSettings) -> MapSettings:
    return MapSettings(model_id=chosen.model_id, passages=chosen.passages)


def _data(body: ConceptFile) -> bytes:
    try:
        return base64.b64decode(body.data, validate=True)
    except binascii.Error as error:
        raise InvalidError(
            "The file did not arrive in one piece.",
            next_step="Choose it again.",
            code="curation.map_file_not_usable",
        ) from error


def _columns(body: ConceptFile) -> Columns | None:
    return None if body.columns is None else Columns(**body.columns.model_dump())


def _entries(found: Iterable[Entry]) -> list[ConceptEntry]:
    return [_entry(it) for it in found]


def _entry(it: Entry) -> ConceptEntry:
    row = it.row
    return ConceptEntry(
        id=row.id,
        kind=EntryKind(row.kind),
        state=EntryState(row.state),
        text=row.text,
        term=_ref(it.term),
        link_kind=None if row.link_kind is None else LinkKind(row.link_kind),
        target=_ref(it.target),
        definition=row.definition,
        language=row.language,
        role=None if row.role is None else NameRole(row.role),
        identifier=row.identifier,
        origin=EntryOrigin(row.origin),
        source_name=row.source_name,
        reason=None if row.reason is None else BackToDraft(row.reason),
        confidence=row.confidence,
        found=row.found,
        asked=row.asked,
        chunks=row.places,
        same_name=it.same_name,
        decided_by=row.decided_by,
        decided_at=row.decided_at,
    )


def _ref(row: Any) -> ConceptTermRef | None:
    if row is None:
        return None
    return ConceptTermRef(id=row.id, text=row.text, state=EntryState(row.state))


def _passages(project_id: str, rows: Sequence[MapPassageRow]) -> list[ConceptPassage]:
    ids = tuple(dict.fromkeys(row.document_id for row in rows))
    wanted = DocumentFilter(project_id=project_id, document_ids=ids, states=())
    names = {it.id: it.name for it in iter_documents(registry.get(Sources), wanted)} if ids else {}
    return [
        ConceptPassage(
            chunk_id=row.chunk_id,
            document_id=row.document_id,
            document_name=names.get(row.document_id),
            quote=row.quote,
            gone=row.gone,
        )
        for row in rows
    ]
