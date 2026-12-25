"""What a version should consist of, and what it consists of now (DAT-4, DAT-5).

The user says how many answers each category needs, and how large the shares of made-up rows,
of questions without an answer in the documents, and of refusals may get. These settings belong
to a model line, like the rubric, and each change makes a new version of them.

A made-up row fills a category that has few documents. It never changes back into a real one,
and it is not test data, because a model that passes made-up tests has not shown that it can
answer real questions. The user can allow it for one version, with a reason that the reports show.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from itertools import batched
from typing import TYPE_CHECKING, Any

from pydantic import Field, field_validator
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import (
    CheckResult,
    DatasetsError,
    ReviewState,
    RowPurpose,
    Split,
    VersionState,
)
from nx_engine.core.types import ContractModel
from nx_engine.modules.datasets import store
from nx_engine.modules.datasets.lookup import Fingerprint
from nx_engine.modules.datasets.models import (
    MadeUpInTestRecord,
    MemberRecord,
    MixRecord,
    PassageRow,
    RowPassage,
    RowRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.review import scope_of
from nx_engine.modules.datasets.store import LeftOutReason

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

# Our starting values (proposed). docs/decisions/E11.5.md says where they come from.
GOAL = 50
MOST_MADE_UP = 50
MOST_UNANSWERED = 20
MOST_REFUSALS = 5

_APP = "The app"


class RefusalTopic(ContractModel):
    """Something that the model should refuse."""

    topic: str = Field(
        min_length=1, max_length=300, description="What to refuse, such as “Advice on taxes”"
    )
    answer: str = Field(
        min_length=1, max_length=2000, description="What the model says then, word for word"
    )
    examples: tuple[str, ...] = Field(
        default=(),
        max_length=100,
        description="Messages of this kind. They become rows as they are.",
    )

    @field_validator("topic", "answer")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Write at least one word.")
        return value.strip()

    @field_validator("examples")
    @classmethod
    def _clean(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(text.strip() for text in value if text.strip()))


class MixSettings(ContractModel):
    """What the user wants. Shares are in percent of all rows."""

    goal: int = Field(
        default=GOAL, ge=0, le=1_000_000, description="Answers that each category should have"
    )
    goals: dict[str, int] = Field(
        default_factory=dict,
        max_length=1000,
        description="Categories with another goal, by name. Also ones that have no document yet",
    )
    most_made_up: int = Field(
        default=MOST_MADE_UP, ge=0, le=100, description="Above this share, the app warns"
    )
    most_unanswered: int = Field(
        default=MOST_UNANSWERED,
        ge=0,
        le=100,
        description="Most questions whose answer is not in the documents",
    )
    most_refusals: int = Field(default=MOST_REFUSALS, ge=0, le=100, description="Most refusals")
    refusals: tuple[RefusalTopic, ...] = Field(default=(), max_length=100)
    wordings: tuple[str, ...] = Field(
        default=(),
        max_length=20,
        description="How the model says that something is not in the documents. Empty: the app's "
        "own words, in the language of the document",
    )

    @field_validator("goals")
    @classmethod
    def _goals(cls, value: dict[str, int]) -> dict[str, int]:
        if any(not name.strip() or number < 0 for name, number in value.items()):
            raise ValueError("Each category needs a name and a goal of 0 or more.")
        return {name.strip(): number for name, number in value.items()}

    @field_validator("wordings")
    @classmethod
    def _wordings(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(text.strip() for text in value if text.strip()))

    @field_validator("refusals")
    @classmethod
    def _topics(cls, value: tuple[RefusalTopic, ...]) -> tuple[RefusalTopic, ...]:
        if len({it.topic.casefold() for it in value}) < len(value):
            raise ValueError("Two entries refuse the same.")
        return value

    def goal_of(self, category: str | None) -> int:
        """A row without a category has no goal."""
        return 0 if category is None else self.goals.get(category, self.goal)


class NoReasonError(DatasetsError):
    code = "datasets.reason_missing"


@dataclass(frozen=True, slots=True, kw_only=True)
class MixPlan:
    version: int
    settings: MixSettings
    created_by: str
    created_at: datetime | None


class CategoryState(StrEnum):
    ENOUGH = "enough"
    SHORT = "short"
    NO_DOCUMENTS = "no_documents"
    """Nothing is made up here, because nothing would support it."""
    NO_TRAINING_DOCUMENTS = "no_training_documents"
    """All its documents are on the validation or on the test side."""
    TOO_MANY_MADE_UP = "too_many_made_up"
    """It reaches its goal without some of the made-up rows."""


@dataclass(slots=True, kw_only=True)
class CategoryMix:
    # None for rows and passages without a category.
    name: str | None
    category_id: str | None = None
    documents: int = 0
    # Documents that no row of the version comes from.
    unused_documents: int = 0
    passages: int = 0
    # Made-up rows are only written from passages that are not on another side than training.
    training_passages: int = 0
    # Answers. Refusals and questions without an answer do not count here.
    rows: int = 0
    made_up: int = 0
    goal: int = 0
    _documents: set[str] = field(default_factory=set)

    @property
    def missing(self) -> int:
        return max(0, self.goal - self.rows)

    @property
    def spare(self) -> int:
        """Made-up rows that the goal does not need."""
        return min(self.made_up, max(0, self.rows - self.goal)) if self.goal else 0

    @property
    def state(self) -> CategoryState:
        if self.spare:
            return CategoryState.TOO_MANY_MADE_UP
        if not self.missing:
            return CategoryState.ENOUGH
        if not self.passages:
            return CategoryState.NO_DOCUMENTS
        if not self.training_passages:
            return CategoryState.NO_TRAINING_DOCUMENTS
        return CategoryState.SHORT


@dataclass(frozen=True, slots=True, kw_only=True)
class Allowed:
    """The user allows made-up rows in the test data of one version."""

    reason: str
    decided_by: str
    decided_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class MixCounts:
    """The rows that go into the version."""

    rows: int
    made_up: int
    unanswered: int
    refusals: int
    made_up_in_test: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Mix:
    plan: MixPlan
    counts: MixCounts
    categories: tuple[CategoryMix, ...]
    allowed: Allowed | None
    # Questions whose answer was looked for before the documents changed.
    to_look_for_again: int
    warnings: tuple[str, ...]


def share(part: int, rows: int) -> float:
    """In percent."""
    return part * 100 / rows if rows else 0.0


def percent(part: int, rows: int) -> str:
    found = share(part, rows)
    return f"{found:.1f}%" if 0 < found < 10 else f"{found:.0f}%"


def room(others: int, most: int) -> int:
    """How many rows of a kind fit beside `others`, when they may be `most` percent of all."""
    return 10**9 if most >= 100 else others * most // (100 - most)


class MixService:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    # What the user wants

    @staticmethod
    def _current(session: Session, scope: str) -> MixRecord | None:
        return session.scalar(
            select(MixRecord)
            .where(MixRecord.scope == scope)
            .order_by(MixRecord.version.desc())
            .limit(1)
        )

    @staticmethod
    def _view(found: MixRecord | None) -> MixPlan:
        if found is None:
            return MixPlan(version=1, settings=MixSettings(), created_by=_APP, created_at=None)
        return MixPlan(
            version=found.version,
            settings=MixSettings.model_validate_json(found.settings),
            created_by=found.created_by,
            created_at=found.created_at,
        )

    def plan(self, session: Session, version: VersionRecord) -> MixPlan:
        _, dataset = self._datasets.find(session, version.id)
        return self._view(self._current(session, scope_of(dataset)))

    def set_plan(self, version_id: str, settings: MixSettings) -> MixPlan:
        """Save what the user wants, for every draft of the same model line."""
        with self._datasets.session() as session:
            _, dataset = self._datasets.find_draft(session, version_id)
            scope = scope_of(dataset)
            old = self._view(self._current(session, scope))
            if old.settings == settings:
                return old
            found = MixRecord(
                scope=scope,
                # Version 1 is what the app proposes.
                version=old.version + 1,
                settings=json.dumps(settings.model_dump(mode="json"), ensure_ascii=False),
                created_by=self._datasets.user(),
                created_at=self._datasets.now(),
            )
            session.add(found)
            session.flush()
            self._datasets.audit.record(
                "datasets.mix_changed",
                "dataset_mix",
                scope,
                {
                    "version": found.version,
                    "goal": settings.goal,
                    "most_made_up": settings.most_made_up,
                    "most_unanswered": settings.most_unanswered,
                    "most_refusals": settings.most_refusals,
                    "refusals": len(settings.refusals),
                },
                project_id=dataset.project_id,
                session=session,
            )
            return self._view(found)

    # What the version has

    def counts_of(self, session: Session, version: VersionRecord) -> MixCounts:
        """The counts of a version that this session does not change."""
        rows = made_up = unanswered = refusals = in_test = 0
        for it in self._datasets.groups_of_rows(session, version):
            rows += it.rows
            unanswered += it.rows if it.purpose == RowPurpose.NOT_IN_DOCUMENTS.value else 0
            refusals += it.rows if it.purpose == RowPurpose.REFUSAL.value else 0
            if it.synthetic:
                made_up += it.rows
                in_test += it.rows if it.split == Split.TEST.value else 0
        return MixCounts(
            rows=rows,
            made_up=made_up,
            unanswered=unanswered,
            refusals=refusals,
            made_up_in_test=in_test,
        )

    @staticmethod
    def counts(session: Session, version_key: int) -> MixCounts:
        m, r = MemberRecord, RowRecord

        def of(condition: Any) -> Any:
            return func.coalesce(func.sum(case((condition, 1), else_=0)), 0)

        rows, made_up, unanswered, refusals, in_test = session.execute(
            select(
                func.count(),
                of(r.synthetic),
                of(r.purpose == RowPurpose.NOT_IN_DOCUMENTS.value),
                of(r.purpose == RowPurpose.REFUSAL.value),
                of(r.synthetic & (m.split == Split.TEST.value)),
            )
            .select_from(m)
            .join(r, r.rev == m.rev)
            .where(m.version_key == version_key, m.left_out.is_(None))
        ).one()
        return MixCounts(
            rows=rows,
            made_up=int(made_up),
            unanswered=int(unanswered),
            refusals=int(refusals),
            made_up_in_test=int(in_test),
        )

    def answers_in(self, session: Session, version_key: int, category: str | None) -> int:
        m, r = MemberRecord, RowRecord
        return (
            session.scalar(
                select(func.count())
                .select_from(m)
                .join(r, r.rev == m.rev)
                .where(
                    m.version_key == version_key,
                    m.left_out.is_(None),
                    r.purpose == RowPurpose.ANSWER.value,
                    r.category.is_(None) if category is None else r.category == category,
                )
            )
            or 0
        )

    def mix(self, version_id: str) -> Mix:
        """Everything that the page about categories shows."""
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find(session, version_id)
            plan = self.plan(session, version)
            counts = self.counts_of(session, version)
            allowed = self.allowed(session, version.key)
            fingerprint = Fingerprint()
            categories = self.categories(
                session, version, dataset.project_id, plan.settings, fingerprint
            )
            old = 0
            if version.state == VersionState.DRAFT:
                old = self._datasets.lookup.old(session, version.key, fingerprint.digest())
        return Mix(
            plan=plan,
            counts=counts,
            categories=tuple(categories),
            allowed=allowed,
            to_look_for_again=old,
            warnings=self._warnings(plan.settings, counts, categories),
        )

    def categories(
        self,
        session: Session,
        version: VersionRecord,
        project_id: str,
        settings: MixSettings,
        fingerprint: Fingerprint | None = None,
    ) -> list[CategoryMix]:
        """Every category that has a passage, a row or a goal of its own, by name."""
        found: dict[str | None, CategoryMix] = {}

        def of(name: str | None) -> CategoryMix:
            return found.setdefault(name, CategoryMix(name=name, goal=settings.goal_of(name)))

        used, elsewhere = self.documents(session, version.key)
        for chunk in self._datasets.pairs.passages(project_id):
            if fingerprint is not None:
                fingerprint.add(chunk)
            category = of(chunk.category_name)
            category.category_id = chunk.category_id
            category.passages += 1
            category.training_passages += not self.is_elsewhere(chunk, elsewhere)
            if chunk.document_id not in category._documents:
                category._documents.add(chunk.document_id)
                category.documents += 1
                category.unused_documents += chunk.document_id not in used
        for it in self._datasets.groups_of_rows(session, version):
            if it.purpose == RowPurpose.ANSWER.value:
                category = of(it.category)
                category.rows += it.rows
                category.made_up += it.rows if it.synthetic else 0
        for name in settings.goals:
            of(name)
        return sorted(found.values(), key=lambda c: (c.name is None, c.name or ""))

    def documents(self, session: Session, version_key: int) -> tuple[set[str], set[str]]:
        """The documents that rows cite, and those that are not on the training side, with the
        clusters of their copies."""
        m = MemberRecord
        used: set[str] = set()
        elsewhere: set[str] = set()
        for document_id, split in session.execute(
            select(PassageRow.document_id, m.split)
            .distinct()
            .join(RowPassage, RowPassage.passage_key == PassageRow.key)
            .join(m, m.rev == RowPassage.rev)
            .where(m.version_key == version_key, m.left_out.is_(None))
        ):
            used.add(document_id)
            if split != Split.TRAIN.value:
                elsewhere.add(document_id)
        for part in batched(sorted(elsewhere), store.BATCH):
            elsewhere |= set(self._datasets.curation.get_duplicate_clusters(part).values())
        return used, elsewhere

    @staticmethod
    def is_elsewhere(chunk: Any, elsewhere: set[str]) -> bool:
        return chunk.document_id in elsewhere or (
            chunk.duplicate_cluster_id is not None and chunk.duplicate_cluster_id in elsewhere
        )

    @staticmethod
    def _warnings(
        settings: MixSettings, counts: MixCounts, categories: Sequence[CategoryMix]
    ) -> tuple[str, ...]:
        found = []
        if share(counts.made_up, counts.rows) > settings.most_made_up:
            found.append(
                f"{percent(counts.made_up, counts.rows)} of the rows are made up, and you want at "
                f"most {settings.most_made_up}%. Add documents, or take made-up rows out."
            )
        # New documents came in, or their rows were never written.
        for category in categories:
            if category.made_up and category.unused_documents:
                documents = (
                    "1 document that no row comes from"
                    if category.unused_documents == 1
                    else f"{category.unused_documents:,} documents that no row comes from"
                )
                found.append(
                    f"“{category.name}” has {documents}. Write questions and answers from them, "
                    "then take made-up rows out first."
                )
        return tuple(found)

    # Made-up rows go first

    def take_out(
        self,
        version_id: str,
        *,
        category: str | None = None,
        count: int | None = None,
        only_test: bool = False,
    ) -> int:
        """Leave made-up rows out, the least trusted ones first. They can be put back.

        Rows that a person accepted go last, then rows that the check passed.
        """

        m, r = MemberRecord, RowRecord
        with self._datasets.reading() as session:
            version, _ = self._datasets.find_draft(session, version_id)
            query = (
                select(r.row_id)
                .select_from(m)
                .join(r, r.rev == m.rev)
                .where(m.version_key == version.key, m.left_out.is_(None), r.synthetic.is_(True))
                .order_by(
                    m.review.in_([ReviewState.ACCEPTED.value, ReviewState.EDITED.value]),
                    m.check == CheckResult.PASSED.value,
                    m.position.desc(),
                )
            )
            if category is not None:
                query = query.where(r.category == category)
            if only_test:
                query = query.where(m.split == Split.TEST.value)
            if count is not None:
                query = query.limit(count)
            row_ids = session.scalars(query).all()
        if not row_ids:
            return 0
        return self._datasets.leave_out(version_id, row_ids, LeftOutReason.BY_USER)

    # Made-up rows in the test data

    @staticmethod
    def allowed(session: Session, version_key: int) -> Allowed | None:
        found = session.get(MadeUpInTestRecord, version_key)
        if found is None:
            return None
        return Allowed(
            reason=found.reason, decided_by=found.decided_by, decided_at=found.decided_at
        )

    def allow_in_test(self, version_id: str, reason: str | None) -> None:
        """Allow made-up rows in the test data of this version, or with None, forbid them again."""
        if reason is not None and not reason.strip():
            raise NoReasonError(
                "The reason is empty.",
                next_step="Say why made-up rows may be in the test data. The reports show it.",
            )
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            found = session.get(MadeUpInTestRecord, version.key)
            if reason is None:
                if found is None:
                    return
                session.delete(found)
            else:
                session.merge(
                    MadeUpInTestRecord(
                        version_key=version.key,
                        reason=reason.strip(),
                        decided_by=self._datasets.user(),
                        decided_at=self._datasets.now(),
                    )
                )
            store.touch(session, version.key)
            self._datasets.audit.record(
                "datasets.made_up_test_rows_forbidden"
                if reason is None
                else "datasets.made_up_test_rows_allowed",
                "dataset_version",
                version_id,
                {} if reason is None else {"reason": reason.strip()[:500]},
                project_id=dataset.project_id,
                session=session,
            )

    def problems(self, session: Session, version: VersionRecord) -> list[tuple[str, str, str]]:
        """What stops a freeze: a code, what is wrong, and the next step."""
        if version.state != VersionState.DRAFT:
            return []
        settings = self.plan(session, version).settings
        counts = self.counts_of(session, version)
        out = []
        if counts.made_up_in_test and self.allowed(session, version.key) is None:
            rows = (
                "1 made-up row is"
                if counts.made_up_in_test == 1
                else f"{counts.made_up_in_test:,} made-up rows are"
            )
            out.append(
                (
                    "datasets.made_up_in_test",
                    f"{rows} in the test data, which should only have real questions.",
                    "Take them out on “Categories”, or allow them there with a reason.",
                )
            )
        for code, what, number, most in (
            ("datasets.too_many_refusals", "refusals", counts.refusals, settings.most_refusals),
            (
                "datasets.too_many_unanswered",
                "questions without an answer in the documents",
                counts.unanswered,
                settings.most_unanswered,
            ),
        ):
            if number > room(counts.rows - number, most):
                out.append(
                    (
                        code,
                        f"{percent(number, counts.rows)} of the rows are {what}, and the limit is "
                        f"{most}%. With too many of them, the model also refuses normal questions.",
                        "Take some of them out, add other rows, or change the limit on "
                        "“Categories”.",
                    )
                )
        return out
