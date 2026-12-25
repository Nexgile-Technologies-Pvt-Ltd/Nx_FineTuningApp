"""Routes for the charts about the data of a model line: long rows and lost rows."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.contracts.projects import CountedUnit, Stage
from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from . import lengths, losses
from .lengths import Answer, Count, Fate, Trouble
from .losses import CountedStep
from .service import current

router = APIRouter()

ModelId = Annotated[str, Field(min_length=1, max_length=200)]
Tokens = Annotated[int, Query(ge=0, le=2**32 - 1)]
Limit = Annotated[
    int, Query(ge=8, le=1_048_576, description="The length limit of the training, in tokens.")
]
USUAL_LIMIT = 2048
"""What a training starts with, as in `contracts/training.py`."""


class TokenQuestion(ContractModel):
    """Which dataset version, for which base model."""

    version_id: Id
    model_id: ModelId


class CountedVersion(ContractModel):
    id: Id
    name: str
    number: int
    is_draft: bool
    line_id: Id | None
    is_sample_data: bool


class CountedModel(ContractModel):
    id: str
    name: str
    context_length: int | None
    """The most tokens that the model can take. None when nobody could check it."""


class CountTrouble(ContractModel):
    code: str
    detail: str
    next_step: str


class RowFates(ContractModel):
    """What the length limit does to the rows. The training cuts a long row at its end."""

    whole: int
    answer_cut: int
    """The end of the answer is lost."""
    no_answer: int
    """The question and its document text alone fill the limit, so nothing of the answer is left."""


class LengthGroup(ContractModel):
    """The rows between two lengths. Both ends belong to it."""

    at_least: int
    at_most: int
    rows: RowFates


class RefusedRows(ContractModel):
    reason: str
    rows: int


class TokenCount(ContractModel):
    """The lengths of the rows that a training would read, and what the asked limit does to them."""

    rows_total: int
    """Training and validation rows of the version when they were counted."""
    rows_counted: int
    step: int
    """1 when every row was counted, 10 for each tenth row."""
    is_exact: bool
    """False when the training may count up to 1% fewer tokens."""
    is_current: bool
    """False when the dataset or the tokenizer has changed since."""
    counted_at: UtcDatetime
    limit: int
    longest: int
    """Tokens of the longest row. With this limit nothing is cut."""
    rows: RowFates
    """Of the counted rows, without the refused ones."""
    groups: list[LengthGroup]
    """The shortest first. The limit is always a border between two."""
    refused: list[RefusedRows]
    """Rows that the chat template of the model does not accept. The training leaves them out."""


class TokenAnswer(ContractModel):
    """What is known about the length of the rows for one base model."""

    version: CountedVersion
    model: CountedModel
    missing: CountTrouble | None
    """Set when the tokenizer is not on this computer."""
    job_id: str | None
    """The count that is waiting or running."""
    failed: CountTrouble | None
    count: TokenCount | None


class CountStarted(ContractModel):
    job_id: str


class LongRowView(ContractModel):
    """The size of one row. Its text stays on the screen of the dataset."""

    row_id: Id
    position: int
    tokens: int
    answer_starts: int
    screen_path: str


@router.get("/token-lengths")
def get_token_lengths(
    version_id: Id, model_id: ModelId, limit_tokens: Limit = USUAL_LIMIT
) -> TokenAnswer:
    """Say how long the rows of a dataset version are for a base model, and which a limit cuts."""
    return _answer(lengths.look(version_id, model_id), limit_tokens)


@router.post(
    "/token-lengths",
    status_code=202,
    openapi_extra={"x-audit": "Counts tokens in the background, and changes nothing."},
)
def count_token_lengths(body: TokenQuestion) -> CountStarted:
    """Count the tokens of each row, in the background."""
    return CountStarted(job_id=lengths.start(body.version_id, body.model_id))


@router.get("/token-lengths/rows")
def list_long_rows(
    version_id: Id,
    model_id: ModelId,
    page: PageQuery,
    at_least: Tokens = 0,
    at_most: Tokens | None = None,
    fate: Fate | None = None,
    limit_tokens: Limit = USUAL_LIMIT,
) -> Page[LongRowView]:
    """List the counted rows with this many tokens, the longest first.

    `fate` leaves only those to which the length limit does this.
    """
    cursor = page.cursor or "0"
    skip = int(cursor) if cursor.isdecimal() else 0
    found, total = lengths.rows(
        version_id,
        model_id,
        at_least=at_least,
        at_most=at_most,
        fate=fate,
        limit_tokens=limit_tokens,
        skip=skip,
        limit=page.limit,
    )
    following = skip + page.limit
    return Page(
        items=[
            LongRowView(
                row_id=one.row_id,
                position=one.position,
                tokens=one.tokens,
                answer_starts=one.answer_at,
                screen_path=f"/datasets/versions/{version_id}?row={one.row_id}",
            )
            for one in found
        ],
        next_cursor=str(following) if following < total else None,
    )


def _answer(answer: Answer, limit: int) -> TokenAnswer:
    version, model = answer.version, answer.model
    return TokenAnswer(
        version=CountedVersion(
            id=version.id,
            name=version.dataset_name,
            number=version.number,
            is_draft=version.digest is None,
            line_id=version.line_id,
            is_sample_data=version.sample_data,
        ),
        model=CountedModel(id=model.id, name=model.name, context_length=model.context_length.value),
        missing=_trouble(answer.missing),
        job_id=answer.job_id,
        failed=_trouble(answer.failed),
        count=_count(answer.count, limit),
    )


def _trouble(trouble: Trouble | None) -> CountTrouble | None:
    if trouble is None:
        return None
    return CountTrouble(code=trouble.code, detail=trouble.detail, next_step=trouble.next_step)


def _count(count: Count | None, limit: int) -> TokenCount | None:
    if count is None:
        return None
    refused = sorted(count.refused.items(), key=lambda one: -one[1])
    return TokenCount(
        rows_total=count.rows_total,
        rows_counted=len(count.lengths.tokens) + sum(count.refused.values()),
        step=count.step,
        is_exact=count.is_exact,
        is_current=count.is_current,
        counted_at=count.counted_at,
        limit=limit,
        longest=count.lengths.longest,
        rows=_fates({fate: int(count.lengths.with_fate(fate, limit).sum()) for fate in Fate}),
        groups=[
            LengthGroup(at_least=one.at_least, at_most=one.at_most, rows=_fates(one.rows))
            for one in count.lengths.groups(limit)
        ],
        refused=[RefusedRows(reason=reason, rows=rows) for reason, rows in refused],
    )


def _fates(rows: dict[Fate, int]) -> RowFates:
    return RowFates(
        whole=rows[Fate.WHOLE], answer_cut=rows[Fate.ANSWER_CUT], no_answer=rows[Fate.NO_ANSWER]
    )


# --- Lost rows --------------------------------------------------------------------------------------


class StepLossView(ContractModel):
    """Items that a step left out for one reason. An item with two reasons is counted once."""

    id: str
    reason: str
    count: int
    is_waiting: bool
    """True for items that the step has not looked at yet. They are not lost, and
    `/row-steps/items` cannot name them."""


class RowStepView(ContractModel):
    """One step. `start` is always `left` and the losses together."""

    module: str
    id: str
    stage: Stage
    title: str
    unit: CountedUnit
    start: int
    left: int
    losses: list[StepLossView]
    screen_path: str | None
    too_many: int
    """How many more items came in than came out of the step before. 0 when the numbers fit."""


class UncountedPart(ContractModel):
    """A part of the app that did not count."""

    module: str
    title: str
    reason: str


class RowStepsView(ContractModel):
    """The way from documents to approved rows."""

    steps: list[RowStepView]
    missing: list[UncountedPart]


class LostItemView(ContractModel):
    id: str
    name: str
    reasons: list[str]
    """Every reason, the one that counts first."""
    screen_path: str | None


VersionChoice = Annotated[
    Id | None, Query(description="A dataset version. Without it, all data of the line.")
]


@router.get("/lines/{line_id}/row-steps")
def get_row_steps(line_id: Id, version_id: VersionChoice = None) -> RowStepsView:
    """Say how many documents, passages and rows each step had, lost and left."""
    funnel = current().row_steps(line_id, version_id)
    return RowStepsView(
        steps=[_step(one) for one in funnel.steps],
        missing=[
            UncountedPart(module=one.module, title=one.title, reason=one.reason)
            for one in funnel.missing
        ],
    )


@router.get("/lines/{line_id}/row-steps/items")
def list_lost_items(
    line_id: Id,
    module: str,
    step_id: str,
    loss_id: str,
    page: PageQuery,
    version_id: VersionChoice = None,
) -> Page[LostItemView]:
    """List the items that one step left out for one reason."""
    wanted = losses.Wanted(module=module, step_id=step_id, loss_id=loss_id)
    found = current().lost_items(line_id, version_id, wanted, page)
    return Page(
        items=[
            LostItemView(
                id=one.id, name=one.name, reasons=list(one.reasons), screen_path=one.screen_path
            )
            for one in found.items
        ],
        next_cursor=found.next_cursor,
    )


def _step(counted: CountedStep) -> RowStepView:
    step = counted.step
    return RowStepView(
        module=counted.module,
        id=step.id,
        stage=step.stage,
        title=step.title,
        unit=step.unit,
        start=step.start,
        left=step.left,
        losses=[
            StepLossView(
                id=loss.id,
                reason=loss.reason,
                count=loss.count,
                is_waiting=loss.id == losses.NOT_YET,
            )
            for loss in step.losses
        ],
        screen_path=step.screen_path,
        too_many=counted.too_many,
    )
