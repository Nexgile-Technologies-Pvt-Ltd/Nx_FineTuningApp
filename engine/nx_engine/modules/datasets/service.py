"""The `datasets` module: what `nx_engine.contracts.datasets.Datasets` promises, and what
the screens need besides that."""

from __future__ import annotations

import contextlib
import json
import tempfile
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from enum import StrEnum
from itertools import batched
from typing import Any, BinaryIO, Protocol

from sqlalchemy import and_, delete, exists, func, insert, literal, or_, select, update
from sqlalchemy.orm import Session, aliased

from nx_engine.contracts.curation import ChunkNotFoundError, Curation, DatasetUse
from nx_engine.contracts.datasets import (
    Audience,
    CheckResult,
    DatasetExport,
    DatasetRow,
    DatasetsError,
    DatasetVersion,
    DocumentUse,
    ExportFile,
    ExportFormat,
    Message,
    NewRow,
    OverlapReport,
    ReviewState,
    RowKind,
    RowNotFoundError,
    RowOrigin,
    Split,
    TeacherRecord,
    TestCase,
    VersionFrozenError,
    VersionInUseError,
    VersionNotFoundError,
    VersionNotReadyError,
    VersionState,
)
from nx_engine.contracts.security import LOCAL_USER, Audit, AuditResult
from nx_engine.contracts.sources import DocumentFilter, DocumentState, Sources
from nx_engine.modules.datasets import store
from nx_engine.modules.datasets.compare import Change, Counts, Stopwatch, differences
from nx_engine.modules.datasets.digest import version_digest
from nx_engine.modules.datasets.export import jsonl_lines
from nx_engine.modules.datasets.ids import new_id
from nx_engine.modules.datasets.models import (
    ComparisonItem,
    ComparisonRecord,
    DatasetRecord,
    MemberRecord,
    OverlapCheckRecord,
    PassageRow,
    RowPassage,
    RowRecord,
    SketchRecord,
    SplitRecord,
    TeacherRow,
    TextKeyRecord,
    UseRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.overlap_service import NEXT_STEP, OverlapService
from nx_engine.modules.datasets.split_service import SplitNotPossibleError, SplitService
from nx_engine.modules.datasets.validate import require_valid

type SessionFactory = Callable[[], AbstractContextManager[Session]]

_DELETED = "deleted"


class Artifacts(Protocol):
    """The part of `core.artifacts` that this module uses."""

    def put(self, stream: BinaryIO, kind: str) -> str: ...

    def open(self, digest: str) -> BinaryIO: ...


class LeftOut(StrEnum):
    """Why a row of a draft does not go into the frozen version."""

    BY_USER = "by_user"


class PassageState(StrEnum):
    AVAILABLE = "available"
    DELETED = "deleted"
    """The document is gone at the source. Its stored text can still be opened."""
    CHANGED = "changed"
    """The document has a newer version than the one this row was made from."""
    MISSING = "missing"
    """The passage cannot be opened any more. Only the copied names are left."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TrailStep:
    """One passage of a row: chunk, document and folder."""

    chunk_id: str
    chunk_digest: str
    chunk_text: str | None
    document_id: str
    document_name: str
    document_version: str
    document_digest: str
    folder: str
    page: int | None
    heading: str | None
    state: PassageState
    note: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RowDetails:
    row: DatasetRow
    left_out: str | None
    # The row before its last edit.
    original: DatasetRow | None
    # Who wrote it, in words: "Written by Kim on 2026-12-25".
    written: str
    steps: tuple[TrailStep, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class RowEntry:
    """A line in the table of rows."""

    row: DatasetRow
    left_out: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class RowFilter:
    split: Split | None = None
    category: str | None = None
    check: CheckResult | None = None
    review: ReviewState | None = None
    synthetic: bool | None = None
    # True for rows that are left out, False for rows that are in.
    left_out: bool | None = None
    text: str | None = None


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


@dataclass(frozen=True, slots=True, kw_only=True)
class Blocker:
    """Why a draft cannot be frozen yet."""

    code: str
    detail: str
    next_step: str


@dataclass(frozen=True, slots=True, kw_only=True)
class FreezeResult:
    version: DatasetVersion
    # True when an earlier version has the same content. The draft then stays a draft.
    already_there: bool


class ComparisonNotFoundError(DatasetsError):
    code = "datasets.comparison_not_found"


class DatasetsService:
    """See `nx_engine.contracts.datasets.Datasets` for the calls that other modules use."""

    def __init__(
        self,
        *,
        session: SessionFactory,
        audit: Audit,
        artifacts: Artifacts,
        curation: Curation,
        sources: Sources,
        user: Callable[[], str] = lambda: LOCAL_USER.name,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.session = session
        self.audit = audit
        self._artifacts = artifacts
        self.curation = curation
        self._sources = sources
        self.user = user
        self.now = now
        self.overlaps = OverlapService(self)
        self.splits = SplitService(self)
        # The counts of drafts, with the `changes` they were counted at.
        self._counted: dict[int, tuple[int, dict[str, Any]]] = {}

    # Versions

    def find(self, session: Session, version_id: str) -> tuple[VersionRecord, DatasetRecord]:
        found = session.execute(
            select(VersionRecord, DatasetRecord)
            .join(DatasetRecord, DatasetRecord.id == VersionRecord.dataset_id)
            .where(VersionRecord.id == version_id, VersionRecord.state != _DELETED)
        ).one_or_none()
        if found is None:
            raise VersionNotFoundError(
                f"There is no dataset version with the ID {version_id}.",
                next_step="Go back to the list of datasets and choose one that is there.",
            )
        return found[0], found[1]

    def find_draft(self, session: Session, version_id: str) -> tuple[VersionRecord, DatasetRecord]:
        version, dataset = self.find(session, version_id)
        if version.state != VersionState.DRAFT:
            raise VersionFrozenError(
                f"Version {version.number} of “{dataset.name}” is frozen, so it cannot be changed.",
                next_step="Start a new draft from this version and change that.",
            )
        return version, dataset

    def _count(self, session: Session, version: VersionRecord) -> dict[str, Any]:
        if version.summary is not None:
            saved: dict[str, Any] = json.loads(version.summary)
            return saved
        known = self._counted.get(version.key)
        if known is not None and known[0] == version.changes:
            return known[1]
        m, r = MemberRecord, RowRecord
        splits: dict[str, int] = {}
        categories: dict[str, int] = {}
        kinds: set[str] = set()
        teacher_keys: set[int] = set()
        rows = synthetic = 0
        for split, category, kind, made_up, teacher_key, count in session.execute(
            select(m.split, r.category, r.kind, r.synthetic, r.teacher_key, func.count())
            .join(r, r.rev == m.rev)
            .where(m.version_key == version.key, m.left_out.is_(None))
            .group_by(m.split, r.category, r.kind, r.synthetic, r.teacher_key)
        ):
            rows += count
            splits[split] = splits.get(split, 0) + count
            if category is not None:
                categories[category] = categories.get(category, 0) + count
            kinds.add(kind)
            synthetic += count if made_up else 0
            if teacher_key is not None:
                teacher_keys.add(teacher_key)
        teachers = session.scalars(
            select(TeacherRow).where(TeacherRow.key.in_(teacher_keys)).order_by(TeacherRow.key)
        )
        counted = {
            "row_count": rows,
            "rows_by_split": dict(sorted(splits.items())),
            "rows_by_category": dict(sorted(categories.items())),
            "kinds": sorted(kinds),
            "synthetic_count": synthetic,
            "teachers": [
                {name: getattr(t, name) for name in TeacherRecord.__slots__} for t in teachers
            ],
        }
        self._counted[version.key] = (version.changes, counted)
        return counted

    def _version(
        self, session: Session, version: VersionRecord, dataset: DatasetRecord
    ) -> DatasetVersion:
        counted = self._count(session, version)
        return DatasetVersion(
            id=version.id,
            dataset_id=dataset.id,
            dataset_name=dataset.name,
            number=version.number,
            state=VersionState(version.state),
            project_id=dataset.project_id,
            line_id=dataset.line_id,
            created_at=store.utc(version.created_at),
            row_count=counted["row_count"],
            digest=version.digest,
            frozen_at=None if version.frozen_at is None else store.utc(version.frozen_at),
            frozen_by=version.frozen_by,
            parent_version_id=version.parent_version_id,
            kinds=tuple(RowKind(k) for k in counted["kinds"]),
            rows_by_split={Split(k): v for k, v in counted["rows_by_split"].items()},
            rows_by_category=counted["rows_by_category"],
            synthetic_count=counted["synthetic_count"],
            teachers=tuple(TeacherRecord(**t) for t in counted["teachers"]),
            accepted_overlaps=self.overlaps.kept_reasons(session, version.key),
        )

    def count_rows(self, session: Session, version: VersionRecord) -> int:
        count: int = self._count(session, version)["row_count"]
        return count

    def get_version(self, version_id: str) -> DatasetVersion:
        with self.session() as session:
            return self._version(session, *self.find(session, version_id))

    def list_versions(
        self, *, project_id: str | None = None, line_id: str | None = None
    ) -> tuple[DatasetVersion, ...]:
        query = (
            select(VersionRecord, DatasetRecord)
            .join(DatasetRecord, DatasetRecord.id == VersionRecord.dataset_id)
            .where(VersionRecord.state != _DELETED)
            .order_by(VersionRecord.created_at.desc(), VersionRecord.key.desc())
        )
        if project_id is not None:
            query = query.where(DatasetRecord.project_id == project_id)
        if line_id is not None:
            query = query.where(DatasetRecord.line_id == line_id)
        with self.session() as session:
            return tuple(self._version(session, v, d) for v, d in session.execute(query).all())

    def create_draft(
        self,
        *,
        project_id: str,
        name: str | None = None,
        line_id: str | None = None,
        parent_version_id: str | None = None,
    ) -> DatasetVersion:
        now = self.now()
        with self.session() as session:
            parent: VersionRecord | None = None
            if parent_version_id is None:
                if name is None or not name.strip():
                    raise DatasetsError(
                        "A new dataset needs a name.", next_step="Give it a name and try again."
                    )
                dataset = DatasetRecord(
                    id=new_id(),
                    project_id=project_id,
                    line_id=line_id,
                    name=name.strip(),
                    created_at=now,
                )
                session.add(dataset)
                session.flush()
                number = 1
            else:
                parent, dataset = self.find(session, parent_version_id)
                number = 1 + (
                    session.scalar(
                        select(func.max(VersionRecord.number)).where(
                            VersionRecord.dataset_id == dataset.id
                        )
                    )
                    or 0
                )
            version = VersionRecord(
                id=new_id(),
                dataset_id=dataset.id,
                number=number,
                state=VersionState.DRAFT.value,
                parent_version_id=parent_version_id,
                created_at=now,
                created_by=self.user(),
                changes=0,
            )
            session.add(version)
            session.flush()
            if parent is not None:
                m = MemberRecord
                copied = select(
                    literal(version.key),
                    m.position,
                    m.rev,
                    m.row_key,
                    m.split,
                    m.placed,
                    m.check,
                    m.review,
                    m.left_out,
                ).where(m.version_key == parent.key)
                session.execute(
                    insert(m).from_select(
                        [
                            "version_key",
                            "position",
                            "rev",
                            "row_key",
                            "split",
                            "placed",
                            "check_result",
                            "review",
                            "left_out",
                        ],
                        copied,
                    )
                )
                divided = session.get(SplitRecord, parent.key)
                if divided is not None:
                    session.add(
                        SplitRecord(
                            version_key=version.key,
                            seed=divided.seed,
                            train=divided.train,
                            validation=divided.validation,
                            test=divided.test,
                            made_at=divided.made_at,
                        )
                    )
            self.audit.record(
                "datasets.draft_created",
                "dataset_version",
                version.id,
                {"dataset": dataset.name[:200], "number": number, "parent": parent_version_id},
                project_id=dataset.project_id,
                session=session,
            )
            return self._version(session, version, dataset)

    def freeze(self, version_id: str) -> DatasetVersion:
        return self.freeze_or_find(version_id).version

    def blockers(self, session: Session, version: VersionRecord) -> list[Blocker]:
        """Every reason why this draft cannot be frozen now."""
        found = []
        if self._count(session, version)["row_count"] == 0:
            found.append(
                Blocker(
                    code="datasets.no_rows",
                    detail="This draft has no rows.",
                    next_step="Add rows, then freeze it.",
                )
            )
        last = session.get(OverlapCheckRecord, version.key)
        if last is not None and (
            count := self.overlaps.open_count(session, version.key, last.found)
        ):
            found.append(
                Blocker(
                    code="datasets.overlap_open",
                    detail=self.overlaps.sentence(count),
                    next_step=NEXT_STEP,
                )
            )
        return found

    def freeze_or_find(self, version_id: str) -> FreezeResult:
        """Freeze a draft, or point to a version that has the same content already.

        The slow part only reads. The change itself is one short write at the end, so a
        stop at any moment leaves a draft.
        """
        self.overlaps.check(version_id)
        with self.session() as session:
            version, dataset = self.find_draft(session, version_id)
            blockers = self.blockers(session, version)
            if blockers:
                raise VersionNotReadyError(
                    " ".join(b.detail for b in blockers), next_step=blockers[0].next_step
                )
            changes = version.changes
            digest = version_digest(store.digests(session, version.key))
            twin = session.execute(
                select(VersionRecord, DatasetRecord)
                .join(DatasetRecord, DatasetRecord.id == VersionRecord.dataset_id)
                .where(
                    VersionRecord.digest == digest,
                    VersionRecord.state == VersionState.FROZEN.value,
                    DatasetRecord.project_id == dataset.project_id,
                )
                .order_by(VersionRecord.key)
                .limit(1)
            ).one_or_none()
            if twin is not None:
                return FreezeResult(
                    version=self._version(session, twin[0], twin[1]), already_there=True
                )
            summary = self._count(session, version)
            key = version.key
            chunk_ids = self._chunk_ids(session, key)
            name = f"{dataset.name} v{version.number}"
        self._tell_curation(version_id, name, chunk_ids)
        with self.session() as session:
            result = session.execute(
                update(VersionRecord)
                .where(
                    VersionRecord.key == key,
                    VersionRecord.state == VersionState.DRAFT.value,
                    VersionRecord.changes == changes,
                )
                .values(
                    state=VersionState.FROZEN.value,
                    digest=digest,
                    frozen_at=self.now(),
                    frozen_by=self.user(),
                    summary=json.dumps(summary, ensure_ascii=False),
                )
                .execution_options(synchronize_session=False)
            )
            if store.rowcount(result) != 1:
                raise VersionNotReadyError(
                    "The draft was changed while it was being frozen, so it stays a draft.",
                    next_step="Wait until nothing changes it any more, then freeze it again.",
                )
            version, dataset = self.find(session, version_id)
            self.audit.record(
                "datasets.version_frozen",
                "dataset_version",
                version_id,
                {
                    "dataset": dataset.name[:200],
                    "number": version.number,
                    "digest": digest,
                    "row_count": summary["row_count"],
                },
                project_id=dataset.project_id,
                session=session,
            )
            return FreezeResult(
                version=self._version(session, version, dataset), already_there=False
            )

    @staticmethod
    def _chunk_ids(session: Session, version_key: int) -> tuple[str, ...]:
        return tuple(
            session.scalars(
                select(PassageRow.chunk_id)
                .distinct()
                .join(RowPassage, RowPassage.passage_key == PassageRow.key)
                .join(MemberRecord, MemberRecord.rev == RowPassage.rev)
                .where(MemberRecord.version_key == version_key, MemberRecord.left_out.is_(None))
                .order_by(PassageRow.chunk_id)
            )
        )

    def _tell_curation(self, version_id: str, name: str, chunk_ids: tuple[str, ...]) -> None:
        """Ask curation to keep the chunks. Rows from another workspace name chunks that
        this one never had, so those are left out."""
        known = []
        for chunk_id in chunk_ids:
            try:
                self.curation.get_chunk(chunk_id)
            except ChunkNotFoundError:
                continue
            known.append(chunk_id)
        if known:
            self.curation.record_use(
                DatasetUse(dataset_version_id=version_id, dataset_name=name, chunk_ids=tuple(known))
            )

    def verify(self, version_id: str) -> bool:
        """Calculate the digest again. False means that the database was changed from outside."""
        with self.session() as session:
            version, _ = self.find(session, version_id)
            if version.digest is None:
                return True
            return version_digest(store.digests(session, version.key)) == version.digest

    def record_use(self, version_id: str, *, user_kind: str, user_id: str, user_name: str) -> None:
        with self.session() as session:
            version, dataset = self.find(session, version_id)
            if version.state != VersionState.FROZEN:
                raise VersionNotReadyError(
                    f"Version {version.number} of “{dataset.name}” is still a draft, so nothing "
                    "can be built on it.",
                    next_step="Freeze it first.",
                )
            here = (
                UseRecord.version_key == version.key,
                UseRecord.user_kind == user_kind,
                UseRecord.user_id == user_id,
            )
            if session.scalar(select(exists().where(*here))):
                session.execute(update(UseRecord).where(*here).values(user_name=user_name))
                return
            session.add(
                UseRecord(
                    version_key=version.key,
                    user_kind=user_kind,
                    user_id=user_id,
                    user_name=user_name,
                    recorded_at=self.now(),
                )
            )
            self.audit.record(
                "datasets.use_recorded",
                "dataset_version",
                version_id,
                {"user_kind": user_kind, "user_id": user_id, "user_name": user_name[:200]},
                project_id=dataset.project_id,
                session=session,
            )

    def delete_version(self, version_id: str) -> None:
        with self.session() as session:
            version, dataset = self.find(session, version_id)
            names = session.scalars(
                select(UseRecord.user_name)
                .where(UseRecord.version_key == version.key)
                .order_by(UseRecord.recorded_at)
            ).all()
            if names:
                raise VersionInUseError(
                    f"Version {version.number} of “{dataset.name}” cannot be deleted, because "
                    f"it is used by {', '.join(names)}.",
                    next_step="Keep the version, or delete what uses it first.",
                )
            version.state = _DELETED
            version.deleted_at = self.now()
            self.audit.record(
                "datasets.version_deleted",
                "dataset_version",
                version_id,
                {
                    "dataset": dataset.name[:200],
                    "number": version.number,
                    "digest": version.digest,
                },
                project_id=dataset.project_id,
                session=session,
            )
        self.clean_up()

    def clean_up(self) -> None:
        """Remove the rows of deleted versions that no other version uses.

        It works in small steps. After a stop, the next start or the next deletion goes on.
        """
        with self.session() as session:
            keys = session.scalars(
                select(VersionRecord.key).where(
                    VersionRecord.state == _DELETED,
                    exists().where(MemberRecord.version_key == VersionRecord.key),
                )
            ).all()
        for key in keys:
            while self._clean_step(key):
                pass

    def _clean_step(self, version_key: int) -> bool:
        m = MemberRecord
        with self.session() as session:
            found = session.execute(
                select(m.position, m.rev)
                .where(m.version_key == version_key)
                .order_by(m.position)
                .limit(store.BATCH)
            ).all()
            if not found:
                return False
            session.execute(
                delete(m).where(m.version_key == version_key, m.position <= found[-1].position)
            )
            candidates = {f.rev for f in found}
            newer = aliased(RowRecord)
            while candidates:
                gone = session.execute(
                    select(RowRecord.rev, RowRecord.previous_rev).where(
                        RowRecord.rev.in_(candidates),
                        ~exists().where(m.rev == RowRecord.rev),
                        ~exists().where(newer.previous_rev == RowRecord.rev),
                    )
                ).all()
                revs = [g.rev for g in gone]
                for table in (RowPassage, SketchRecord, TextKeyRecord):
                    session.execute(delete(table).where(table.rev.in_(revs)))
                session.execute(delete(RowRecord).where(RowRecord.rev.in_(revs)))
                candidates = {g.previous_rev for g in gone if g.previous_rev is not None}
            return True

    # Rows

    def iter_rows(self, version_id: str, *, split: Split | None = None) -> Iterator[DatasetRow]:
        with self.session() as session:
            key = self.find(session, version_id)[0].key
        return self._rows(key, split)

    def _rows(self, version_key: int, split: Split | None) -> Iterator[DatasetRow]:
        m = MemberRecord
        query = store.member_query().where(m.version_key == version_key, m.left_out.is_(None))
        if split is not None:
            query = query.where(m.split == split.value)
        position = -1
        while True:
            # A session for each batch, so that a slow reader never blocks the database.
            with self.session() as session:
                rows = store.load(
                    session,
                    session.execute(
                        query.where(m.position > position).order_by(m.position).limit(store.BATCH)
                    ).all(),
                )
            yield from rows
            if len(rows) < store.BATCH:
                return
            position = rows[-1].position

    def list_rows(
        self,
        version_id: str,
        filter: RowFilter | None = None,
        *,
        after: int | None = None,
        limit: int = 50,
    ) -> list[RowEntry]:
        """One page of rows, in order. `after` is the position of the last row before it."""
        m, r = MemberRecord, RowRecord
        wanted = filter or RowFilter()
        query = store.member_query()
        if after is not None:
            query = query.where(m.position > after)
        for column, value in (
            (m.split, wanted.split),
            (r.category, wanted.category),
            (m.check, wanted.check),
            (m.review, wanted.review),
        ):
            if value is not None:
                query = query.where(column == str(value))
        if wanted.synthetic is not None:
            query = query.where(r.synthetic.is_(wanted.synthetic))
        if wanted.left_out is not None:
            query = query.where(
                m.left_out.is_not(None) if wanted.left_out else m.left_out.is_(None)
            )
        if wanted.text:
            # The text is stored as JSON, so the search text has to be written the same way.
            part = json.dumps(wanted.text, ensure_ascii=False)[1:-1]
            query = query.where(
                or_(
                    r.messages.icontains(part, autoescape=True),
                    r.chosen.icontains(part, autoescape=True),
                    r.rejected.icontains(part, autoescape=True),
                )
            )
        with self.session() as session:
            version, _ = self.find(session, version_id)
            found = session.execute(
                query.where(m.version_key == version.key).order_by(m.position).limit(limit)
            ).all()
            rows = store.load(session, found)
            return [
                RowEntry(row=row, left_out=f.left_out) for row, f in zip(rows, found, strict=True)
            ]

    def add_rows(self, version_id: str, rows: Iterable[NewRow]) -> int:
        with self.session() as session:
            version, dataset = self.find_draft(session, version_id)
            key, project_id = version.key, dataset.project_id
        total = 0

        def note(session: Session | None, result: AuditResult) -> None:
            self.audit.record(
                "datasets.rows_added",
                "dataset_version",
                version_id,
                {"row_count": total},
                result=result,
                project_id=project_id,
                session=session,
            )

        batches = iter(batched(rows, store.BATCH))
        batch = next(batches, None)
        try:
            while batch is not None:
                for row in batch:
                    require_valid(row)
                following = next(batches, None)
                with self.session() as session:
                    self.find_draft(session, version_id)
                    written = store.write_rows(session, batch, now=self.now())
                    store.add_members(session, key, batch, written)
                    store.touch(session, key)
                    first = total == 0
                    total += len(batch)
                    # One entry for a small change, and two for one that takes many steps.
                    if following is None:
                        note(session, AuditResult.SUCCEEDED)
                    elif first:
                        note(session, AuditResult.STARTED)
                batch = following
        except BaseException:
            if total:
                note(None, AuditResult.FAILED)
            raise
        self._after_change(version_id)
        return total

    def _after_change(self, version_id: str) -> None:
        """Give new rows a side, and look for overlap (DAT-8, DAT-9).

        A split that is not possible any more is not an error here: the rows stay on the
        training side, and the overlap check then says what is wrong.
        """
        if self.splits.settings(version_id) is not None:
            with contextlib.suppress(SplitNotPossibleError):
                self.splits.split(version_id)
        self.overlaps.check(version_id)

    def _member(self, session: Session, version_key: int, row_id: str) -> Any:
        found = session.execute(
            store.member_query().where(
                MemberRecord.version_key == version_key, RowRecord.row_id == row_id
            )
        ).one_or_none()
        if found is None:
            raise RowNotFoundError(
                "This row is not in this version.",
                next_step="Go back to the table and choose a row that is there.",
            )
        return found

    def write_row(
        self,
        version_id: str,
        *,
        messages: tuple[Message, ...],
        chosen: tuple[Message, ...] = (),
        rejected: tuple[Message, ...] = (),
        category: str | None = None,
        split: Split = Split.TRAIN,
    ) -> None:
        """Add a row that the user typed by hand."""
        self.add_rows(
            version_id,
            [
                NewRow(
                    kind=RowKind.PREFERENCE if chosen or rejected else RowKind.CHAT,
                    messages=messages,
                    chosen=chosen,
                    rejected=rejected,
                    origin=RowOrigin.PERSON,
                    category=category,
                    split=split,
                    written_by=self.user(),
                )
            ],
        )

    def edit_row(
        self,
        version_id: str,
        row_id: str,
        *,
        messages: tuple[Message, ...] | None = None,
        chosen: tuple[Message, ...] | None = None,
        rejected: tuple[Message, ...] | None = None,
        category: str | None = None,
    ) -> DatasetRow:
        """Change the text or the category of a row in a draft. The original is kept.

        The check and the review start again, because they were about the old text.
        """
        with self.session() as session:
            version, dataset = self.find_draft(session, version_id)
            found = self._member(session, version.key, row_id)
            row = store.load(session, [found])[0]
            changed = NewRow(
                kind=row.kind,
                messages=row.messages if messages is None else messages,
                chosen=row.chosen if chosen is None else chosen,
                rejected=row.rejected if rejected is None else rejected,
                tools=row.tools,
                category=row.category if category is None else category,
                split=row.split,
                origin=row.origin,
                purpose=row.purpose,
                synthetic=row.synthetic,
                citations=row.citations,
                teacher=row.teacher,
                written_by=self.user(),
            )
            require_valid(changed)
            if (changed.messages, changed.chosen, changed.rejected, changed.category) == (
                row.messages,
                row.chosen,
                row.rejected,
                row.category,
            ):
                return row
            ((rev, _),) = store.write_rows(
                session,
                [changed],
                now=self.now(),
                row_ids=[row.row_id],
                row_keys=[found.row_key],
                previous=[found.rev],
            )
            session.execute(
                update(MemberRecord)
                .where(
                    MemberRecord.version_key == version.key,
                    MemberRecord.position == row.position,
                )
                .values(
                    rev=rev,
                    check=CheckResult.NOT_CHECKED.value,
                    review=ReviewState.UNREVIEWED.value,
                )
            )
            store.touch(session, version.key)
            self.audit.record(
                "datasets.row_edited",
                "dataset_row",
                row_id,
                {"version_id": version_id},
                project_id=dataset.project_id,
                session=session,
            )
            edited = store.load(session, [self._member(session, version.key, row_id)])[0]
        self._after_change(version_id)
        return edited

    def leave_out(self, version_id: str, row_ids: Sequence[str], reason: LeftOut) -> int:
        """Keep rows out of the version. They stay in the draft and can be put back."""
        return self._set_left_out(version_id, row_ids, reason.value, "datasets.rows_left_out")

    def put_back(self, version_id: str, row_ids: Sequence[str]) -> int:
        return self._set_left_out(version_id, row_ids, None, "datasets.rows_put_back")

    def _set_left_out(
        self, version_id: str, row_ids: Sequence[str], reason: str | None, action: str
    ) -> int:
        with self.session() as session:
            version, dataset = self.find_draft(session, version_id)
            changed = 0
            for batch in batched(row_ids, store.BATCH):
                result = session.execute(
                    update(MemberRecord)
                    .where(
                        MemberRecord.version_key == version.key,
                        MemberRecord.row_key.in_(
                            select(RowRecord.row_key).where(RowRecord.row_id.in_(batch))
                        ),
                    )
                    .values(left_out=reason)
                    .execution_options(synchronize_session=False)
                )
                changed += store.rowcount(result)
            if changed:
                store.touch(session, version.key)
                self.audit.record(
                    action,
                    "dataset_version",
                    version_id,
                    {"row_count": changed, "reason": reason},
                    project_id=dataset.project_id,
                    session=session,
                )
        if changed:
            self._after_change(version_id)
        return changed

    # The trail of a row

    def row_details(self, version_id: str, row_id: str) -> RowDetails:
        """One row with its trail: row, chunk, document, folder."""
        with self.session() as session:
            version, _ = self.find(session, version_id)
            found = self._member(session, version.key, row_id)
            row = store.load(session, [found])[0]
            original = None
            if found.previous_rev is not None:
                original = self._stored_row(session, found.previous_rev, row)
        return RowDetails(
            row=row,
            left_out=found.left_out,
            original=original,
            written=self._written(row),
            steps=self._steps(row),
        )

    @staticmethod
    def _stored_row(session: Session, rev: int, like: DatasetRow) -> DatasetRow | None:
        """A text that no version may hold any more, shown with the place of `like`."""
        stored = session.get(RowRecord, rev)
        if stored is None:
            return None
        columns = store.member_query().selected_columns.keys()
        values = {
            "position": like.position,
            "split": like.split.value,
            "check": CheckResult.NOT_CHECKED.value,
            "review": ReviewState.UNREVIEWED.value,
            "left_out": None,
        }
        record = _Values({c: values[c] if c in values else getattr(stored, c) for c in columns})
        return store.load(session, [record])[0]  # type: ignore[list-item]

    @staticmethod
    def _written(row: DatasetRow) -> str:
        day = "" if row.written_at is None else f" on {row.written_at.date().isoformat()}"
        if row.origin is RowOrigin.PERSON:
            return f"Written by {row.written_by}{day}"
        if row.origin is RowOrigin.TEACHER and row.teacher is not None:
            first = f"Written by the model {row.teacher.model_id}"
        else:
            first = "Imported from a file"
        return first if row.written_by is None else f"{first}, edited by {row.written_by}{day}"

    def _steps(self, row: DatasetRow) -> tuple[TrailStep, ...]:
        if not row.citations:
            return ()
        ids = tuple(dict.fromkeys(c.document_id for c in row.citations))
        documents = {
            d.id: d
            for part in batched(ids, 50)
            for d in self._sources.list_documents(
                DocumentFilter(document_ids=part, states=())
            ).items
        }
        steps = []
        for citation in row.citations:
            try:
                text: str | None = self.curation.get_chunk(citation.chunk_id).text
            except ChunkNotFoundError:
                text = None
            document = documents.get(citation.document_id)
            if document is None or document.state is DocumentState.DELETED:
                state = PassageState.DELETED if text is not None else PassageState.MISSING
                note = (
                    "This document was deleted. Its name, version and digest were copied "
                    "when the row was made."
                )
            elif text is None:
                state = PassageState.MISSING
                note = "The passage is not stored on this computer any more."
            elif str(document.version) != citation.document_version:
                state = PassageState.CHANGED
                note = f"The document now has version {document.version}."
            else:
                state = PassageState.AVAILABLE
                note = ""
            steps.append(TrailStep(**asdict(citation), chunk_text=text, state=state, note=note))
        return tuple(steps)

    def document_uses(self, document_id: str) -> tuple[DocumentUse, ...]:
        m, v = MemberRecord, VersionRecord
        with self.session() as session:
            found = session.execute(
                select(v.id, DatasetRecord.name, v.number, func.count(m.rev.distinct()))
                .join(m, m.version_key == v.key)
                .join(RowPassage, RowPassage.rev == m.rev)
                .join(PassageRow, PassageRow.key == RowPassage.passage_key)
                .join(DatasetRecord, DatasetRecord.id == v.dataset_id)
                .where(
                    PassageRow.document_id == document_id,
                    v.state != _DELETED,
                    m.left_out.is_(None),
                )
                .group_by(v.key, v.id, DatasetRecord.name, v.number)
                .order_by(v.key.desc())
            ).all()
        return tuple(
            DocumentUse(version_id=i, dataset_name=name, number=number, row_count=count)
            for i, name, number, count in found
        )

    # Comparison

    def compare(self, old_version_id: str, new_version_id: str) -> Comparison:
        """Compare two versions and save the result, so that its pages open at once."""
        watch = Stopwatch()
        with self.session() as session:
            old, _ = self.find(session, old_version_id)
            new, _ = self.find(session, new_version_id)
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
                created_at=self.now(),
            )
            session.add(record)
            session.flush()
            key, comparison_id = record.key, record.id
            old_key, new_key = old.key, new.key
            old_count = self._count(session, old)["row_count"]
        counts = Counts()
        with self.session() as reading:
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
                with self.session() as session:
                    session.execute(insert(ComparisonItem), items)
            order_changed = not (counts.added or counts.removed or counts.changed) and (
                version_digest(store.digests(reading, old_key))
                != version_digest(store.digests(reading, new_key))
            )
        with self.session() as session:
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
        return self.get_comparison(comparison_id)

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

    def get_comparison(self, comparison_id: str) -> Comparison:
        with self.session() as session:
            return self._comparison(session, self._find_comparison(session, comparison_id))

    def comparison_rows(
        self, comparison_id: str, change: Change, *, after: int = 0, limit: int = 50
    ) -> list[RowChange]:
        """One page of the rows that differ. `after` is the number of the last one before it."""
        with self.session() as session:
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

    # Overlap

    def check_overlap(
        self, line_id: str, cases: Iterable[TestCase], *, test_set_id: str | None = None
    ) -> OverlapReport:
        return self.overlaps.check_cases(line_id, cases, test_set_id)

    def forget_test_set(self, test_set_id: str) -> None:
        self.overlaps.forget_test_set(test_set_id)

    def require_trainable(self, version_id: str) -> DatasetVersion:
        return self.overlaps.require_trainable(version_id)

    # Export and audience

    def export(
        self, version_id: str, format: ExportFormat, *, splits: Iterable[Split] | None = None
    ) -> DatasetExport:
        version = self.get_version(version_id)
        files = []
        for split in Split if splits is None else splits:
            count = version.rows_by_split.get(split, 0)
            if not count:
                continue
            with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as file:
                for line in jsonl_lines(self.iter_rows(version_id, split=split), format):
                    file.write(line)
                size = file.tell()
                file.seek(0)
                digest = self._artifacts.put(file, "dataset_export")  # type: ignore[arg-type]
            files.append(
                ExportFile(
                    split=split,
                    name=f"{split.value}.jsonl",
                    media_type="application/x-ndjson",
                    digest=digest,
                    size=size,
                    row_count=count,
                )
            )
        self.audit.record(
            "datasets.version_exported",
            "dataset_version",
            version_id,
            {"format": format.value, "row_count": sum(f.row_count for f in files)},
            project_id=version.project_id,
        )
        return DatasetExport(
            version_id=version_id,
            format=format,
            files=tuple(files),
            description={
                "dataset": version.dataset_name,
                "version": version.number,
                "state": version.state.value,
                "digest": version.digest,
                "row_count": version.row_count,
                "synthetic_count": version.synthetic_count,
                "teachers": [asdict(t) for t in version.teachers],
                "created_at": version.created_at.isoformat(),
                "frozen_at": None if version.frozen_at is None else version.frozen_at.isoformat(),
            },
        )

    def open_export(self, digest: str) -> BinaryIO:
        return self._artifacts.open(digest)

    def audience(self, version_id: str) -> Audience:
        """R1 records no permissions, so every document counts as restricted (E11.10, R2)."""
        m = MemberRecord
        with self.session() as session:
            version, _ = self.find(session, version_id)
            names = session.scalars(
                select(PassageRow.document_name)
                .distinct()
                .join(RowPassage, RowPassage.passage_key == PassageRow.key)
                .join(m, and_(m.rev == RowPassage.rev, m.left_out.is_(None)))
                .where(m.version_key == version.key)
                .order_by(PassageRow.document_name)
                .limit(20)
            ).all()
        return Audience(
            version_id=version_id,
            known=False,
            everyone=False,
            groups=(),
            people=(),
            limited_by=tuple(names),
            computed_at=self.now(),
        )


class _Values:
    """Looks like a result row of `store.member_query`."""

    def __init__(self, values: dict[str, Any]) -> None:
        self.__dict__.update(values)
