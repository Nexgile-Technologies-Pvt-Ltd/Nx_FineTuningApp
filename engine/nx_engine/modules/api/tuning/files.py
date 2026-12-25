"""The files that a script sends for tuning."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator, Sequence
from datetime import timedelta
from typing import BinaryIO, Final

import sqlalchemy as sa

from nx_engine.contracts.security import Security, UnderHoldError
from nx_engine.core import artifacts, db, registry
from nx_engine.core.errors import ConflictError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from ..models import TuningFileRow, TuningJobRow
from .files_format import LONGEST_LINE, LineError, check
from .lines import line_of
from .wire import NotHereError, RefusedOrderError

KIND: Final = "datasets"
USER: Final = "tuning_file"
LONGEST_NAME: Final = 200
KEPT: Final = timedelta(days=30)
"""(proposed) A file is a second copy of the rows of a dataset, so it does not stay for ever."""
SHORTEST, LONGEST = timedelta(hours=1), timedelta(days=30)
"""What `expires_after` can be, as at OpenAI."""


class FileUsedError(ConflictError):
    code = "api.tuning_file_in_use"

    def __init__(self, job_id: str) -> None:
        super().__init__(
            f"The tuning job {job_id} still needs this file.",
            next_step="Wait until it has ended, or cancel it.",
        )


def add(line_id: str, name: str, content: BinaryIO, keep: timedelta = KEPT) -> TuningFileRow:
    """Keep a file whose every line can be used. Raises `RefusedOrderError` with the number of the first other one."""
    line = line_of(line_id)
    name = "".join(it for it in name if it.isprintable())[-LONGEST_NAME:] or "file.jsonl"
    # What nobody uses is cleaned up by itself, so a file that is refused does not stay.
    digest = artifacts.put(content, KIND, project_id=line.project_id)
    with artifacts.open(digest, project_id=line.project_id) as stored:
        try:
            found = check(_lines(stored))
        except LineError as error:
            raise RefusedOrderError(
                "file",
                str(error),
                "Correct it, and send the file again. The guide “Tuning jobs of OpenAI” shows both formats.",
                "invalid_file_format",
            ) from None
    row = TuningFileRow(
        id=f"file-{new_id()}",
        project_id=line.project_id,
        line_id=line_id,
        name=name,
        digest=digest,
        size_bytes=artifacts.get(digest, project_id=line.project_id).size,
        content=found.content,
        rows=found.rows,
        created_at=(now := utc_now()),
        ends_at=now + keep,
    )
    label = f"{name}, sent for a tuning job"
    artifacts.use(digest, USER, row.id, label=label, file_name=name, project_id=line.project_id)
    with db.session() as session:
        session.add(row)
        _note("api.tuning_file_added", row, session)
    return row


def _lines(file: BinaryIO) -> Iterator[bytes]:
    """All lines but the empty ones at the end. No line is read further than it may be long."""
    empty: list[bytes] = []
    while line := file.readline(LONGEST_LINE + 1):
        if line.strip():
            yield from empty
            empty.clear()
            yield line
        elif len(empty) < 2:
            empty.append(line)


def find(line_id: str, file_id: str) -> TuningFileRow:
    with db.read_session() as session:
        row = session.get(TuningFileRow, file_id)
    if row is None or row.line_id != line_id:
        raise NotHereError("file")
    return row


def listed(
    line_id: str, *, after: str | None, limit: int, newest_first: bool
) -> tuple[Sequence[TuningFileRow], bool]:
    """One page, and whether there are more."""
    query = sa.select(TuningFileRow).where(TuningFileRow.line_id == line_id)
    if after:
        query = query.where(TuningFileRow.id < after if newest_first else TuningFileRow.id > after)
    query = query.order_by(TuningFileRow.id.desc() if newest_first else TuningFileRow.id)
    with db.read_session() as session:
        rows = session.scalars(query.limit(limit + 1)).all()
    return rows[:limit], len(rows) > limit


def content_of(row: TuningFileRow) -> BinaryIO:
    return artifacts.open(row.digest, project_id=row.project_id)


def remove(line_id: str, file_id: str) -> None:
    """Datasets that were made from it stay. They have their own rows."""
    row = find(line_id, file_id)
    with db.session() as session:
        open_jobs = session.scalars(
            sa.select(TuningJobRow).where(
                TuningJobRow.line_id == line_id, TuningJobRow.ended_at.is_(None)
            )
        )
        for job in open_jobs:
            if file_id in (job.asked["training_file"], job.asked.get("validation_file")):
                raise FileUsedError(job.id)
        session.execute(sa.delete(TuningFileRow).where(TuningFileRow.id == file_id))
        _note("api.tuning_file_deleted", row, session)
    artifacts.release(USER, file_id)


def remove_old() -> None:
    """Every hour. A file that an open job needs stays, and so does one that a legal hold protects."""
    with db.read_session() as session:
        old = session.scalars(
            sa.select(TuningFileRow).where(TuningFileRow.ends_at < utc_now())
        ).all()
    for row in old:
        with contextlib.suppress(FileUsedError, UnderHoldError, NotHereError):
            remove(row.line_id, row.id)


def _note(action: str, row: TuningFileRow, session: sa.orm.Session) -> None:
    registry.get(Security).audit.record(
        action,
        USER,
        row.id,
        {
            "name": row.name,
            "digest": row.digest,
            "rows": row.rows,
            "bytes": row.size_bytes,
            "line_id": row.line_id,
        },
        project_id=row.project_id,
        session=session,
    )
