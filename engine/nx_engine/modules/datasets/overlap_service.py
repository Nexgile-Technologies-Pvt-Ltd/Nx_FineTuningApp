"""Keep the overlap check of each version up to date, and record what the user decides."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import batched
from typing import TYPE_CHECKING

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import (
    DatasetRow,
    DatasetsError,
    DatasetVersion,
    NewRow,
    Overlap,
    OverlapCause,
    OverlapOpenError,
    OverlapReport,
    TestCase,
    VersionNotReadyError,
    VersionState,
)
from nx_engine.modules.datasets import overlap, store
from nx_engine.modules.datasets.models import (
    CounterRecord,
    DatasetRecord,
    MemberRecord,
    OverlapCheckRecord,
    OverlapDecisionRecord,
    OverlapRecord,
    RowRecord,
    TestCaseRecord,
    VersionRecord,
)

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

CAUSES = {
    OverlapCause.SAME_TEXT: "The same question is in the training and in the test data.",
    OverlapCause.NEAR_COPY: "Nearly the same question is in the training and in the test data.",
    OverlapCause.SAME_PASSAGE: "Both rows were made from the same passage.",
    OverlapCause.SAME_DOCUMENT: "Both rows were made from the same document.",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class OverlapStatus:
    rows_checked: int
    cases_checked: int
    found: int
    # Overlaps that nobody decided to keep. Freezing and training wait until this is 0.
    open: int
    # False when there were too many alike questions to compare all of them.
    complete: bool
    checked_at: datetime | None
    # True when the rows or the test sets changed after the check, or when it never ran.
    out_of_date: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class OverlapEntry:
    """One overlap for the report."""

    number: int
    cause: OverlapCause
    explanation: str
    similarity: float
    row: DatasetRow | None
    # The test side is a row of this version, or a case that only its test set can show.
    test_row: DatasetRow | None
    test_set_id: str | None
    case_id: str | None
    kept_reason: str | None
    kept_by: str | None


def _tests(line_id: str) -> str:
    return f"tests {line_id}"


class OverlapService:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    # The check

    def _test_changes(self, session: Session, line_id: str | None) -> int:
        if line_id is None:
            return 0
        return (
            session.scalar(select(CounterRecord.value).where(CounterRecord.name == _tests(line_id)))
            or 0
        )

    def check(self, version_id: str) -> OverlapStatus:
        """Check a version against its own test rows and the test sets of its model line.

        Nothing happens when the last check still holds.
        """
        while True:
            with self._datasets.reading() as session:
                version, dataset = self._datasets.find(session, version_id)
                changes = version.changes
                test_changes = self._test_changes(session, dataset.line_id)
                last = session.get(OverlapCheckRecord, version.key)
                if last is not None and (last.changes, last.test_changes) == (
                    changes,
                    test_changes,
                ):
                    break
                cases = (
                    []
                    if dataset.line_id is None
                    else overlap.stored_cases(session, dataset.line_id)
                )
                inside = overlap.inside_version(session, version.key)
                outside = overlap.against_cases(
                    session, overlap.training_of_version(version.key), cases
                )
                hits = [*inside.hits.values(), *outside.hits.values()]
                rows = self._datasets.count_rows(session, version)
                texts = overlap.digests_of(
                    session,
                    [
                        rev
                        for hit in hits[: overlap.KEEP]
                        for rev in (hit.rev, hit.test_rev)
                        if rev is not None
                    ],
                )
                key, dataset_id = version.key, dataset.id
            records = []
            for number, hit in enumerate(hits[: overlap.KEEP], start=1):
                row_key, digest = texts[hit.rev]
                test_row_key, test_digest = (
                    texts[hit.test_rev]
                    if hit.test_rev is not None
                    else (None, hit.case.digest if hit.case is not None else "")
                )
                records.append(
                    {
                        "version_key": key,
                        "number": number,
                        "cause": hit.cause.value,
                        "similarity": hit.similarity,
                        "row_key": row_key,
                        "test_row_key": test_row_key,
                        "test_set_id": None if hit.case is None else hit.case.test_set_id,
                        "case_id": None if hit.case is None else hit.case.case_id,
                        "pair": overlap.pair_name(digest, test_digest),
                    }
                )
            with self._datasets.session() as session:
                store.lock(session, dataset_id)
                session.execute(delete(OverlapRecord).where(OverlapRecord.version_key == key))
                session.execute(
                    delete(OverlapCheckRecord).where(OverlapCheckRecord.version_key == key)
                )
                if records:
                    session.execute(insert(OverlapRecord), records)
                session.add(
                    OverlapCheckRecord(
                        version_key=key,
                        changes=changes,
                        test_changes=test_changes,
                        rows_checked=rows,
                        cases_checked=len(cases),
                        found=len(hits),
                        complete=inside.complete and outside.complete,
                        checked_at=self._datasets.now(),
                    )
                )
        return self.status(version_id)

    def status(self, version_id: str) -> OverlapStatus:
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find(session, version_id)
            last = session.get(OverlapCheckRecord, version.key)
            if last is None:
                return OverlapStatus(
                    rows_checked=0,
                    cases_checked=0,
                    found=0,
                    open=0,
                    complete=True,
                    checked_at=None,
                    out_of_date=True,
                )
            now = (version.changes, self._test_changes(session, dataset.line_id))
            return OverlapStatus(
                rows_checked=last.rows_checked,
                cases_checked=last.cases_checked,
                found=last.found,
                open=self.open_count(session, version.key, last.found),
                complete=last.complete,
                checked_at=last.checked_at,
                out_of_date=now != (last.changes, last.test_changes),
            )

    @staticmethod
    def open_count(session: Session, version_key: int, found: int) -> int:
        kept = session.scalar(
            select(func.count())
            .select_from(OverlapRecord)
            .join(OverlapDecisionRecord, OverlapDecisionRecord.pair == OverlapRecord.pair)
            .where(OverlapRecord.version_key == version_key)
        )
        return found - (kept or 0)

    @staticmethod
    def kept_reasons(session: Session, version_key: int) -> tuple[str, ...]:
        return tuple(
            session.scalars(
                select(OverlapDecisionRecord.reason)
                .join(OverlapRecord, OverlapRecord.pair == OverlapDecisionRecord.pair)
                .where(OverlapRecord.version_key == version_key)
                .group_by(OverlapDecisionRecord.reason)
                .order_by(func.min(OverlapDecisionRecord.decided_at))
            )
        )

    # The report and the decisions

    def list(
        self, version_id: str, *, only_open: bool = False, after: int = 0, limit: int = 50
    ) -> list[OverlapEntry]:
        o, d = OverlapRecord, OverlapDecisionRecord
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            query = (
                select(o, d.reason, d.decided_by)
                .outerjoin(d, d.pair == o.pair)
                .where(o.version_key == version.key, o.number > after)
                .order_by(o.number)
                .limit(limit)
            )
            if only_open:
                query = query.where(d.pair.is_(None))
            found = session.execute(query).all()
            keys = {k for f, _, _ in found for k in (f.row_key, f.test_row_key) if k is not None}
            members = session.execute(
                store.member_query().where(
                    MemberRecord.version_key == version.key, MemberRecord.row_key.in_(keys)
                )
            ).all()
            rows = {
                m.row_key: r for m, r in zip(members, store.load(session, members), strict=True)
            }
            return [
                OverlapEntry(
                    number=f.number,
                    cause=OverlapCause(f.cause),
                    explanation=CAUSES[OverlapCause(f.cause)],
                    similarity=f.similarity,
                    row=rows.get(f.row_key),
                    test_row=None if f.test_row_key is None else rows.get(f.test_row_key),
                    test_set_id=f.test_set_id,
                    case_id=f.case_id,
                    kept_reason=reason,
                    kept_by=decided_by,
                )
                for f, reason, decided_by in found
            ]

    def keep(self, version_id: str, reason: str, numbers: Sequence[int] | None = None) -> int:
        """Keep overlaps on purpose. Without `numbers` this covers all of the open ones."""
        reason = reason.strip()
        if not reason:
            raise DatasetsError(
                "Keeping an overlap needs a reason, because it makes the test score look better "
                "than it is.",
                next_step="Write why these rows may stay. The evidence pack will show it.",
            )
        o, d = OverlapRecord, OverlapDecisionRecord
        with self._datasets.session() as session:
            version, dataset = self._datasets.find(session, version_id)
            query = (
                select(o.pair)
                .distinct()
                .outerjoin(d, d.pair == o.pair)
                .where(o.version_key == version.key, d.pair.is_(None))
            )
            if numbers is not None:
                query = query.where(o.number.in_(numbers))
            pairs = session.scalars(query).all()
            if not pairs:
                return 0
            now = self._datasets.now()
            session.execute(
                insert(d),
                [
                    {
                        "pair": pair,
                        "reason": reason,
                        "decided_by": self._datasets.user(),
                        "decided_at": now,
                    }
                    for pair in pairs
                ],
            )
            self._datasets.audit.record(
                "datasets.overlap_kept",
                "dataset_version",
                version_id,
                {"overlap_count": len(pairs), "reason": reason[:300].replace("\n", " ")},
                project_id=dataset.project_id,
                session=session,
            )
            return len(pairs)

    def take_back(self, version_id: str, numbers: Sequence[int] | None = None) -> int:
        """Open overlaps again that were kept."""
        o, d = OverlapRecord, OverlapDecisionRecord
        with self._datasets.session() as session:
            version, dataset = self._datasets.find(session, version_id)
            pairs = select(o.pair).where(o.version_key == version.key)
            if numbers is not None:
                pairs = pairs.where(o.number.in_(numbers))
            count = store.rowcount(
                session.execute(
                    delete(d).where(d.pair.in_(pairs)).execution_options(synchronize_session=False)
                )
            )
            if count:
                self._datasets.audit.record(
                    "datasets.overlap_reopened",
                    "dataset_version",
                    version_id,
                    {"overlap_count": count},
                    project_id=dataset.project_id,
                    session=session,
                )
            return count

    # What the contract offers

    def check_cases(
        self, line_id: str, cases: Iterable[TestCase], test_set_id: str | None
    ) -> OverlapReport:
        marks = overlap.marks(cases, test_set_id)
        if test_set_id is not None:
            self._remember(line_id, test_set_id, marks)
        rows = overlap.training_of_line(line_id)
        with self._datasets.reading() as session:
            hits = list(overlap.against_cases(session, rows, marks).hits.values())
            checked = session.scalar(select(func.count()).select_from(rows.subquery())) or 0
            places: dict[int, tuple[str, str]] = {}
            for part in batched(sorted({h.rev for h in hits}), store.BATCH):
                # The newest version that holds the row.
                for rev, row_id, version_id in session.execute(
                    select(RowRecord.rev, RowRecord.row_id, VersionRecord.id)
                    .join(MemberRecord, MemberRecord.rev == RowRecord.rev)
                    .join(VersionRecord, VersionRecord.key == MemberRecord.version_key)
                    .join(DatasetRecord, DatasetRecord.id == VersionRecord.dataset_id)
                    .where(RowRecord.rev.in_(part), DatasetRecord.line_id == line_id)
                    .order_by(VersionRecord.key)
                ):
                    places[rev] = (row_id, version_id)
        return OverlapReport(
            overlaps=tuple(
                Overlap(
                    case_id=h.case.case_id,
                    row_id=places[h.rev][0],
                    version_id=places[h.rev][1],
                    cause=h.cause,
                    similarity=h.similarity,
                )
                for h in hits
                if h.case is not None
            ),
            cases_checked=len(marks),
            rows_checked=checked,
            checked_at=self._datasets.now(),
        )

    def find_test_overlaps(self, line_id: str, rows: Sequence[NewRow]) -> dict[int, OverlapCause]:
        with self._datasets.reading() as session:
            cases = overlap.stored_cases(session, line_id)
        return overlap.new_rows_in_cases(rows, cases)

    def _remember(self, line_id: str, test_set_id: str, marks: Sequence[overlap.Case]) -> None:
        with self._datasets.session() as session:
            session.execute(delete(TestCaseRecord).where(TestCaseRecord.test_set_id == test_set_id))
            records = [
                {
                    "test_set_id": test_set_id,
                    "case_id": c.case_id,
                    "line_id": line_id,
                    "text_key": c.text_key,
                    "numbers": c.numbers,
                    "words": c.words,
                    "sketch": c.sketch,
                    "chunk_digests": json.dumps(c.chunk_digests),
                }
                for c in marks
            ]
            if records:
                session.execute(insert(TestCaseRecord), records)
            store.count_up(session, _tests(line_id))

    def forget_test_set(self, test_set_id: str) -> None:
        with self._datasets.session() as session:
            lines = session.scalars(
                select(TestCaseRecord.line_id)
                .distinct()
                .where(TestCaseRecord.test_set_id == test_set_id)
            ).all()
            session.execute(delete(TestCaseRecord).where(TestCaseRecord.test_set_id == test_set_id))
            for line_id in lines:
                store.count_up(session, _tests(line_id))

    def require_trainable(self, version_id: str) -> DatasetVersion:
        version = self._datasets.get_version(version_id)
        if version.state is not VersionState.FROZEN:
            raise VersionNotReadyError(
                f"Version {version.number} of “{version.dataset_name}” is still a draft, so no "
                "model can be trained on it.",
                next_step="Freeze it first.",
            )
        status = self.check(version_id)
        if status.open:
            raise OverlapOpenError(self.sentence(status.open), next_step=NEXT_STEP)
        return version

    @staticmethod
    def sentence(count: int) -> str:
        times = "1 overlap" if count == 1 else f"{count:,} overlaps"
        return (
            f"The training and the test data have {times}, so the test score would look better "
            "than it is."
        )


NEXT_STEP = (
    "Open the overlap report. Split the rows again or remove them, or give a reason to keep them."
)
