"""Compare two versions and keep the result, so that its pages open at once."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import batched
from typing import TYPE_CHECKING

from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import DatasetRow, DatasetsError
from nx_engine.core.ids import new_id
from nx_engine.modules.datasets import store
from nx_engine.modules.datasets.compare import Change, Counts, Stopwatch, differences
from nx_engine.modules.datasets.digest import version_digest
from nx_engine.modules.datasets.models import (
    ComparisonItem,
    ComparisonRecord,
    MemberRecord,
    VersionRecord,
)

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService


@dataclass(frozen=True, slots=True, kw_only=True)
class Comparison:
    id: str
    old_version_id: str
    new_version_id: str
    added: int
    removed: int
    changed: int
    unchanged: int
    # True when both hold the same rows in another order.
    order_changed: bool
    milliseconds: int
    # True when one of the two was a draft and has changed since.
    out_of_date: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class RowChange:
    change: Change
    old: DatasetRow | None
    new: DatasetRow | None


class ComparisonNotFoundError(DatasetsError):
    code = "datasets.comparison_not_found"
    status = 404


class Comparisons:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    def compare(self, old_version_id: str, new_version_id: str) -> Comparison:
        """Compare two versions and save the result, so that its pages open at once."""
        watch = Stopwatch()
        with self._datasets.session() as session:
            old, _ = self._datasets.find(session, old_version_id)
            new, _ = self._datasets.find(session, new_version_id)
            known = session.scalar(
                select(ComparisonRecord).where(
                    ComparisonRecord.old_key == old.key,
                    ComparisonRecord.new_key == new.key,
                    ComparisonRecord.old_changes == old.changes,
                    ComparisonRecord.new_changes == new.changes,
                    ComparisonRecord.state == "done",
                )
            )
            if known is not None:
                return self._comparison(session, known)
            record = ComparisonRecord(
                id=new_id(),
                old_key=old.key,
                new_key=new.key,
                old_changes=old.changes,
                new_changes=new.changes,
                state="running",
                created_at=self._datasets.now(),
            )
            session.add(record)
            session.flush()
            key, comparison_id = record.key, record.id
            old_key, new_key = old.key, new.key
            old_count = self._datasets.count_rows(session, old)
        counts = Counts()
        with self._datasets.reading() as reading:
            for batch in batched(differences(reading, old_key, new_key), 10_000):
                items = []
                for change, old_position, new_position in batch:
                    number = getattr(counts, change.value) + 1
                    setattr(counts, change.value, number)
                    items.append(
                        {
                            "comparison_key": key,
                            "change": change.value,
                            "number": number,
                            "old_position": old_position,
                            "new_position": new_position,
                        }
                    )
                with self._datasets.session() as session:
                    session.execute(insert(ComparisonItem), items)
            order_changed = not (counts.added or counts.removed or counts.changed) and (
                version_digest(store.digests(reading, old_key))
                != version_digest(store.digests(reading, new_key))
            )
        with self._datasets.session() as session:
            session.execute(
                update(ComparisonRecord)
                .where(ComparisonRecord.key == key)
                .values(
                    state="done",
                    added=counts.added,
                    removed=counts.removed,
                    changed=counts.changed,
                    unchanged=old_count - counts.removed - counts.changed,
                    order_changed=order_changed,
                    milliseconds=watch.milliseconds,
                )
            )
            # Older results for the same two versions are out of date.
            old_results = select(ComparisonRecord.key).where(
                ComparisonRecord.old_key == old_key,
                ComparisonRecord.new_key == new_key,
                ComparisonRecord.key < key,
            )
            session.execute(
                delete(ComparisonItem)
                .where(ComparisonItem.comparison_key.in_(old_results))
                .execution_options(synchronize_session=False)
            )
            session.execute(
                delete(ComparisonRecord)
                .where(
                    ComparisonRecord.old_key == old_key,
                    ComparisonRecord.new_key == new_key,
                    ComparisonRecord.key < key,
                )
                .execution_options(synchronize_session=False)
            )
        return self.get(comparison_id)

    def _comparison(self, session: Session, record: ComparisonRecord) -> Comparison:
        ids = {
            key: (version_id, changes)
            for key, version_id, changes in session.execute(
                select(VersionRecord.key, VersionRecord.id, VersionRecord.changes).where(
                    VersionRecord.key.in_((record.old_key, record.new_key))
                )
            )
        }
        (old_id, old_changes), (new_id_, new_changes) = ids[record.old_key], ids[record.new_key]
        return Comparison(
            id=record.id,
            old_version_id=old_id,
            new_version_id=new_id_,
            added=record.added,
            removed=record.removed,
            changed=record.changed,
            unchanged=record.unchanged,
            order_changed=record.order_changed,
            milliseconds=record.milliseconds,
            out_of_date=(old_changes, new_changes) != (record.old_changes, record.new_changes),
        )

    def _find_comparison(self, session: Session, comparison_id: str) -> ComparisonRecord:
        record = session.scalar(
            select(ComparisonRecord).where(
                ComparisonRecord.id == comparison_id, ComparisonRecord.state == "done"
            )
        )
        if record is None:
            raise ComparisonNotFoundError(
                "This comparison is not there any more.", next_step="Compare the versions again."
            )
        return record

    def get(self, comparison_id: str) -> Comparison:
        with self._datasets.reading() as session:
            return self._comparison(session, self._find_comparison(session, comparison_id))

    def rows(
        self, comparison_id: str, change: Change, *, after: int = 0, limit: int = 50
    ) -> list[RowChange]:
        """One page of the rows that differ. `after` is the number of the last one before it."""
        with self._datasets.reading() as session:
            record = self._find_comparison(session, comparison_id)
            items = session.execute(
                select(ComparisonItem.old_position, ComparisonItem.new_position)
                .where(
                    ComparisonItem.comparison_key == record.key,
                    ComparisonItem.change == change.value,
                    ComparisonItem.number > after,
                )
                .order_by(ComparisonItem.number)
                .limit(limit)
            ).all()
            sides = []
            for key, positions in (
                (record.old_key, [i.old_position for i in items]),
                (record.new_key, [i.new_position for i in items]),
            ):
                found = session.execute(
                    store.member_query().where(
                        MemberRecord.version_key == key,
                        MemberRecord.position.in_([p for p in positions if p is not None]),
                    )
                ).all()
                sides.append({row.position: row for row in store.load(session, found)})
        return [
            RowChange(
                change=change,
                old=None if i.old_position is None else sides[0].get(i.old_position),
                new=None if i.new_position is None else sides[1].get(i.new_position),
            )
            for i in items
        ]
