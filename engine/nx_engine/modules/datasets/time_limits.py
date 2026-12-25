"""What `datasets` deletes when the time of a version is over (ADM-10).

`security` knows the time limits and the legal holds, and writes the certificate. The time of a version begins on the
day of its freeze. A draft still changes, so it does not count.

A person may delete a version that something still uses, after reading what that is. Its rows go then, with everything
that was found out about them. Its name, number and digest stay, with the list of what used it, so that a model can still
say where it comes from.

Versions share the rows that they have in common. Those stay for as long as another version has them, and the
certificate says so.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import VersionInUseError, VersionNotFoundError, VersionState
from nx_engine.contracts.registry import (
    TAKES_TRAFFIC,
    Direction,
    NodeKind,
    Registry,
    TraceNotFoundError,
)
from nx_engine.contracts.security import DataKind, StillInUseError, StoredItem
from nx_engine.core import artifacts
from nx_engine.modules.datasets.models import (
    Base,
    DatasetRecord,
    ImportRecord,
    MemberRecord,
    ReviewRecord,
    RowRecord,
    RunRecord,
    SplitRecord,
    UseRecord,
    VersionRecord,
)

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

log = logging.getLogger(__name__)

DELETED = "deleted"
SHARED = "shared"  # in the summary of a deleted version: how many rows each other version had too
FILES = "files"  # in the summary of a version: the files that were exported from it

# These say who did what and when, and hold nothing of a row. A review belongs to its row: it goes when the row goes.
_HISTORY = (UseRecord, RunRecord, SplitRecord, ImportRecord, ReviewRecord)


def exported_files(version: VersionRecord) -> dict[str, str]:
    """The names of the files that were exported from it, by their digests."""
    files: dict[str, str] = json.loads(version.summary or "{}").get(FILES, {})
    return files


class VersionKeeper:
    module = "datasets"
    kinds: Sequence[DataKind] = (DataKind.DATASET,)

    def __init__(self, datasets: DatasetsService, models: Callable[[], Registry]) -> None:
        self._datasets = datasets
        self._models = models

    def older_than(
        self, kind: DataKind, moment: datetime, *, project_id: str | None
    ) -> Iterator[StoredItem]:
        if project_id is None:
            return
        for version in self._datasets.list_versions(project_id=project_id):
            if version.state is not VersionState.FROZEN or version.frozen_at is None:
                continue
            if version.frozen_at < moment:
                yield StoredItem(
                    kind=kind,
                    id=version.id,
                    name=f"{version.dataset_name}, version {version.number}",
                    project_id=project_id,
                    since=version.frozen_at,
                    digest=version.digest,
                )

    def delete(self, item: StoredItem, *, although_in_use: bool = False) -> None:
        datasets = self._datasets
        try:
            # Nobody can count this after the deletion.
            with datasets.reading() as session:
                shared = _shared(session, datasets.find(session, item.id)[0].key)
            with datasets.session() as session:
                version, dataset = datasets.find(session, item.id)
                counts = json.loads(version.summary or "{}")
                version.summary = json.dumps({**counts, SHARED: shared}, ensure_ascii=False)
                datasets.remove_unused(session, version, dataset, although_in_use=although_in_use)
        except VersionNotFoundError:
            pass  # The app stopped after this, so the rest goes now.
        except VersionInUseError as error:
            words = " ".join([error.detail, *self._live_models(item.id)])
            raise StillInUseError(words) from error
        datasets.clean_up()
        datasets.drop_files(self._files(item.id), str(item.project_id))

    def left_of(self, item: StoredItem) -> Sequence[str]:
        with self._datasets.reading() as session:
            version = session.scalar(sa.select(VersionRecord).where(VersionRecord.id == item.id))
            if version is None:
                return ()
            if version.state != DELETED:
                return ["The version with its rows."]
            left = [*_rows_and_notes(session, version.key)]
            left += _in_others(session, json.loads(version.summary or "{}").get(SHARED, {}))
        for digest, name in self._files(item.id).items():
            if artifacts.exists(digest, project_id=item.project_id):
                uses = artifacts.users(digest, project_id=item.project_id)
                users = ", ".join(use.label for use in uses)
                why = f", because this needs it: {users}" if users else ""
                left.append(f"The exported file “{name}” is still there{why}.")
        return left

    def _files(self, version_id: str) -> dict[str, str]:
        with self._datasets.reading() as session:
            version = session.scalar(sa.select(VersionRecord).where(VersionRecord.id == version_id))
            return exported_files(version) if version is not None else {}

    def _live_models(self, version_id: str) -> list[str]:
        """The models that learned from it and answer requests now, for the person who decides."""
        live = []
        cursor: str | None = None
        try:
            models = self._models()
            while True:
                trace = models.trace(
                    version_id,
                    Direction.FORWARD,
                    kind=NodeKind.DATASET_VERSION,
                    only=(NodeKind.VERSION,),
                    cursor=cursor,
                )
                live += [
                    f"“{node.label}” was trained on it and answers requests now."
                    for node in trace.nodes
                    if not node.deleted and models.get(node.id).status in TAKES_TRAFFIC
                ]
                cursor = trace.next_cursor
                if cursor is None:
                    return live
        except TraceNotFoundError:
            return live
        except Exception as error:
            log.warning("Nobody could look for live models (%s).", type(error).__name__)
            return [*live, "The app could not look for all models that answer requests now."]


def _shared(session: Session, version_key: int) -> dict[str, int]:
    """How many of its rows each other version has too."""
    m, r = MemberRecord, RowRecord
    # A row that was changed in another version keeps its earlier wording there, as its history.
    kept = (
        sa.select(m.rev.label("mine"), m.rev.label("rev"))
        .where(m.version_key == version_key)
        .cte("kept", recursive=True)
    )
    kept = kept.union_all(
        sa.select(kept.c.mine, r.rev).join_from(kept, r, r.previous_rev == kept.c.rev)
    )
    others = (
        sa.select(VersionRecord.id, sa.func.count(kept.c.mine.distinct()))
        .join_from(kept, m, m.rev == kept.c.rev)
        .join(VersionRecord, VersionRecord.key == m.version_key)
        .where(VersionRecord.key != version_key, VersionRecord.state != DELETED)
        .group_by(VersionRecord.id)
    )
    return {version_id: count for version_id, count in session.execute(others)}


def _rows_and_notes(session: Session, version_key: int) -> Iterator[str]:
    """Every table that names the version counts, a new one from its first day."""
    history = {table.__table__ for table in _HISTORY}
    rows = notes = 0
    for table in Base.metadata.sorted_tables:
        if "version_key" not in table.c or table in history:
            continue
        query = sa.select(sa.func.count()).select_from(table)
        count = session.scalar(query.where(table.c.version_key == version_key)) or 0
        if table is MemberRecord.__table__:
            rows += count
        else:
            notes += count
    if rows:
        yield f"{rows:,} {'row' if rows == 1 else 'rows'}."
    if notes:
        yield f"{notes:,} {'note' if notes == 1 else 'notes'} about its rows."


def _in_others(session: Session, rows: dict[str, int]) -> Iterator[str]:
    query = (
        sa.select(VersionRecord, DatasetRecord.name)
        .join(DatasetRecord, DatasetRecord.id == VersionRecord.dataset_id)
        .where(VersionRecord.id.in_(rows), VersionRecord.state != DELETED)
        .order_by(DatasetRecord.name, VersionRecord.number)
    )
    for version, name in session.execute(query):
        count = rows[version.id]
        what = "1 of its rows is" if count == 1 else f"{count:,} of its rows are"
        yield f"{what} also in “{name}”, version {version.number}, and stay there."
