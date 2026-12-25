"""The `datasets` module: what `nx_engine.contracts.datasets.Datasets` promises, and what
the screens need besides that."""

from __future__ import annotations

import contextlib
import json
import logging
import re
import shutil
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from itertools import batched
from typing import Any, BinaryIO, NamedTuple, cast

from sqlalchemy import Select, delete, exists, func, insert, literal, or_, select, update
from sqlalchemy.orm import Session, aliased

from nx_engine.contracts.catalogue import Catalogue, LicenceDecision, Purpose
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.curation import ChunkNotFoundError, Curation, DatasetUse
from nx_engine.contracts.datasets import (
    TOPIC_VERSION_CHANGED,
    Audience,
    AudienceCheck,
    CheckResult,
    DatasetExport,
    DatasetRow,
    Datasets,
    DatasetsError,
    DatasetVersion,
    DatasetWork,
    DocumentUse,
    ExportFile,
    ExportFormat,
    Message,
    NewRow,
    OverlapCause,
    OverlapReport,
    Preference,
    PreferenceReport,
    ReviewState,
    RowKind,
    RowNotFoundError,
    RowNotValidError,
    RowOrigin,
    RowPurpose,
    Split,
    SupportCounts,
    TeacherRecord,
    TestCase,
    TraceUse,
    VersionFrozenError,
    VersionInUseError,
    VersionNotFoundError,
    VersionNotReadyError,
    VersionState,
)
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.projects import (
    LineEvent,
    LineNotFoundError,
    Outcome,
    Projects,
    Stage,
    Trigger,
    TriggerKind,
)
from nx_engine.contracts.registry import (
    GateChange,
    GateEvidence,
    GateKind,
    GateRequest,
    Gates,
    GateSubject,
    Registry,
)
from nx_engine.contracts.security import Audit, AuditResult, Identity, Security
from nx_engine.contracts.sources import TOPIC_DOCUMENT_CHANGED, Sources
from nx_engine.contracts.training import Training
from nx_engine.core import artifacts, db, events, registry
from nx_engine.core.ids import new_id
from nx_engine.core.jobs import JobState
from nx_engine.core.types import utc_now
from nx_engine.modules.datasets import conversations, store
from nx_engine.modules.datasets.audience_service import Audiences
from nx_engine.modules.datasets.comparing import Comparing
from nx_engine.modules.datasets.comparisons import Comparisons
from nx_engine.modules.datasets.copies import CopiesService
from nx_engine.modules.datasets.digest import version_digest
from nx_engine.modules.datasets.documents import Documents
from nx_engine.modules.datasets.export import EXPORTED, FILE_KINDS, JSON_LINES, write
from nx_engine.modules.datasets.fill import MadeUp, Unanswered
from nx_engine.modules.datasets.imports import Imports, ImportSettings, StoredFile
from nx_engine.modules.datasets.lines import DatasetsOfALine
from nx_engine.modules.datasets.lookup import Lookup
from nx_engine.modules.datasets.mix import MixService, percent, share
from nx_engine.modules.datasets.model_place import ModelPlace, model_place
from nx_engine.modules.datasets.models import (
    AnswerMarkRecord,
    ComparisonItem,
    ComparisonRecord,
    DatasetRecord,
    ImportNoteRecord,
    ImportRecord,
    MadeUpInTestRecord,
    MemberRecord,
    OverlapCheckRecord,
    OverlapRecord,
    PassageRow,
    PreferenceRecord,
    ReviewItemRecord,
    ReviewRecord,
    ReviewSampleRecord,
    RowPassage,
    RowRecord,
    SearchRecord,
    SketchRecord,
    SplitRecord,
    SupportLabelRecord,
    SupportRecord,
    TeacherRow,
    TextKeyRecord,
    UseRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.overlap_service import NEXT_STEP, OverlapService
from nx_engine.modules.datasets.pairs import Pairs
from nx_engine.modules.datasets.preferences import Preferences
from nx_engine.modules.datasets.refusals import Refusals
from nx_engine.modules.datasets.review import Reviews
from nx_engine.modules.datasets.runs import ACTIVE as RUN_ACTIVE
from nx_engine.modules.datasets.runs import RunKind, Runs
from nx_engine.modules.datasets.shared_results import SharedResults
from nx_engine.modules.datasets.shared_review import SharedReviews, Watch
from nx_engine.modules.datasets.split_service import SplitNotPossibleError, SplitService
from nx_engine.modules.datasets.store import LeftOutReason as LeftOutReason
from nx_engine.modules.datasets.support import BY_CHECK, Support, SupportSettings
from nx_engine.modules.datasets.time_limits import DELETED, FILES, VersionKeeper, exported_files
from nx_engine.modules.datasets.token_service import Tokens
from nx_engine.modules.datasets.trail import Trails
from nx_engine.modules.datasets.validate import require_valid
from nx_engine.modules.datasets.worse import WorseAnswers

log = logging.getLogger(__name__)

type SessionFactory = Callable[[], AbstractContextManager[Session]]

_FILE_USE = "datasets.export"
# In a larger draft than this, an edit by hand does not wait for a new split and overlap check
# (proposed). With this many rows, they take about three seconds together with the look for copies.
CHECK_AT_ONCE = 20_000
FIRST_STEP = 10_000
"""How many rows a search looks at first (proposed). It takes more while that is quick."""
LOOK_SECONDS = 1.0
"""After this a search says what it found and where to go on (proposed). Lists open in 2 s."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RowEntry:
    """A line in the table of rows."""

    row: DatasetRow
    left_out: LeftOutReason | None


class RowsAlike(NamedTuple):
    """So many rows of a version have all of this in common."""

    split: str
    category: str | None
    kind: str
    synthetic: bool
    teacher_key: int | None
    check: str
    purpose: str
    rows: int


@dataclass(frozen=True, slots=True, kw_only=True)
class RowPage:
    """The rows that were found so far."""

    entries: list[RowEntry]
    looked_until: int | None
    """Go on after this position. It is None when no more rows can come."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RowFilter:
    split: Split | None = None
    category: str | None = None
    check: CheckResult | None = None
    review: ReviewState | None = None
    synthetic: bool | None = None
    purpose: RowPurpose | None = None
    # Only rows whose document was deleted, excluded or changed since they were made.
    flagged: bool = False
    # True for rows that are left out, False for rows that are in.
    left_out: bool | None = None
    text: str | None = None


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
    # Rows that were left out now, because they resemble conversations for testing.
    for_testing: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class Use:
    kind: str
    id: str
    name: str
    recorded_at: datetime


class ModelNotAllowedError(DatasetsError):
    """The licence gate does not allow this model to write or to choose training data."""

    code = "datasets.model_not_allowed"
    status = 403

    def __init__(self, decision: LicenceDecision) -> None:
        super().__init__(decision.reason, next_step=decision.next_step)
        self.decision = decision


class RowHiddenError(DatasetsError):
    """The row is a blind test case, so nobody may read or change its text here."""

    code = "datasets.row_hidden"
    status = 409


class DatasetsService:
    """See `nx_engine.contracts.datasets.Datasets` for the calls that other modules use."""

    def __init__(
        self,
        *,
        session: SessionFactory,
        reading: SessionFactory,
        audit: Callable[[], Audit],
        curation: Callable[[], Curation],
        sources: Callable[[], Sources],
        evaluation: Callable[[], Evaluation],
        projects: Callable[[], Projects],
        catalogue: Callable[[], Catalogue],
        llm: Callable[[], Llm],
        gates: Callable[[], Gates],
        compute: Callable[[], Compute],
        user: Callable[[], str] = lambda: registry.get(Identity).current().name,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        # `session` writes, one at a time. `reading` only reads, any number at once.
        self.session = session
        self.reading = reading
        # Other modules are asked for when they are needed. Some of them need this one too.
        self._audit = audit
        self._curation = curation
        self._sources = sources
        self._evaluation = evaluation
        self._projects = projects
        self._catalogue = catalogue
        self.llm = llm
        self._gates = gates
        self._compute = compute
        self.user = user
        self.now = now
        self.overlaps = OverlapService(self)
        self.splits = SplitService(self)
        self.comparisons = Comparisons(self)
        self.trails = Trails(self)
        self.runs = Runs(self, llm)
        self.mixes = MixService(self)
        self.pairs = Pairs(self)
        self.made_up = MadeUp(self)
        self.unanswered = Unanswered(self)
        self.lookup = Lookup(self)
        self.refusals = Refusals(self)
        self.support = Support(self)
        self.reviews = Reviews(self)
        self.shared = SharedReviews(self)
        self.shared_results = SharedResults(self)
        self.imports = Imports(self)
        self.documents = Documents(self)
        self.worse = WorseAnswers(self)
        self.preferences = Preferences(self)
        self.copies = CopiesService(self)
        self.comparing = Comparing(self)
        self.audiences = Audiences(self)
        self.tokens = Tokens(self, catalogue, compute)
        self.runs.register(RunKind.PAIRS, self.pairs)
        self.runs.register(RunKind.SUPPORT, self.support)
        self.runs.register(RunKind.WORSE, self.worse)
        self.runs.register(RunKind.MADE_UP, self.made_up)
        self.runs.register(RunKind.UNANSWERED, self.unanswered)
        self.runs.register(RunKind.REFUSALS, self.refusals)
        self.runs.register(RunKind.COMPARE, self.comparing)
        # The counts of drafts, with the `changes` they were counted at.
        self._numbers: dict[tuple[int, str], tuple[int, Any]] = {}
        # Large drafts whose check was asked for and has not begun.
        self._checking: set[str] = set()
        self._check_threads: list[tuple[str, threading.Thread]] = []
        self._checking_lock = threading.Lock()

    @property
    def audit(self) -> Audit:
        return self._audit()

    @property
    def projects(self) -> Projects:
        return self._projects()

    @property
    def curation(self) -> Curation:
        return self._curation()

    @property
    def sources(self) -> Sources:
        return self._sources()

    @property
    def catalogue(self) -> Catalogue:
        return self._catalogue()

    def model_place(self, model_id: str) -> ModelPlace:
        """Where a teacher or a judge would run, and what is missing."""
        return model_place(model_id, self.llm(), self.catalogue, self._compute())

    def hidden_rows(self) -> frozenset[str]:
        """The IDs of rows that are blind test cases now (EVL-2). Ask each time: the list changes.

        Everything a person or an agent can read leaves the text of these rows out. Only the
        calls for other modules, such as `iter_rows` and `check_overlap`, still see it.
        """
        return self._evaluation().hidden_dataset_rows()

    def require_visible(self, row_id: str) -> None:
        """Refuse to work on the text of a blind test case."""
        if row_id in self.hidden_rows():
            raise RowHiddenError(
                "This row is a blind test case, so its text cannot be read or changed.",
                next_step="Take it out of the test set first, or leave it as it is.",
            )

    def draft(self, version_id: str) -> DatasetVersion:
        """The version, when it can still be changed."""
        with self.reading() as session:
            self.find_draft(session, version_id)
        return self.get_version(version_id)

    def require_allowed(
        self, model_id: str, purpose: Purpose, project_id: str, line_id: str | None
    ) -> LicenceDecision:
        """Ask the licence gate. It says no before anything is saved or sent."""
        decision = self.catalogue.licence_check(
            model_id, purpose, project_id=project_id, line_id=line_id
        )
        if not decision.allowed:
            raise ModelNotAllowedError(decision)
        return decision

    def require_writable(self, line_id: str | None) -> None:
        """Refuse a change to the data of an archived model line."""
        if line_id is not None:
            self._projects().require_writable(line_id)

    # Versions

    def find(self, session: Session, version_id: str) -> tuple[VersionRecord, DatasetRecord]:
        found = session.execute(
            select(VersionRecord, DatasetRecord)
            .join(DatasetRecord, DatasetRecord.id == VersionRecord.dataset_id)
            .where(VersionRecord.id == version_id, VersionRecord.state != DELETED)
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
        self.require_writable(dataset.line_id)
        return version, dataset

    def remembered[T](self, version: VersionRecord, what: str, count: Callable[[], T]) -> T:
        """What only the rows of this version decide. It is counted again after each change.

        A version can have millions of rows. To count them takes seconds, and the screens ask for
        the same numbers again and again.
        """
        known = self._numbers.get((version.key, what))
        if known is not None and known[0] == version.changes:
            return cast("T", known[1])
        # A change that comes in between makes `changes` go up, so the next one counts again.
        changes = version.changes
        found = count()
        self._numbers[version.key, what] = (changes, found)
        return found

    def _count(self, session: Session, version: VersionRecord) -> dict[str, Any]:
        if version.summary is not None:
            saved: dict[str, Any] = json.loads(version.summary)
            return saved
        return self.remembered(version, "summary", lambda: self._count_rows(session, version))

    def groups_of_rows(self, session: Session, version: VersionRecord) -> Sequence[RowsAlike]:
        """How many rows are alike in everything that a screen counts.

        One walk through the rows answers all of these questions. Large versions need seconds for it.
        """

        def count() -> list[RowsAlike]:
            m, r = MemberRecord, RowRecord
            alike = (
                m.split,
                r.category,
                r.kind,
                r.synthetic,
                r.teacher_key,
                m.check,
                r.purpose,
            )
            query = (
                select(*alike, func.count())
                .join(r, r.rev == m.rev)
                .where(m.version_key == version.key, m.left_out.is_(None))
                .group_by(*alike)
            )
            return [RowsAlike(*found) for found in session.execute(query)]

        return self.remembered(version, "groups", count)

    def _count_rows(self, session: Session, version: VersionRecord) -> dict[str, Any]:
        m = MemberRecord
        splits: dict[str, int] = {}
        categories: dict[str, int] = {}
        kinds: set[str] = set()
        teacher_keys: set[int] = set()
        rows = synthetic = made_up_in_test = 0
        checks: dict[str, int] = {}
        purposes: dict[str, int] = {}
        for it in self.groups_of_rows(session, version):
            rows += it.rows
            purposes[it.purpose] = purposes.get(it.purpose, 0) + it.rows
            checks[it.check] = checks.get(it.check, 0) + it.rows
            splits[it.split] = splits.get(it.split, 0) + it.rows
            if it.category is not None:
                categories[it.category] = categories.get(it.category, 0) + it.rows
            kinds.add(it.kind)
            synthetic += it.rows if it.synthetic else 0
            made_up_in_test += it.rows if it.synthetic and it.split == Split.TEST.value else 0
            if it.teacher_key is not None:
                teacher_keys.add(it.teacher_key)
        if RowKind.PREFERENCE.value in kinds:
            worse = select(PreferenceRecord.rejected_teacher_key).join(
                m, m.rev == PreferenceRecord.rev
            )
            of_worse = worse.where(m.version_key == version.key, m.left_out.is_(None)).distinct()
            teacher_keys |= {key for key in session.scalars(of_worse) if key is not None}
        teachers = session.scalars(
            select(TeacherRow).where(TeacherRow.key.in_(teacher_keys)).order_by(TeacherRow.key)
        )
        return {
            "row_count": rows,
            "rows_by_split": dict(sorted(splits.items())),
            "rows_by_category": dict(sorted(categories.items())),
            "rows_by_check": dict(sorted(checks.items())),
            "kinds": sorted(kinds),
            "synthetic_count": synthetic,
            "synthetic_in_test": made_up_in_test,
            "rows_by_purpose": dict(sorted(purposes.items())),
            "teachers": [
                {name: getattr(t, name) for name in TeacherRecord.__slots__} for t in teachers
            ],
        }

    def _version(
        self, session: Session, version: VersionRecord, dataset: DatasetRecord
    ) -> DatasetVersion:
        counted = self._count(session, version)
        allowed = self.mixes.allowed(session, version.key)
        return DatasetVersion(
            id=version.id,
            dataset_id=dataset.id,
            dataset_name=dataset.name,
            number=version.number,
            state=VersionState(version.state),
            project_id=dataset.project_id,
            line_id=dataset.line_id,
            created_at=version.created_at,
            row_count=counted["row_count"],
            digest=version.digest,
            frozen_at=version.frozen_at,
            frozen_by=version.frozen_by,
            parent_version_id=version.parent_version_id,
            kinds=tuple(RowKind(k) for k in counted["kinds"]),
            rows_by_split={Split(k): v for k, v in counted["rows_by_split"].items()},
            rows_by_check={CheckResult(k): v for k, v in counted["rows_by_check"].items()},
            rows_by_category=counted["rows_by_category"],
            synthetic_count=counted["synthetic_count"],
            # A version from before E11.5 was frozen without these two.
            synthetic_in_test=counted.get("synthetic_in_test", 0),
            synthetic_in_test_reason=None if allowed is None else allowed.reason,
            rows_by_purpose={
                RowPurpose(k): v for k, v in counted.get("rows_by_purpose", {}).items()
            },
            teachers=tuple(TeacherRecord(**t) for t in counted["teachers"]),
            accepted_overlaps=self.overlaps.kept_reasons(session, version.key),
        )

    def count_rows(self, session: Session, version: VersionRecord) -> int:
        count: int = self._count(session, version)["row_count"]
        return count

    def get_version(self, version_id: str) -> DatasetVersion:
        with self.reading() as session:
            return self._version(session, *self.find(session, version_id))

    def list_versions(
        self, *, project_id: str | None = None, line_id: str | None = None
    ) -> tuple[DatasetVersion, ...]:
        query = (
            select(VersionRecord, DatasetRecord)
            .join(DatasetRecord, DatasetRecord.id == VersionRecord.dataset_id)
            .where(VersionRecord.state != DELETED)
            .order_by(VersionRecord.created_at.desc(), VersionRecord.key.desc())
        )
        if project_id is not None:
            query = query.where(DatasetRecord.project_id == project_id)
        if line_id is not None:
            query = query.where(DatasetRecord.line_id == line_id)
        with self.reading() as session:
            return tuple(self._version(session, v, d) for v, d in session.execute(query).all())

    def create_draft(
        self,
        *,
        project_id: str,
        name: str | None = None,
        line_id: str | None = None,
        parent_version_id: str | None = None,
        without_rows: Collection[str] = (),
    ) -> DatasetVersion:
        now = self.now()
        with self.session() as session:
            parent: VersionRecord | None = None
            if parent_version_id is None:
                if without_rows:
                    raise self._row_missing()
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
            self.require_writable(dataset.line_id)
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
                    m.support_key,
                    m.review,
                    m.review_key,
                    m.kept,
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
                            "support_key",
                            "review",
                            "review_key",
                            "kept",
                            "left_out",
                        ],
                        copied,
                    )
                )
                self._take_out(session, version.key, without_rows)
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
                {
                    "dataset": dataset.name[:200],
                    "number": number,
                    "parent": parent_version_id,
                    "without_rows": len(set(without_rows)),
                },
                project_id=dataset.project_id,
                session=session,
            )
            self.tell(version, dataset, "created")
            return self._version(session, version, dataset)

    def _take_out(self, session: Session, version_key: int, row_ids: Collection[str]) -> None:
        """Take rows out of a draft that nobody has seen yet, so no trace of them stays in it."""
        m, r = MemberRecord, RowRecord
        for batch in batched(dict.fromkeys(row_ids), store.BATCH):
            places = session.scalars(
                select(m.position)
                .join(r, r.rev == m.rev)
                .where(m.version_key == version_key, r.row_id.in_(batch))
            ).all()
            if len(places) != len(batch):
                raise self._row_missing()
            session.execute(
                delete(m)
                .where(m.version_key == version_key, m.position.in_(places))
                .execution_options(synchronize_session=False)
            )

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
        if self.runs.active(session, version.key) is not None:
            found.append(
                Blocker(
                    code="datasets.run_active",
                    detail="A run is still working on this draft.",
                    next_step="Wait until it is done, or cancel it.",
                )
            )
        if self.imports.is_active(session, version.key):
            found.append(
                Blocker(
                    code="datasets.import_active",
                    detail="A file is still being read into this draft.",
                    next_step="Wait until the import is done, or cancel it.",
                )
            )
        waiting = 0
        checks = {it.check for it in self.groups_of_rows(session, version)}
        if CheckResult.NOT_CHECKED.value in checks:
            waiting = self.remembered(
                version, "not checked", lambda: self.support.waiting(session, version.key)
            )
        if waiting:
            rows = "1 row was" if waiting == 1 else f"{waiting:,} rows were"
            found.append(
                Blocker(
                    code="datasets.not_checked",
                    detail=f"{rows} not checked against the documents.",
                    next_step="Run the check on “Checks”.",
                )
            )
        # A person can accept one without a change to the rows, so this is asked each time.
        unanswered = self.mixes.counts_of(session, version).unanswered
        if unanswered and (open_ones := self.lookup.unconfirmed(session, version)):
            rows = "1 question is" if open_ones == 1 else f"{open_ones:,} questions are"
            found.append(
                Blocker(
                    code="datasets.not_confirmed",
                    detail=f"{rows} marked as not in the documents, and neither a judge nor a "
                    "person has confirmed it.",
                    next_step="Check them with a judge on “Checks”, or accept them on “Review”.",
                )
            )
        found += [
            Blocker(code=code, detail=detail, next_step=next_step)
            for code, detail, next_step in (
                *self.mixes.problems(session, version),
                *self.shared_results.problems(session, version),
            )
        ]
        contradictions, unclear = self.copies.open_count(session, version.key)
        if contradictions:
            found.append(
                Blocker(
                    code="datasets.open_contradictions",
                    detail="1 question has answers that contradict each other."
                    if contradictions == 1
                    else f"{contradictions:,} questions have answers that contradict each other.",
                    next_step="Decide on “Copies” which answer stays.",
                )
            )
        if unclear:
            found.append(
                Blocker(
                    code="datasets.answers_differ",
                    detail="1 question has different answers, and nobody has compared them."
                    if unclear == 1
                    else f"{unclear:,} questions have different answers, and nobody has compared "
                    "them.",
                    next_step="Let a judge compare them on “Copies”, or decide yourself.",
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

    def blockers_of(self, version_id: str) -> list[Blocker]:
        with self.reading() as session:
            version, _ = self.find(session, version_id)
            return self.blockers(session, version) if version.state == VersionState.DRAFT else []

    def uses(self, version_id: str) -> list[Use]:
        """What was built on this version. It cannot be deleted while there is something."""
        with self.reading() as session:
            version, _ = self.find(session, version_id)
            return [
                Use(kind=u.user_kind, id=u.user_id, name=u.user_name, recorded_at=u.recorded_at)
                for u in session.scalars(
                    select(UseRecord)
                    .where(UseRecord.version_key == version.key)
                    .order_by(UseRecord.recorded_at)
                )
            ]

    def freeze_or_find(self, version_id: str) -> FreezeResult:
        """Freeze a draft, or point to a version that has the same content already.

        The slow part only reads. The change itself is one short write at the end, so a
        stop at any moment leaves a draft.
        """
        # A check after an import still changes the draft: it gives the new rows a side.
        self.wait_for_checks(version_id)
        for_testing = conversations.leave_out(self, version_id)
        self.copies.check(version_id)
        self.overlaps.check(version_id)
        self.lookup.forget_old(version_id)
        with self.reading() as session:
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
                    version=self._version(session, twin[0], twin[1]),
                    already_there=True,
                    for_testing=for_testing,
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
            self.tell(version, dataset, "frozen")
            self.log_work(version, dataset, "Dataset frozen", Outcome.SUCCEEDED)
            return FreezeResult(
                version=self._version(session, version, dataset),
                already_there=False,
                for_testing=for_testing,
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
        with self.reading() as session:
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

    def delete_version(self, version_id: str, *, although_in_use: bool = False) -> None:
        with self.session() as session:
            version, dataset = self.find(session, version_id)
            files, project_id = exported_files(version), dataset.project_id
            self.remove_unused(session, version, dataset, although_in_use=although_in_use)
        self.clean_up()
        self.drop_files(files, project_id)

    def drop_files(self, digests: Iterable[str], project_id: str) -> None:
        """Delete exported files at once. Unused ones would go by themselves, but days later."""
        for digest in digests:
            with contextlib.suppress(artifacts.FileInUseError, OSError):
                artifacts.delete(digest, project_id=project_id)

    def remove_unused(
        self,
        session: Session,
        version: VersionRecord,
        dataset: DatasetRecord,
        *,
        although_in_use: bool = False,
    ) -> None:
        """As `remove`, but not while something uses it. Only a person may decide otherwise."""
        uses = session.scalars(
            select(UseRecord)
            .where(UseRecord.version_key == version.key)
            .order_by(UseRecord.recorded_at)
        ).all()
        if uses and not although_in_use:
            raise VersionInUseError(
                f"Version {version.number} of “{dataset.name}” cannot be deleted, because "
                f"it is used by {', '.join(use.user_name for use in uses)}.",
                next_step="Keep the version, or delete what uses it first.",
            )
        self.remove(session, version, dataset, uses)

    def remove(
        self,
        session: Session,
        version: VersionRecord,
        dataset: DatasetRecord,
        uses: Sequence[UseRecord] = (),
    ) -> None:
        """Mark a version as deleted. Call `clean_up` after the session, which removes its rows."""
        for format in ExportFormat:
            for split in Split:
                artifacts.release(_FILE_USE, f"{version.id} {format.value} {split.value}")
        version.state = DELETED
        version.deleted_at = self.now()
        # They hold pieces of the data.
        session.execute(
            delete(ImportNoteRecord).where(
                ImportNoteRecord.import_key.in_(
                    select(ImportRecord.key).where(ImportRecord.version_key == version.key)
                )
            )
        )
        self.audit.record(
            "datasets.version_deleted",
            "dataset_version",
            version.id,
            {
                "dataset": dataset.name[:200],
                "number": version.number,
                "digest": version.digest,
                "used_by_count": len(uses),
                "used_by": ", ".join(f"{use.user_kind} {use.user_id}" for use in uses),
            },
            project_id=dataset.project_id,
            session=session,
        )
        self.tell(version, dataset, "deleted")

    def clean_up(self) -> None:
        """Remove the rows of deleted versions that no other version uses.

        It works in small steps. After a stop, the next start or the next deletion goes on.
        On the team server, a row that no version uses belongs to no project, so nobody would
        see it. That is why this looks at the whole server.
        """
        with registry.get(Identity).whole_server():
            self._clean_all()

    def _clean_all(self) -> None:
        with self.reading() as session:
            keys = session.scalars(
                select(VersionRecord.key).where(
                    VersionRecord.state == DELETED,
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
            samples = select(ReviewSampleRecord.key).where(
                ReviewSampleRecord.version_key == version_key
            )
            session.execute(
                delete(ReviewItemRecord).where(ReviewItemRecord.sample_key.in_(samples))
            )
            session.execute(
                delete(ReviewSampleRecord).where(ReviewSampleRecord.version_key == version_key)
            )
            self.shared.forget(session, version_key)
            for about in (MadeUpInTestRecord, OverlapRecord, OverlapCheckRecord):
                session.execute(delete(about).where(about.version_key == version_key))
            c = ComparisonRecord
            compared = or_(c.old_key == version_key, c.new_key == version_key)
            session.execute(
                delete(ComparisonItem).where(
                    ComparisonItem.comparison_key.in_(select(c.key).where(compared))
                )
            )
            session.execute(delete(c).where(compared))
            self.copies.forget(session, version_key)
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
                d = ReviewRecord
                session.execute(delete(d).where(or_(d.rev.in_(revs), d.new_rev.in_(revs))))
                for table in (
                    RowPassage,
                    SketchRecord,
                    AnswerMarkRecord,
                    TextKeyRecord,
                    SupportRecord,
                    SupportLabelRecord,
                    PreferenceRecord,
                    SearchRecord,
                ):
                    session.execute(delete(table).where(table.rev.in_(revs)))
                session.execute(delete(RowRecord).where(RowRecord.rev.in_(revs)))
                candidates = {g.previous_rev for g in gone if g.previous_rev is not None}
            return True

    # Rows

    def iter_rows(
        self,
        version_id: str,
        *,
        split: Split | None = None,
        document_id: str | None = None,
        chunk_id: str | None = None,
        after: int | None = None,
    ) -> Iterator[DatasetRow]:
        with self.reading() as session:
            key = self.find(session, version_id)[0].key
        m = MemberRecord
        query = store.member_query().where(m.version_key == key, m.left_out.is_(None))
        if split is not None:
            query = query.where(m.split == split.value)
        if document_id is not None or chunk_id is not None:
            cited = select(RowPassage.rev).join(
                PassageRow, PassageRow.key == RowPassage.passage_key
            )
            if document_id is not None:
                cited = cited.where(PassageRow.document_id == document_id)
            if chunk_id is not None:
                cited = cited.where(PassageRow.chunk_id == chunk_id)
            query = query.where(m.rev.in_(cited))
        return self._rows(query, -1 if after is None else after)

    def _rows(self, query: Select[*tuple[Any, ...]], position: int) -> Iterator[DatasetRow]:
        m = MemberRecord
        while True:
            # A session for each batch, so that a slow reader never blocks the database.
            with self.reading() as session:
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
        entries: list[RowEntry] = []
        while len(entries) < limit:
            page = self.find_rows(version_id, filter, after=after, limit=limit - len(entries))
            entries += page.entries
            if page.looked_until is None:
                break
            after = page.looked_until
        return entries

    def find_rows(
        self,
        version_id: str,
        filter: RowFilter | None = None,
        *,
        after: int | None = None,
        limit: int = 50,
    ) -> RowPage:
        """What a search finds in about `LOOK_SECONDS`, and where the next one goes on.

        A version can have millions of rows, and a text can be in the last one. So it looks at
        one piece of the version after the other, instead of making the person wait for all.
        """
        m = MemberRecord
        wanted = filter or RowFilter()
        query = self._matching(wanted)
        hidden = self.hidden_rows() if wanted.text else frozenset()
        entries: list[RowEntry] = []
        position, step = -1 if after is None else after, FIRST_STEP
        started = time.monotonic()
        with self.reading() as session:
            version, _ = self.find(session, version_id)
            query = query.where(m.version_key == version.key).order_by(m.position)
            if wanted.flagged:
                passages = self.documents.passages(session, version.key)
                if not passages:
                    return RowPage(entries=[], looked_until=None)
                query = query.where(
                    m.rev.in_(select(RowPassage.rev).where(RowPassage.passage_key.in_(passages)))
                )
            last = session.scalar(select(func.max(m.position)).where(m.version_key == version.key))
            while last is not None and position < last:
                before = time.monotonic()
                # One more than asked for says whether there is another page.
                asked = limit + 1 - len(entries)
                found = session.execute(
                    query.where(m.position > position, m.position <= position + step).limit(asked)
                ).all()
                entries += [
                    RowEntry(row=row, left_out=f.left_out)
                    for row, f in zip(store.load(session, found), found, strict=True)
                    # A search that finds a blind case would tell what is in it.
                    if row.row_id not in hidden
                ]
                if len(entries) > limit:
                    entries = entries[:limit]
                    return RowPage(entries=entries, looked_until=entries[-1].row.position)
                position = found[-1].position if len(found) == asked else position + step
                now = time.monotonic()
                if now - started > LOOK_SECONDS:
                    break
                if now - before < LOOK_SECONDS / 10:
                    step *= 2
        more = last is not None and position < last
        return RowPage(entries=entries, looked_until=position if more else None)

    @staticmethod
    def _matching(wanted: RowFilter) -> Select[*tuple[Any, ...]]:
        m, r = MemberRecord, RowRecord
        query = store.member_query()
        for column, value in (
            (m.split, wanted.split),
            (r.category, wanted.category),
            (m.check, wanted.check),
            (m.review, wanted.review),
            (r.purpose, wanted.purpose),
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
        return query

    def add_rows(self, version_id: str, rows: Iterable[NewRow]) -> int:
        with self.reading() as session:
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
                    self.append(session, key, batch)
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
        self.after_change(version_id)
        return total

    def append(
        self,
        session: Session,
        version_key: int,
        rows: Sequence[NewRow],
        import_key: int | None = None,
        written_at: datetime | None = None,
    ) -> list[tuple[int, NewRow]]:
        """Add checked rows to a draft in the given session. Call `after_change` at the end.

        Returns the rows with their `rev`."""
        written = store.write_rows(
            session, rows, now=self.now(), import_key=import_key, written_at=written_at
        )
        store.add_members(session, version_key, rows, written)
        numbered = [(rev, row) for (rev, _), row in zip(written, rows, strict=True)]
        store.write_reasons(session, numbered)
        self.preferences.leave_out_same(session, version_key, numbered)
        store.touch(session, version_key)
        return numbered

    def after_change(self, version_id: str) -> None:
        """Bring a draft in order after its rows changed (DAT-2, DAT-6, DAT-8, DAT-9).

        It limits the pairs of a prompt, applies the decisions about contradictions, gives new
        rows a side, and looks for copies and overlap.

        A split that is not possible any more is not an error here: the rows stay on the
        training side, and the overlap check then says what is wrong.
        """
        self.preferences.apply_limit(version_id)
        self.copies.check(version_id)
        if self.splits.settings(version_id) is not None:
            with contextlib.suppress(SplitNotPossibleError):
                self.splits.split(version_id)
        self.overlaps.check(version_id)
        if self.get_version(version_id).row_count > CHECK_AT_ONCE:
            self.blockers_of(version_id)  # Count now, so that the next screen need not wait.

    def after_edit(self, version_id: str) -> None:
        """The same after a change by hand, but nobody waits for it in a very large draft.

        The check then runs in the background. A freeze waits for its result.
        """
        if self.get_version(version_id).row_count <= CHECK_AT_ONCE:
            self.after_change(version_id)
        else:
            self.check_in_background(version_id)

    def check_in_background(self, version_id: str) -> None:
        """`after_change` in a thread of its own. Several calls in a row need only one."""
        with self._checking_lock:
            waiting = version_id in self._checking
            self._checking.add(version_id)
        if not waiting:
            thread = threading.Thread(
                target=self._check_later, args=(version_id,), name="datasets-check", daemon=True
            )
            with self._checking_lock:
                alive = [it for it in self._check_threads if it[1].is_alive()]
                # Started inside the lock, because nobody can wait for a thread before its start.
                thread.start()
                self._check_threads = [*alive, (version_id, thread)]

    def wait_for_checks(self, version_id: str | None = None) -> None:
        """Wait until the checks in the background are done, of one version or of all."""
        with self._checking_lock:
            threads = [thread for one, thread in self._check_threads if version_id in (None, one)]
        for thread in threads:
            thread.join(60)

    def _check_later(self, version_id: str) -> None:
        with self._checking_lock:
            # An edit from now on starts another check, because this one may not see it.
            self._checking.discard(version_id)
        try:
            self.after_change(version_id)
        except DatasetsError:
            pass  # The version was deleted in the meantime.
        except Exception:
            # The check stays marked as out of date, so a freeze runs it again.
            log.exception("The overlap check of a large draft stopped because of an error.")

    def member(self, session: Session, version_key: int, row_id: str) -> Any:
        found = session.execute(
            store.member_query().where(
                MemberRecord.version_key == version_key, RowRecord.row_id == row_id
            )
        ).one_or_none()
        if found is None:
            raise self._row_missing()
        return found

    @staticmethod
    def _row_missing() -> RowNotFoundError:
        return RowNotFoundError(
            "This row is not in this version.",
            next_step="Go back to the table and choose a row that is there.",
        )

    def write_row(
        self,
        version_id: str,
        *,
        messages: tuple[Message, ...],
        chosen: tuple[Message, ...] = (),
        rejected: tuple[Message, ...] = (),
        category: str | None = None,
        split: Split = Split.TRAIN,
        preference: Preference | None = None,
    ) -> None:
        """Add a row that the user typed by hand. A pair has to say why one answer is better."""
        is_pair = bool(chosen or rejected)
        if is_pair and not (preference and preference.reason):
            raise RowNotValidError(
                "The pair does not say why the better answer is better.",
                next_step="Give the reason in one sentence.",
            )
        self.add_rows(
            version_id,
            [
                NewRow(
                    kind=RowKind.PREFERENCE if is_pair else RowKind.CHAT,
                    messages=messages,
                    chosen=chosen,
                    rejected=rejected,
                    origin=RowOrigin.PERSON,
                    category=category,
                    split=split,
                    written_by=self.user(),
                    preference=preference,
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
        reason: str | None = None,
        harmful: bool | None = None,
    ) -> DatasetRow:
        """Change the text or the category of a row in a draft. The original is kept.

        `reason` and `harmful` are for a preference row: why its better answer is better, and
        whether the worse one has harmful content. With another text, the check and the review
        start again. Nothing else changes them.
        """
        self.require_visible(row_id)
        with self.session() as session:
            version, dataset = self.find_draft(session, version_id)
            found = self.member(session, version.key, row_id)
            if not self.write_edit(
                session,
                version,
                found,
                messages=messages,
                chosen=chosen,
                rejected=rejected,
                category=category,
                reason=reason,
                harmful=harmful,
            ):
                return store.load(session, [found])[0]
            store.touch(session, version.key)
            self.audit.record(
                "datasets.row_edited",
                "dataset_row",
                row_id,
                {"version_id": version_id},
                project_id=dataset.project_id,
                session=session,
            )
            edited = store.load(session, [self.member(session, version.key, row_id)])[0]
        self.after_edit(version_id)
        return edited

    def write_edit(
        self,
        session: Session,
        version: VersionRecord,
        found: Any,
        *,
        messages: tuple[Message, ...] | None = None,
        chosen: tuple[Message, ...] | None = None,
        rejected: tuple[Message, ...] | None = None,
        category: str | None = None,
        reason: str | None = None,
        harmful: bool | None = None,
    ) -> bool:
        """Give a member of a draft a new text. False when nothing is different."""
        row = store.load(session, [found])[0]
        said = row.preference
        if said is not None:
            said = replace(
                said,
                reason=said.reason if reason is None else reason.strip() or None,
                harmful=said.harmful if harmful is None else harmful,
            )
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
            preference=said,
            trace_id=row.trace_id,
        )
        require_valid(changed)
        same_text = (changed.messages, changed.chosen, changed.rejected) == (
            row.messages,
            row.chosen,
            row.rejected,
        )
        if same_text and (changed.category, said) == (row.category, row.preference):
            return False
        keeps_writer = said is not None and (changed.messages, changed.chosen) == (
            row.messages,
            row.chosen,
        )
        if keeps_writer:
            # The writer of a pair is the one of its better answer, and that did not change.
            changed = replace(changed, written_by=row.written_by)
        ((rev, _),) = store.write_rows(
            session,
            [changed],
            now=self.now(),
            written_at=row.written_at if keeps_writer else None,
            row_ids=[row.row_id],
            row_keys=[found.row_key],
            previous=[found.rev],
            import_key=found.import_key,
        )
        session.execute(
            update(MemberRecord)
            .where(
                MemberRecord.version_key == version.key,
                MemberRecord.position == row.position,
            )
            .values(rev=rev, **({} if same_text else store.FRESH))
        )
        store.write_reasons(session, [(rev, changed)])
        self.lookup.copy(session, found.rev, rev, same_text=same_text)
        if not same_text and found.left_out in BY_CHECK:
            # The new text deserves a new check.
            session.execute(
                update(MemberRecord)
                .where(
                    MemberRecord.version_key == version.key,
                    MemberRecord.position == row.position,
                )
                .values(left_out=None)
            )
        if not same_text:
            self.preferences.leave_out_same(session, version.key, [(rev, changed)])
        return True

    def leave_out(self, version_id: str, row_ids: Sequence[str], reason: LeftOutReason) -> int:
        """Keep rows out of the version. They stay in the draft and can be put back."""
        changed = self.set_left_out(version_id, row_ids, reason, by_person=True)
        if changed:
            self.after_edit(version_id)
        return changed

    def put_back(self, version_id: str, row_ids: Sequence[str]) -> int:
        """Take rows into the version again.

        For a row that a check, the limit for a prompt or a decision left out, this is the
        decision of a person that it is good. None of them leaves it out again. A row that a
        reviewer rejected can be reviewed again.
        """
        changed = self.set_left_out(version_id, row_ids, None, by_person=True)
        if changed:
            self.after_edit(version_id)
        return changed

    def set_left_out(
        self,
        version_id: str,
        row_ids: Sequence[str],
        reason: LeftOutReason | None,
        *,
        by_person: bool = False,
    ) -> int:
        """Leave rows out, or put them back when `reason` is None. Call `after_edit` when all is
        done. `by_person` means that no check leaves a row out again that comes back."""
        with self.session() as session:
            version, dataset = self.find_draft(session, version_id)
            changed = 0
            for batch in batched(row_ids, store.BATCH):
                these = (
                    MemberRecord.version_key == version.key,
                    MemberRecord.row_key.in_(
                        select(RowRecord.row_key).where(RowRecord.row_id.in_(batch))
                    ),
                )
                if reason is None and by_person:
                    m = MemberRecord
                    for was, values in (
                        (LeftOutReason.NOT_SUPPORTED, {"kept": True}),
                        (LeftOutReason.NOT_BETTER, {"kept": True}),
                        (LeftOutReason.ANSWERED, {"kept": True}),
                        (LeftOutReason.PROMPT_LIMIT, {"kept": True}),
                        (LeftOutReason.CONTRADICTS, {"kept": True}),
                        # It waits for another decision.
                        (LeftOutReason.REJECTED, {"review": "unreviewed", "review_key": None}),
                    ):
                        session.execute(
                            update(m)
                            .where(*these, m.left_out == was.value)
                            .values(values)
                            .execution_options(synchronize_session=False)
                        )
                result = session.execute(
                    update(MemberRecord)
                    .where(*these)
                    .values(left_out=None if reason is None else reason.value)
                    .execution_options(synchronize_session=False)
                )
                changed += store.rowcount(result)
            if changed:
                store.touch(session, version.key)
                self.audit.record(
                    "datasets.rows_put_back" if reason is None else "datasets.rows_left_out",
                    "dataset_version",
                    version_id,
                    {"row_count": changed, "reason": reason},
                    project_id=dataset.project_id,
                    session=session,
                )
        return changed

    def document_uses(self, document_id: str) -> tuple[DocumentUse, ...]:
        m, v = MemberRecord, VersionRecord
        with self.reading() as session:
            found = session.execute(
                select(v.id, DatasetRecord.name, v.number, func.count(m.rev.distinct()))
                .join(m, m.version_key == v.key)
                .join(RowPassage, RowPassage.rev == m.rev)
                .join(PassageRow, PassageRow.key == RowPassage.passage_key)
                .join(DatasetRecord, DatasetRecord.id == v.dataset_id)
                .where(
                    PassageRow.document_id == document_id,
                    v.state != DELETED,
                    m.left_out.is_(None),
                )
                .group_by(v.key, v.id, DatasetRecord.name, v.number)
                .order_by(v.key.desc())
            ).all()
        return tuple(
            DocumentUse(version_id=i, dataset_name=name, number=number, row_count=count)
            for i, name, number, count in found
        )

    def trace_uses(self, trace_ids: Collection[str]) -> tuple[TraceUse, ...]:
        m, r, v = MemberRecord, RowRecord, VersionRecord
        found: list[TraceUse] = []
        asked = sorted(set(trace_ids))
        with self.reading() as session:
            for start in range(0, len(asked), store.BATCH):
                found += (
                    TraceUse(trace_id=trace_id, version_id=version_id, row_id=row_id)
                    for trace_id, version_id, row_id in session.execute(
                        select(r.trace_id, v.id, r.row_id)
                        .join(m, m.rev == r.rev)
                        .join(v, v.key == m.version_key)
                        .where(
                            r.trace_id.in_(asked[start : start + store.BATCH]),
                            v.state != DELETED,
                            m.left_out.is_(None),
                        )
                        .order_by(v.key.desc(), m.position)
                    )
                    if trace_id is not None
                )
        return tuple(found)

    # What other modules ask

    def start_support_check(self, version_id: str, *, model_id: str | None = None) -> str:
        return self.support.start(version_id, SupportSettings(model_id=model_id)).id

    def start_pairs(
        self, version_id: str, *, chunk_ids: Sequence[str], like_version_id: str
    ) -> str:
        return self.pairs.start_like(version_id, chunk_ids, like_version_id).id

    def work(self, run_id: str) -> DatasetWork:
        run = self.runs.get(run_id)
        return DatasetWork(
            state=JobState(run.state),
            done=run.done,
            total=run.total,
            problem=run.reason,
            next_step=run.next_step,
        )

    def support_result(self, version_id: str) -> SupportCounts:
        status = self.support.status(version_id)
        runs = [r for r in self.runs.of_version(version_id) if r.kind is RunKind.SUPPORT]
        last = runs[0] if runs else None
        return SupportCounts(
            version_id=version_id,
            results=status.results,
            waiting=status.waiting,
            left_out=status.rejected,
            without_passage=status.without_passage,
            is_running=last is not None and last.state in RUN_ACTIVE,
            # A check that only waits for its model has not stopped.
            problem=last.reason if last and last.state not in RUN_ACTIVE else None,
            next_step=last.next_step if last and last.state not in RUN_ACTIVE else None,
        )

    def preference_report(self, version_id: str) -> PreferenceReport:
        return self.preferences.report(version_id)

    def log_work(
        self,
        version: VersionRecord,
        dataset: DatasetRecord,
        what: str,
        outcome: Outcome,
        *,
        run_id: str | None = None,
        job_id: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Add an entry to the run log of the model line (WS-5)."""
        if dataset.line_id is None:
            return
        # The line can be gone when the end of a run comes in.
        with contextlib.suppress(LineNotFoundError):
            self._projects().log(
                dataset.line_id,
                LineEvent(
                    stage=Stage.BUILD_DATASET,
                    summary=f"{what}: “{dataset.name[:200]}” version {version.number}",
                    trigger=Trigger(kind=TriggerKind.USER, name=self.user()),
                    outcome=outcome,
                    run_id=run_id,
                    job_id=job_id,
                    result_path=f"/datasets/versions/{version.id}",
                    reason=reason,
                ),
            )

    def tell(self, version: VersionRecord, dataset: DatasetRecord, action: str) -> None:
        """Let other modules and the screens know that a version changed."""
        events.publish(
            TOPIC_VERSION_CHANGED,
            {
                "version_id": version.id,
                "project_id": dataset.project_id,
                "line_id": dataset.line_id,
                "action": action,
            },
        )

    # Overlap

    def find_test_overlaps(self, line_id: str, rows: Sequence[NewRow]) -> dict[int, OverlapCause]:
        return self.overlaps.find_test_overlaps(line_id, rows)

    def check_overlap(
        self, line_id: str, cases: Iterable[TestCase], *, test_set_id: str | None = None
    ) -> OverlapReport:
        return self.overlaps.check_cases(line_id, cases, test_set_id)

    def forget_test_set(self, test_set_id: str) -> None:
        self.overlaps.forget_test_set(test_set_id)

    def require_trainable(self, version_id: str, *, ask: bool = True) -> DatasetVersion:
        version = self.overlaps.require_trainable(version_id)
        self.preferences.require_enough(version)
        if ask:
            self._gates().require(self._question(version))
        return version

    def require_teacher(
        self, version_id: str, model_id: str, purpose: Purpose, work: str, steps: int | None = None
    ) -> None:
        """Ask a person before a model writes or scores training data (REG-4). A yes holds for the
        project and for the terms of today, so the next run with this model starts at once."""
        version = self.get_version(version_id)
        terms = self.catalogue.licence_check(
            model_id,
            purpose,
            project_id=version.project_id,
            line_id=version.line_id,
            only_look=True,
        )
        name = f"“{version.dataset_name}”, version {version.number}"
        self._gates().require(
            GateRequest(
                kind=GateKind.TEACHER,
                project_id=version.project_id,
                title=f"Let {model_id} write training data"
                if purpose is Purpose.TEACHER
                else f"Let {model_id} judge training data",
                subjects=(
                    GateSubject(
                        type="model",
                        id=model_id,
                        name=model_id,
                        version=f"{purpose.value}, terms {terms.terms_version or 'unknown'}",
                    ),
                ),
                evidence=(
                    GateEvidence(
                        label="Licence",
                        value=terms.reason,
                        is_ok=terms.allowed,
                        screen_path=f"/catalogue/models/{model_id}",
                    ),
                    GateEvidence(label="First work", value=f"{work}, for {name}"),
                    GateEvidence(
                        label="Steps of this work",
                        value="Not known yet" if steps is None else f"{steps:,}",
                    ),
                ),
                screen_path=f"/datasets/versions/{version_id}",
            )
        )

    def _question(self, version: DatasetVersion) -> GateRequest:
        """What a person sees before a version may be used for training (REG-4)."""
        before = None
        if version.parent_version_id is not None:
            # The version before can be deleted.
            with contextlib.suppress(VersionNotFoundError):
                before = self.get_version(version.parent_version_id)
        name = f"“{version.dataset_name}”, version {version.number}"
        kept = len(version.accepted_overlaps)
        with self.reading() as session:
            plan = self.mixes.plan(session, self.find(session, version.id)[0])
        most_made_up = plan.settings.most_made_up
        flagged = self.documents.of_version(version.id).row_count
        return GateRequest(
            kind=GateKind.DATASET,
            project_id=version.project_id,
            line_id=version.line_id,
            title=f"Use {name}, for training",
            subjects=(
                GateSubject(
                    type="dataset_version",
                    id=version.id,
                    name=name,
                    version=version.digest or "",
                ),
            ),
            changes=(
                GateChange(
                    what="Rows",
                    before=None if before is None else f"{before.row_count:,}",
                    after=f"{version.row_count:,}",
                ),
                *(
                    GateChange(
                        what=f"{split.value.capitalize()} rows",
                        before=None
                        if before is None
                        else f"{before.rows_by_split.get(split, 0):,}",
                        after=f"{version.rows_by_split.get(split, 0):,}",
                    )
                    for split in Split
                ),
            ),
            evidence=(
                GateEvidence(
                    label="Rows whose passages support the answer",
                    value=f"{version.rows_by_check.get(CheckResult.PASSED, 0):,} of "
                    f"{version.row_count:,}",
                ),
                GateEvidence(
                    label="Reasons given to keep an overlap of training and test data",
                    value=str(kept),
                    is_ok=kept == 0,
                ),
                GateEvidence(
                    label="Rows whose document was deleted, excluded or changed since",
                    value=str(flagged),
                    is_ok=flagged == 0,
                ),
                GateEvidence(
                    label="Made-up rows",
                    value=f"{version.synthetic_count:,} "
                    f"({percent(version.synthetic_count, version.row_count)})",
                    is_ok=share(version.synthetic_count, version.row_count) <= most_made_up,
                ),
                GateEvidence(
                    label="Made-up rows in the test data",
                    value="0"
                    if not version.synthetic_in_test
                    else f"{version.synthetic_in_test:,}, allowed because: "
                    f"{version.synthetic_in_test_reason}",
                    is_ok=not version.synthetic_in_test,
                ),
                GateEvidence(
                    label="Teacher models",
                    value=", ".join(sorted({t.model_id for t in version.teachers})) or "none",
                ),
            ),
            screen_path=f"/datasets/versions/{version.id}",
        )

    # Export and audience

    def export(
        self, version_id: str, format: ExportFormat, *, splits: Iterable[Split] | None = None
    ) -> DatasetExport:
        version = self.get_version(version_id)
        hidden = self.hidden_rows()
        kind = FILE_KINDS.get(format, JSON_LINES)
        blind = 0
        made_up: dict[str, list[int]] = {}
        files = []
        for split in Split if splits is None else splits:
            count = 0
            name = f"{split.value}.{kind.ending}"

            def shown(split: Split = split, name: str = name) -> Iterator[DatasetRow]:
                nonlocal count, blind
                for row in self.iter_rows(version_id, split=split):
                    if row.row_id in hidden:
                        blind += 1
                    else:
                        count += 1
                        if row.synthetic:
                            made_up.setdefault(name, []).append(count)
                        yield row

            if not version.rows_by_split.get(split, 0):
                continue
            with tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as file:
                write(shown(), format, cast(BinaryIO, file))
                if not count:
                    continue
                size = file.tell()
                file.seek(0)
                digest = artifacts.put(
                    cast(BinaryIO, file), EXPORTED, size=size, project_id=version.project_id
                )
            files.append(
                ExportFile(
                    split=split,
                    name=name,
                    media_type=kind.media_type,
                    digest=digest,
                    size=size,
                    row_count=count,
                )
            )
        # As long as the version is there. The files of a draft go away after some days, because
        # the next export of the draft will have other rows. When the user uploaded the same
        # content before, the store calls it an upload, and only its use says that it is an export.
        frozen = version.state is VersionState.FROZEN
        kept = [
            f
            for f in files
            if frozen or artifacts.get(f.digest, project_id=version.project_id).kind != EXPORTED
        ]
        if kept:
            with self.session() as session:
                record = self.find(session, version_id)[0]
                if frozen:
                    # So that nothing has to look for them when the version is deleted for good.
                    summary = json.loads(record.summary or "{}")
                    names = {part.digest: part.name for part in kept}
                    summary[FILES] = {**summary.get(FILES, {}), **names}
                    record.summary = json.dumps(summary, ensure_ascii=False)
                for part in kept:
                    artifacts.use(
                        part.digest,
                        _FILE_USE,
                        f"{version_id} {format.value} {part.split.value}",
                        label=f"{version.dataset_name}, version {version.number}",
                        file_name=part.name,
                        project_id=version.project_id,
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
                "blind_rows_left_out": blind,
                "synthetic_count": version.synthetic_count,
                # Most formats for training have no field for this mark.
                "synthetic_rows": {name: numbers for name, numbers in made_up.items()},
                "synthetic_rows_note": "Numbers of the made-up rows in each file, counted from 1 "
                "without a header.",
                "synthetic_in_test": version.synthetic_in_test,
                "synthetic_in_test_reason": version.synthetic_in_test_reason,
                "teachers": [asdict(t) for t in version.teachers],
                "kept_overlap_reasons": list(version.accepted_overlaps),
                "sources": self._origins(version_id),
                "note": "Before you train a model with this data, check the licence of each "
                "source and the terms of each teacher. This is not legal advice.",
                "created_at": version.created_at.isoformat(),
                "frozen_at": None if version.frozen_at is None else version.frozen_at.isoformat(),
            },
        )

    def _origins(self, version_id: str) -> list[dict[str, Any]]:
        """Where the rows come from: imported files with what allows their use, and documents."""
        m, r, i = MemberRecord, RowRecord, ImportRecord
        with self.reading() as session:
            key = self.find(session, version_id)[0].key
            mine = (m.version_key == key, m.left_out.is_(None))
            files = session.execute(
                select(i.file_name, i.file_digest, i.settings, func.count())
                .join(r, r.import_key == i.key)
                .join(m, m.rev == r.rev)
                .where(*mine)
                .group_by(i.key, i.file_name, i.file_digest, i.settings)
                .order_by(i.key)
            ).all()
            documents = session.execute(
                select(
                    PassageRow.document_name,
                    PassageRow.document_version,
                    PassageRow.document_digest,
                    func.count(m.rev.distinct()),
                )
                .join(RowPassage, RowPassage.passage_key == PassageRow.key)
                .join(m, m.rev == RowPassage.rev)
                .where(*mine)
                .group_by(
                    PassageRow.document_id,
                    PassageRow.document_name,
                    PassageRow.document_version,
                    PassageRow.document_digest,
                )
                .order_by(PassageRow.document_name)
            ).all()
        out: list[dict[str, Any]] = []
        for name, digest, settings, count in files:
            said = ImportSettings.model_validate_json(settings)
            out.append(
                {
                    "kind": "file",
                    "name": name,
                    "digest": digest,
                    "rows": count,
                    "licence": said.licence,
                    "written_by": None if said.written_by is None else said.written_by.value,
                    "model_id": said.model_id,
                }
            )
        out += [
            {"kind": "document", "name": name, "version": version, "digest": digest, "rows": count}
            for name, version, digest, count in documents
        ]
        return out

    def package(self, version_id: str, format: ExportFormat) -> StoredFile:
        """One ZIP file with every part of the split and the description of the dataset."""
        export = self.export(version_id, format)
        version = self.get_version(version_id)
        with tempfile.TemporaryFile() as file:
            with zipfile.ZipFile(file, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as pack:
                for part in export.files:
                    with (
                        artifacts.open(part.digest, project_id=version.project_id) as source,
                        pack.open(part.name, "w", force_zip64=True) as target,
                    ):
                        shutil.copyfileobj(source, target, 1024 * 1024)
                description = dict(export.description) | {
                    "files": [asdict(f) for f in export.files]
                }
                pack.writestr("dataset.json", json.dumps(description, ensure_ascii=False, indent=2))
            size = file.tell()
            file.seek(0)
            digest = artifacts.put(
                cast(BinaryIO, file), EXPORTED, size=size, project_id=version.project_id
            )
        words = re.sub(r"[^\w]+", "-", version.dataset_name).strip("-")[:80] or "dataset"
        return StoredFile(
            digest=digest, name=f"{words}-v{version.number}-{format.value}.zip", size=size
        )

    def open_export(self, digest: str, *, project_id: str | None = None) -> BinaryIO:
        """Open an exported file, and no other file of the workspace."""
        found = artifacts.get(digest, project_id=project_id)
        if found.kind != EXPORTED and not any(u.object_type == _FILE_USE for u in found.uses):
            raise artifacts.FileMissingError(digest)
        return artifacts.open(digest, project_id=project_id)

    def audience(self, version_id: str) -> Audience:
        return self.audiences.of(version_id)

    def check_audience(self, version_id: str, line_id: str) -> AudienceCheck:
        return self.audiences.check(version_id, line_id)


def create() -> DatasetsService:
    """Return the implementation of this module's contract. The registry calls this once."""
    return DatasetsService(
        session=db.session,
        reading=db.read_session,
        audit=lambda: registry.get(Security).audit,
        curation=lambda: registry.get(Curation),
        sources=lambda: registry.get(Sources),
        evaluation=lambda: registry.get(Evaluation),
        projects=lambda: registry.get(Projects),
        catalogue=lambda: registry.get(Catalogue),
        llm=lambda: registry.get(Llm),
        gates=lambda: registry.get(Gates),
        compute=lambda: registry.get(Compute),
    )


_stop_listening: Callable[[], None] | None = None
_watch: Watch | None = None


def start() -> None:
    """Called when the app opens. Runs that the last stop interrupted go on."""
    global _stop_listening, _watch
    service = registry.get(Datasets)
    if isinstance(service, DatasetsService):
        registry.get(Projects).register(
            DatasetsOfALine(
                service,
                training=lambda: registry.get(Training),
                models=lambda: registry.get(Registry),
            )
        )
        registry.get(Security).retention.register(
            VersionKeeper(service, models=lambda: registry.get(Registry))
        )
        _stop_listening = events.subscribe(TOPIC_DOCUMENT_CHANGED, service.audiences.on_documents)
        service.clean_up()
        service.runs.go_on()
        _watch = Watch(service.shared)
        _watch.start()


def stop() -> None:
    """Called before the app closes."""
    global _stop_listening, _watch
    if _watch is not None:
        _watch.close()
        _watch = None
    if _stop_listening is not None:
        _stop_listening()
        _stop_listening = None
    service = registry.get(Datasets)
    if isinstance(service, DatasetsService):
        service.runs.stop()
