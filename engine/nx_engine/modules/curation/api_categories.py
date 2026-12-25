"""Routes for categories and for sorting documents, below `/api/v1/curation`."""

from __future__ import annotations

import random
from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.sources import Sources
from nx_engine.core import registry
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from .api_shared import CurationProject, CurationRun, logs, run_info, service
from .categories import MAX_CATEGORIES, MAX_DESCRIPTION, MAX_NAME, NewCategory, read_list
from .classification import AssignmentStatus, ClassifySettings, DecidedBy, ReviewReason
from .models import AssignmentRow, CategoryRow, LabelRow
from .privacy.measure import wilson
from .runs import RunKind

router = APIRouter()

ProjectId = Annotated[str, Query(min_length=1)]

REASONS = {
    ReviewReason.NOT_ASKED: "Not sorted yet",
    ReviewReason.NO_MODEL: "No model is chosen, and no folder rule fits",
    ReviewReason.NO_CATEGORY: "No category fits",
    ReviewReason.LOW_CONFIDENCE: "The app is not sure",
    ReviewReason.ON_HOLD: "On hold because of personal data",
    ReviewReason.NO_ANSWER: "The model gave no usable answer",
    ReviewReason.NOT_READABLE: "The text cannot be read now",
    ReviewReason.CATEGORY_SPLIT: "Its category was split",
    ReviewReason.CATEGORY_REMOVED: "Its category was removed",
}


# What goes over the wire


class CategoryInput(ContractModel):
    name: str = Field(max_length=MAX_NAME * 2)
    description: str = Field(default="", max_length=MAX_DESCRIPTION * 2)
    """What belongs here, in one or two sentences. The model reads it."""


class CategoryInfo(ContractModel):
    id: Id
    name: str
    description: str
    documents: int


class FolderRuleModel(ContractModel):
    folder: str = Field(max_length=1000)
    """With `/` between the parts. Empty means every document."""
    category_id: Id


class ClassificationSettings(ContractModel):
    model_id: str | None
    """A model on this computer. `null` means that only hands and folder rules decide."""
    limit: float = Field(ge=0, le=1)
    """Answers with less confidence than this go to the review list."""


class ReviewCount(ContractModel):
    reason: ReviewReason
    title: str
    documents: int


class CategoryHint(ContractModel):
    """Something about the list that a person should look at."""

    kind: str
    """`empty` or `nearly_all`."""
    category_id: Id
    documents: int
    share: float


class CategoryOverview(ContractModel):
    categories: list[CategoryInfo]
    folder_rules: list[FolderRuleModel]
    settings: ClassificationSettings
    assigned: int
    review: list[ReviewCount]
    decided_by: dict[DecidedBy, int]
    hints: list[CategoryHint]
    run: CurationRun | None
    suggestion_run: CurationRun | None


class NewCategories(ContractModel):
    project_id: str = Field(min_length=1)
    categories: list[CategoryInput] = Field(min_length=1, max_length=MAX_CATEGORIES)


class CategoryImport(ContractModel):
    project_id: str = Field(min_length=1)
    text: str = Field(max_length=200_000)
    """One category in each line: `Name`, or `Name: what belongs here`."""


class CategoryMerge(ContractModel):
    from_ids: list[Id] = Field(min_length=1, max_length=MAX_CATEGORIES)


class CategorySplit(ContractModel):
    into: list[CategoryInput] = Field(min_length=2, max_length=20)


class FolderRulesChange(ContractModel):
    project_id: str = Field(min_length=1)
    rules: list[FolderRuleModel] = Field(max_length=1000)


class ClassificationSettingsChange(ContractModel):
    project_id: str = Field(min_length=1)
    settings: ClassificationSettings


class ClassificationModel(ContractModel):
    """A model that can sort documents without sending them anywhere."""

    id: str
    name: str
    allowed: bool
    reason: str
    next_step: str


class CategorySuggestions(ContractModel):
    from_folders: list[CategoryInput]
    from_model: list[CategoryInput]


class CategoryChoice(ContractModel):
    category_id: Id
    name: str
    confidence: float | None


class Assignment(ContractModel):
    document_id: Id
    document_name: str
    folder: str
    status: AssignmentStatus
    category_id: Id | None
    category_name: str | None
    decided_by: DecidedBy | None
    review_reason: ReviewReason | None
    review_reason_title: str | None
    first: CategoryChoice | None
    """What the model said. It stays here when a person decides something else."""
    second: CategoryChoice | None
    reason: str | None
    model_id: str | None
    updated_at: UtcDatetime


class AssignmentDetails(ContractModel):
    assignment: Assignment
    evidence: str | None
    """The passage that decided it, redacted."""


class AssignmentsChange(ContractModel):
    project_id: str = Field(min_length=1)
    document_ids: list[Id] = Field(min_length=1, max_length=1000)
    category_id: Id | None
    """`null` takes a decision back. The answer of the model then counts again."""


class AssignmentsChanged(ContractModel):
    documents: int


class DocumentPreview(ContractModel):
    """The redacted beginning of a document."""

    document_id: Id
    name: str
    text: str
    is_whole: bool


class NewLabels(ContractModel):
    project_id: str = Field(min_length=1)
    count: int = Field(default=20, ge=1, le=200)


class CategoryLabel(ContractModel):
    """A document that a person sorts without seeing the answer of the app."""

    id: Id
    document_id: Id
    document_name: str
    category_id: Id | None
    labelled_at: UtcDatetime | None


class CategoryLabelChange(ContractModel):
    category_id: Id


class HitRate(ContractModel):
    """How often the app was right. The interval is wide when the sample is small."""

    right: int
    total: int
    share: float | None
    """`null` means "not measured"."""
    low: float | None
    high: float | None


class CategoryHitRate(ContractModel):
    category_id: Id
    name: str
    belongs_here: HitRate
    """Of the documents that a person put here, those that the app put here too."""
    app_said_so: HitRate
    """Of the documents that the app put here, those that a person put here too."""


class CategoryQualityReport(ContractModel):
    labelled: int
    without_answer: int
    """Labelled documents that the model was not asked about yet."""
    all: HitRate
    above_limit: HitRate
    """Only answers that reach the limit, so that no person looks at them."""
    categories: list[CategoryHitRate]


# The list of categories


@router.get("/categories")
def get_categories(project_id: ProjectId) -> CategoryOverview:
    """The categories of a project, and where its documents are."""
    here = service()
    overview = here.classification.overview(project_id)
    chosen = here.classification.settings(project_id)
    run = here.runs.latest(RunKind.CLASSIFY, project_id)
    suggestion_run = here.runs.latest(RunKind.SUGGEST, project_id)
    return CategoryOverview(
        categories=[
            _category(row, overview.by_category.get(row.id, 0))
            for row in here.categories.active(project_id)
        ],
        folder_rules=[
            FolderRuleModel(folder=rule.folder, category_id=rule.category_id)
            for rule in here.categories.folder_rules(project_id)
        ],
        settings=ClassificationSettings(model_id=chosen.model_id, limit=chosen.limit),
        assigned=sum(overview.by_category.values()),
        review=[
            ReviewCount(reason=reason, title=title, documents=overview.review[reason])
            for reason, title in REASONS.items()
            if overview.review.get(reason)
        ],
        decided_by={DecidedBy(name): count for name, count in overview.decided_by.items()},
        hints=[
            CategoryHint(
                kind=hint.kind,
                category_id=hint.category_id,
                documents=hint.documents,
                share=hint.share,
            )
            for hint in overview.hints
        ],
        run=None if run is None else run_info(run),
        suggestion_run=None if suggestion_run is None else run_info(suggestion_run),
    )


@router.post("/categories", status_code=201, openapi_extra=logs("curation.categories_added"))
def add_categories(body: NewCategories) -> list[CategoryInfo]:
    """Add categories. Names that are there already are left as they are."""
    return _add(body.project_id, [NewCategory(c.name, c.description) for c in body.categories])


@router.post("/categories/import", status_code=201, openapi_extra=logs("curation.categories_added"))
def import_categories(body: CategoryImport) -> list[CategoryInfo]:
    """Add the categories of a pasted list or of a text file."""
    return _add(body.project_id, read_list(body.text))


@router.patch("/categories/{category_id}", openapi_extra=logs("curation.category_changed"))
def change_category(category_id: Id, body: CategoryInput) -> CategoryInfo:
    """Rename or describe a category. Its documents stay in it."""
    row = service().categories.change(category_id, body.name, body.description)
    return _category(row, _documents_in(row))


@router.delete(
    "/categories/{category_id}", status_code=204, openapi_extra=logs("curation.category_removed")
)
def remove_category(category_id: Id) -> None:
    """Remove a category. Its documents go to the review list."""
    service().categories.remove(category_id)


@router.post("/categories/{category_id}/merge", openapi_extra=logs("curation.categories_merged"))
def merge_categories(category_id: Id, body: CategoryMerge) -> CategoryInfo:
    """Move everything from other categories into this one, and remove those."""
    row = service().categories.merge(body.from_ids, category_id)
    return _category(row, _documents_in(row))


@router.post(
    "/categories/{category_id}/split",
    status_code=201,
    openapi_extra=logs("curation.category_split"),
)
def split_category(category_id: Id, body: CategorySplit) -> list[CategoryInfo]:
    """Replace a category by several. Its documents have to be sorted again."""
    into = [NewCategory(item.name, item.description) for item in body.into]
    return [_category(row, 0) for row in service().categories.split(category_id, into)]


@router.put("/categories/folder-rules", openapi_extra=logs("curation.folder_rules_changed"))
def change_folder_rules(body: FolderRulesChange) -> list[FolderRuleModel]:
    """Replace all folder rules. They work from the next run on, and need no model."""
    categories = service().categories
    categories.set_folder_rules(
        body.project_id, [(rule.folder, rule.category_id) for rule in body.rules]
    )
    return [
        FolderRuleModel(folder=rule.folder, category_id=rule.category_id)
        for rule in categories.folder_rules(body.project_id)
    ]


@router.get("/categories/suggestions")
def get_suggestions(project_id: ProjectId) -> CategorySuggestions:
    """Categories to start from: the top folders, and what the model suggested last."""
    here = service()
    return CategorySuggestions(
        from_folders=[
            CategoryInput(name=item.name, description=item.description)
            for item in here.categories.suggest_from_folders(project_id)
        ],
        from_model=[
            CategoryInput(name=item.name, description=item.description)
            for item in here.classification.suggestions(project_id)
        ],
    )


@router.post(
    "/categories/suggestions", status_code=202, openapi_extra=logs("curation.settings_changed")
)
def start_suggestions(body: CurationProject) -> CurationRun:
    """Ask the model for categories, from a sample of the documents."""
    return run_info(service().runs.start(RunKind.SUGGEST, body.project_id))


# Sort documents


@router.get("/classification/models")
def list_models(project_id: ProjectId) -> list[ClassificationModel]:
    """Models on this computer that can sort documents, with the licence check."""
    return [
        ClassificationModel(
            id=choice.model.id,
            name=choice.model.name,
            allowed=choice.allowed,
            reason=choice.reason,
            next_step=choice.next_step,
        )
        for choice in service().classification.models(project_id)
    ]


@router.put("/classification/settings", openapi_extra=logs("curation.settings_changed"))
def change_classification_settings(body: ClassificationSettingsChange) -> ClassificationSettings:
    """Choose the model and the limit. A new limit applies at once to answers that exist."""
    saved = service().classification.save_settings(
        body.project_id, ClassifySettings(body.settings.model_id, body.settings.limit)
    )
    return ClassificationSettings(model_id=saved.model_id, limit=saved.limit)


@router.post(
    "/classification/runs", status_code=202, openapi_extra=logs("curation.documents_classified")
)
def start_classification(body: CurationProject) -> CurationRun:
    """Sort every document that no person has sorted."""
    return run_info(service().runs.start(RunKind.CLASSIFY, body.project_id))


@router.get("/assignments")
def list_assignments(
    project_id: ProjectId,
    page: PageQuery,
    status: AssignmentStatus | None = None,
    category_id: Id | None = None,
    reason: ReviewReason | None = None,
) -> Page[Assignment]:
    """Documents with their category, or with the reason why they wait."""
    here = service()
    found = here.classification.documents(
        project_id, page, status=status, category_id=category_id, reason=reason
    )
    names = here.categories.names(project_id)
    return Page(
        items=[_assignment(row, names) for row in found.items], next_cursor=found.next_cursor
    )


@router.post(
    "/assignments",
    openapi_extra=logs("curation.documents_assigned", "curation.assignments_taken_back"),
)
def assign_documents(body: AssignmentsChange) -> AssignmentsChanged:
    """Put documents into a category by hand. Later runs never change that."""
    count = service().classification.assign(body.project_id, body.document_ids, body.category_id)
    return AssignmentsChanged(documents=count)


@router.get("/assignments/{document_id}")
def get_assignment(document_id: Id) -> AssignmentDetails:
    """One document, with the passage that decided its category."""
    here = service()
    row = here.classification.get(document_id)
    return AssignmentDetails(
        assignment=_assignment(row, here.categories.names(row.project_id)),
        evidence=here.evidence(row),
    )


@router.get("/documents/{document_id}/preview")
def preview_document(document_id: Id) -> DocumentPreview:
    """The beginning of a document, as later steps see it."""
    clean, text = service().preview(document_id)
    return DocumentPreview(
        document_id=document_id, name=clean.name, text=text, is_whole=len(text) == len(clean.text)
    )


# How often is the app right?


@router.get("/labels")
def list_labels(project_id: ProjectId, page: PageQuery) -> Page[CategoryLabel]:
    """The labelled sample. It does not show what the app said."""
    found = service().classification.labels(project_id, page)
    return Page(items=[_label(row) for row in found.items], next_cursor=found.next_cursor)


@router.post("/labels", status_code=201, openapi_extra=logs("curation.labels_drawn"))
def draw_labels(body: NewLabels) -> list[CategoryLabel]:
    """Choose documents by chance, for a person to sort."""
    rows = service().classification.draw_labels(body.project_id, body.count, random.Random())
    return [_label(row) for row in rows]


@router.put("/labels/{label_id}", openapi_extra=logs("curation.documents_assigned"))
def set_label(label_id: Id, body: CategoryLabelChange) -> CategoryLabel:
    """Say where a document of the sample belongs. It is also put there."""
    return _label(service().classification.label(label_id, body.category_id))


@router.get("/labels/quality")
def get_quality(project_id: ProjectId) -> CategoryQualityReport:
    """How often the app was right on the labelled sample, for each category."""
    here = service()
    quality = here.classification.quality(project_id)
    names = here.categories.names(project_id)
    return CategoryQualityReport(
        labelled=quality.labelled,
        without_answer=quality.without_answer,
        all=_rate(quality.right, quality.labelled - quality.without_answer),
        above_limit=_rate(quality.sure_right, quality.sure),
        categories=[
            CategoryHitRate(
                category_id=row.category_id,
                name=names.get(row.category_id, ""),
                belongs_here=_rate(row.labelled_right, row.labelled),
                app_said_so=_rate(row.answered_right, row.answered),
            )
            for row in quality.categories
        ],
    )


# From rows to the wire


def _add(project_id: str, new: list[NewCategory]) -> list[CategoryInfo]:
    return [_category(row, 0) for row in service().categories.add(project_id, new)]


def _category(row: CategoryRow, documents: int) -> CategoryInfo:
    return CategoryInfo(id=row.id, name=row.name, description=row.description, documents=documents)


def _documents_in(row: CategoryRow) -> int:
    return service().classification.overview(row.project_id).by_category.get(row.id, 0)


def _choice(
    category_id: str | None, confidence: float | None, names: dict[str, str]
) -> CategoryChoice | None:
    if category_id is None:
        return None
    return CategoryChoice(
        category_id=category_id, name=names.get(category_id, ""), confidence=confidence
    )


def _assignment(row: AssignmentRow, names: dict[str, str]) -> Assignment:
    document = registry.get(Sources).get_document(row.document_id)
    reason = None if row.review_reason is None else ReviewReason(row.review_reason)
    return Assignment(
        document_id=row.document_id,
        document_name=document.name,
        folder=document.folder,
        status=AssignmentStatus(row.status),
        category_id=row.category_id,
        category_name=names.get(row.category_id) if row.category_id else None,
        decided_by=None if row.decided_by is None else DecidedBy(row.decided_by),
        review_reason=reason,
        review_reason_title=None if reason is None else REASONS[reason],
        first=_choice(row.first_category_id, row.confidence, names),
        second=_choice(row.second_category_id, row.second_confidence, names),
        reason=row.reason,
        model_id=row.model_id,
        updated_at=row.updated_at,
    )


def _label(row: LabelRow) -> CategoryLabel:
    return CategoryLabel(
        id=row.id,
        document_id=row.document_id,
        document_name=registry.get(Sources).get_document(row.document_id).name,
        category_id=row.category_id,
        labelled_at=row.labelled_at,
    )


def _rate(right: int, total: int) -> HitRate:
    if total == 0:
        return HitRate(right=0, total=0, share=None, low=None, high=None)
    low, high = wilson(right, total)
    return HitRate(right=right, total=total, share=right / total, low=low, high=high)
