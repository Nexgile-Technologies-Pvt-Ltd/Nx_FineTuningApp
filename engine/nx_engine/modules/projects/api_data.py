"""Routes for the charts about the data of a model line: long rows and lost rows."""

from __future__ import annotations

from typing import Annotated

import numpy as np
from fastapi import APIRouter, Query
from pydantic import Field

from nx_engine.core.types import ContractModel, Id, Page, UtcDatetime
from nx_engine.core.web import PageQuery

from . import lengths
from .lengths import Answer, Count, Trouble

router = APIRouter()

ModelId = Annotated[str, Field(min_length=1, max_length=200)]
Tokens = Annotated[int, Query(ge=0, le=2**32 - 1)]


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


class LengthGroups(ContractModel):
    """How many rows have which length. Both lists have the same order, the shortest first."""

    tokens: list[int]
    rows: list[int]


class RefusedRows(ContractModel):
    reason: str
    rows: int


class TokenCount(ContractModel):
    """The lengths of the rows that a training would read. They hold for every length limit."""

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
    lengths: LengthGroups
    """Tokens of whole rows. A row is cut when it has more tokens than the limit."""
    answer_starts: LengthGroups
    """Tokens before the answer. With so many or fewer allowed, nothing of the answer is left."""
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
    category: str | None
    screen_path: str


@router.get("/token-lengths")
def get_token_lengths(version_id: Id, model_id: ModelId) -> TokenAnswer:
    """Say how long the rows of a dataset version are for a base model."""
    return _answer(lengths.look(version_id, model_id))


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
    answer_from: Tokens = 0,
) -> Page[LongRowView]:
    """List the counted rows with this many tokens, the longest first."""
    cursor = page.cursor or "0"
    skip = int(cursor) if cursor.isdecimal() else 0
    found, total = lengths.rows(
        version_id,
        model_id,
        at_least=at_least,
        at_most=at_most,
        answer_from=answer_from,
        skip=skip,
        limit=page.limit,
    )
    following = skip + page.limit
    return Page(
        items=[
            LongRowView(
                row_id=one.row.row_id,
                position=one.row.position,
                tokens=one.tokens,
                answer_starts=one.answer_at,
                category=one.row.category,
                screen_path=f"/datasets/versions/{version_id}?row={one.row.row_id}",
            )
            for one in found
        ],
        next_cursor=str(following) if following < total else None,
    )


def _answer(answer: Answer) -> TokenAnswer:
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
        count=_count(answer.count),
    )


def _trouble(trouble: Trouble | None) -> CountTrouble | None:
    if trouble is None:
        return None
    return CountTrouble(code=trouble.code, detail=trouble.detail, next_step=trouble.next_step)


def _count(count: Count | None) -> TokenCount | None:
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
        lengths=_groups(count.lengths.tokens),
        answer_starts=_groups(count.lengths.answer_at),
        refused=[RefusedRows(reason=reason, rows=rows) for reason, rows in refused],
    )


def _groups(values: np.ndarray[tuple[int, ...], np.dtype[np.uint32]]) -> LengthGroups:
    tokens, rows = np.unique(values, return_counts=True)
    return LengthGroups(tokens=tokens.tolist(), rows=rows.tolist())
