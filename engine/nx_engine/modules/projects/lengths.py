"""Counts how long the rows of a dataset are for one base model, and keeps the result (VIS-5).

The count does not depend on the length limit, so that a screen can move the limit freely.
"""

from __future__ import annotations

import hashlib
import json
import zlib
from array import array
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from itertools import islice
from pathlib import Path
from typing import Any, Self
from uuid import UUID

import numpy as np
from sqlalchemy import delete, select

from nx_engine.contracts.catalogue import (
    Catalogue,
    LocalModel,
    ModelEntry,
    ModelNotOnThisComputerError,
)
from nx_engine.contracts.datasets import DatasetRow, Datasets, DatasetVersion, Split
from nx_engine.contracts.projects import ProjectsError
from nx_engine.core import db, jobs, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import PageRequest, utc_now

from .chat import FILES, ChatTokenizer, Refused
from .models import TokenCountRow

KIND = "projects.count_tokens"

MOST = 100_000
"""Count no more rows than this. A larger dataset is counted from an even sample."""

KEPT = 200
"""Results. The oldest ones go first."""

TRAINED_ON = (Split.TRAIN, Split.VALIDATION)
"""The training cuts the rows of these two parts. Test rows are never cut."""


class NothingCountedError(ProjectsError):
    code = "projects.tokens_not_counted"
    status = 409
    next_step = "Count the tokens first."


type Numbers = np.ndarray[Any, np.dtype[np.uint32]]
type Ids = np.ndarray[Any, np.dtype[np.void]]
type Mask = np.ndarray[Any, np.dtype[np.bool_]]


class Fate(StrEnum):
    """What a length limit does to a row. The training cuts a long row at its end."""

    WHOLE = "whole"
    ANSWER_CUT = "answer_cut"
    """The end of the answer is lost. The model learns an answer that stops too early."""
    NO_ANSWER = "no_answer"
    """The question and its document text alone fill the limit. The training leaves the row out."""


@dataclass(frozen=True, slots=True)
class Group:
    """The rows between two lengths. Both ends belong to it."""

    at_least: int
    at_most: int
    rows: dict[Fate, int]


@dataclass(frozen=True, slots=True)
class Lengths:
    """One number for each counted row, in the order of the dataset."""

    positions: Numbers
    tokens: Numbers
    answer_at: Numbers
    row_ids: Ids
    """The 16 bytes of each ID, so that a list of long rows need not read the dataset."""

    @property
    def longest(self) -> int:
        return int(self.tokens.max(initial=0))

    def with_fate(self, fate: Fate, limit: int) -> Mask:
        if fate is Fate.WHOLE:
            return self.tokens <= limit
        if fate is Fate.NO_ANSWER:
            return self.answer_at >= limit
        return (self.tokens > limit) & (self.answer_at < limit)

    def groups(self, limit: int) -> list[Group]:
        """At most 24 groups of nearly the same width. The limit is always a border between two.

        The last group takes the few rows that are far longer than all others.
        """
        if len(self.tokens) == 0:
            return []
        borders = _borders(limit, self.longest, float(np.quantile(self.tokens, 0.995)))
        where = np.searchsorted(borders, self.tokens, side="left")
        counts = {
            fate: np.bincount(where[self.with_fate(fate, limit)], minlength=len(borders))
            for fate in Fate
        }
        return [
            Group(
                at_least=borders[at - 1] + 1 if at else 1,
                at_most=border,
                rows={fate: int(count[at]) for fate, count in counts.items()},
            )
            for at, border in enumerate(borders)
        ]

    def pack(self) -> bytes:
        numbers = np.stack([self.positions, self.tokens, self.answer_at]).astype("<u4")
        return zlib.compress(numbers.tobytes() + self.row_ids.tobytes())

    @classmethod
    def unpack(cls, packed: bytes) -> Self:
        content = zlib.decompress(packed)
        rows = len(content) // 28
        numbers = np.frombuffer(content, dtype="<u4", count=3 * rows).reshape(3, rows)
        return cls(
            positions=numbers[0],
            tokens=numbers[1],
            answer_at=numbers[2],
            row_ids=np.frombuffer(content, dtype="V16", offset=12 * rows),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Count:
    """A finished count."""

    rows_total: int
    step: int
    is_exact: bool
    is_current: bool
    """False when the dataset or the tokenizer has changed since."""
    refused: dict[str, int]
    lengths: Lengths
    counted_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class Trouble:
    """Why there is no count, or no new one."""

    code: str
    detail: str
    next_step: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Answer:
    version: DatasetVersion
    model: ModelEntry
    missing: Trouble | None
    """Set when the tokenizer of the model is not on this computer."""
    job_id: str | None
    """The count that is waiting or running now."""
    failed: Trouble | None
    """Why the last count did not finish."""
    count: Count | None


@dataclass(frozen=True, slots=True, kw_only=True)
class LongRow:
    row_id: str
    position: int
    tokens: int
    answer_at: int


def _borders(limit: int, longest: int, usual: float) -> list[int]:
    """The upper ends of the groups."""
    if limit <= 2 * longest:
        top = max(usual, limit)
        wanted = max(1, round(limit * 16 / top))
        near = range(max(1, wanted * 2 // 3), wanted * 4 // 3 + 1)
        # Groups of the same whole width are easier to read, when the limit allows them.
        parts = min(near, key=lambda n: (limit % n > 0, abs(n - wanted), -n))
        borders = [limit * at // parts for at in range(1, 24)]
    else:  # The limit is so far away that it would squeeze all rows into the first group.
        width = 2 ** (int(usual) // 16).bit_length()
        top = usual
        borders = [width * at for at in range(1, 24)]
    kept = [border for border in borders if border > 0]
    enough = next((at for at, border in enumerate(kept) if border >= top), len(kept) - 1)
    kept = sorted(set(kept[: enough + 1]))
    return [*kept, longest] if longest > kept[-1] else kept


def look(version_id: str, model_id: str) -> Answer:
    """What is known about this dataset version and this base model."""
    version = registry.get(Datasets).get_version(version_id)
    catalogue = registry.get(Catalogue)
    model = catalogue.get_model(model_id)
    files: LocalModel | None = None
    missing = None
    try:
        files = catalogue.local_files(model_id)
    except ModelNotOnThisComputerError as error:
        missing = _trouble(error)
    job = _last_job(version_id, model_id)
    count = None
    with db.read_session() as session:
        row = session.scalar(_query(version_id, model_id))
        if row is not None:
            count = Count(
                rows_total=row.rows_total,
                step=row.step,
                is_exact=row.is_exact,
                is_current=row.version_digest == version.digest
                and row.rows_total == _rows_of(version)
                and (files is None or row.tokenizer_digest == _digest(files)),
                refused=dict(row.refused),
                lengths=Lengths.unpack(row.lengths),
                counted_at=row.counted_at,
            )
    failed = None
    if (
        job is not None
        and job.state is jobs.JobState.FAILED
        and (count is None or (job.finished_at or job.changed_at) > count.counted_at)
    ):
        failed = Trouble(
            code=job.code or "core.job_failed",
            detail=job.reason or "The count has stopped.",
            next_step=job.next_step or "Count again.",
        )
    return Answer(
        version=version,
        model=model,
        missing=missing,
        job_id=job.id if job is not None and job.state in jobs.ACTIVE else None,
        failed=failed,
        count=count,
    )


def start(version_id: str, model_id: str) -> str:
    """Count in the background, and return the ID of the job. A count that runs already goes on."""
    answer = look(version_id, model_id)
    if answer.job_id is not None:
        return answer.job_id
    if answer.missing is not None:
        raise ModelNotOnThisComputerError(answer.model.name)
    version = answer.version
    return jobs.submit(
        KIND,
        {"version_id": version_id, "model_id": model_id},
        version.project_id,
        title=f"Count tokens of {version.dataset_name}, version {version.number}",
        screen_path=f"/projects/lines/{version.line_id}?project={version.project_id}&view=data"
        f"&version={version_id}&model={model_id}"
        if version.line_id
        else None,
    )


def rows(
    version_id: str,
    model_id: str,
    *,
    at_least: int = 0,
    at_most: int | None = None,
    fate: Fate | None = None,
    limit_tokens: int = 0,
    skip: int = 0,
    limit: int = 50,
) -> tuple[list[LongRow], int]:
    """The rows with this many tokens, the longest first, and how many there are in all.

    `fate` leaves only those to which a limit of `limit_tokens` does this.
    """
    with db.read_session() as session:
        packed = session.scalar(_query(version_id, model_id, TokenCountRow.lengths))
    if packed is None:
        raise NothingCountedError("The tokens of this dataset were not counted for this model yet.")
    lengths = Lengths.unpack(packed)
    wanted = lengths.tokens >= at_least
    if fate is not None:
        wanted &= lengths.with_fate(fate, limit_tokens)
    if at_most is not None:
        wanted &= lengths.tokens <= at_most
    found = np.flatnonzero(wanted)
    found = found[np.argsort(-lengths.tokens[found].astype(np.int64), kind="stable")]
    return [
        LongRow(
            row_id=str(UUID(bytes=lengths.row_ids[at].tobytes())),
            position=int(lengths.positions[at]),
            tokens=int(lengths.tokens[at]),
            answer_at=int(lengths.answer_at[at]),
        )
        for at in found[skip : skip + limit]
    ], len(found)


# --- The job ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Plan:
    folder: Path
    tokenizer_digest: str
    version_digest: str | None
    rows_total: int
    step: int


@jobs.handler(KIND, title="Count the tokens of a dataset", retries=1)
def count_tokens(job: jobs.Running, payload: dict[str, Any]) -> None:
    version_id, model_id = str(payload["version_id"]), str(payload["model_id"])
    plan = job.in_engine(_plan, version_id, model_id)
    expected = -(-plan.rows_total // plan.step)
    job.progress(0, expected)
    tokenizer = ChatTokenizer(plan.folder)
    positions, tokens, answer_at = array("I"), array("I"), array("I")
    row_ids = bytearray()
    refused: Counter[str] = Counter()
    measured = tokenizer.measure(job.in_engine(_rows, version_id, plan.step))
    for number, (row, length) in enumerate(measured, 1):
        if isinstance(length, Refused):
            refused[length.reason] += 1
        else:
            positions.append(row.position)
            tokens.append(length.tokens)
            answer_at.append(length.answer_at)
            row_ids += UUID(row.row_id).bytes
        if number % 500 == 0:
            job.progress(number, expected)
    lengths = Lengths(
        positions=np.array(positions, dtype=np.uint32),
        tokens=np.array(tokens, dtype=np.uint32),
        answer_at=np.array(answer_at, dtype=np.uint32),
        row_ids=np.frombuffer(row_ids, dtype="V16"),
    )
    job.in_engine(
        _save, version_id, model_id, plan, tokenizer.is_exact, dict(refused), lengths.pack()
    )


def _plan(version_id: str, model_id: str) -> _Plan:
    version = registry.get(Datasets).get_version(version_id)
    files = registry.get(Catalogue).local_files(model_id)
    total = _rows_of(version)
    return _Plan(
        folder=files.folder,
        tokenizer_digest=_digest(files),
        version_digest=version.digest,
        rows_total=total,
        step=max(1, -(-total // MOST)),
    )


def _rows(version_id: str, step: int) -> Iterator[DatasetRow]:
    datasets = registry.get(Datasets)
    for split in TRAINED_ON:
        for row in islice(datasets.iter_rows(version_id, split=split), 0, None, step):
            # The trail of a row plays no part here, and there can be many of them.
            yield replace(row, citations=(), teacher=None)


def _save(
    version_id: str,
    model_id: str,
    plan: _Plan,
    is_exact: bool,
    refused: dict[str, int],
    lengths: bytes,
) -> None:
    with db.session() as session:
        session.execute(delete(TokenCountRow).where(*_same(version_id, model_id)))
        session.add(
            TokenCountRow(
                id=new_id(),
                version_id=version_id,
                model_id=model_id,
                version_digest=plan.version_digest,
                tokenizer_digest=plan.tokenizer_digest,
                rows_total=plan.rows_total,
                step=plan.step,
                is_exact=is_exact,
                refused=refused,
                lengths=lengths,
                counted_at=utc_now(),
            )
        )
        session.flush()
        old = select(TokenCountRow.id).order_by(TokenCountRow.id.desc()).offset(KEPT)
        session.execute(
            delete(TokenCountRow).where(TokenCountRow.id.in_(session.scalars(old).all()))
        )


# --- Small parts ------------------------------------------------------------------------------------


def _same(version_id: str, model_id: str) -> tuple[Any, Any]:
    return TokenCountRow.version_id == version_id, TokenCountRow.model_id == model_id


def _query(version_id: str, model_id: str, what: Any = TokenCountRow) -> Any:
    return select(what).where(*_same(version_id, model_id))


def _rows_of(version: DatasetVersion) -> int:
    return sum(version.rows_by_split.get(split, 0) for split in TRAINED_ON)


def _digest(files: LocalModel) -> str:
    """Changes when the tokenizer or the chat template changes, and not with the weights."""
    parts = {name: files.files[name] for name in FILES if name in files.files}
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _last_job(version_id: str, model_id: str) -> jobs.Job | None:
    wanted = {"version_id": version_id, "model_id": model_id}
    newest: Sequence[jobs.Job] = jobs.find(PageRequest(limit=200), kind=KIND).items
    return next((job for job in newest if job.payload == wanted), None)


def _trouble(error: ModelNotOnThisComputerError) -> Trouble:
    return Trouble(code=error.code, detail=str(error), next_step=error.next_step)
