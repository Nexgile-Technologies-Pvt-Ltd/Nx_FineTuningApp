"""A person looks at a sample of the rows, and accepts, edits or rejects each one (DAT-7).

* A **rubric** says what a good row is. It belongs to a model line, and each change makes a new
  version. A decision names the version that it was made with.
* A **sample** is a list of rows in a fixed order, so a person can stop and go on later.
* A **decision** is written once. A row points to its last one, so a new draft keeps them.

What the sample says about all rows is in `shares.py`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from statistics import median
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field, StringConstraints
from sqlalchemy import exists, func, insert, or_, select, update
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import (
    CheckResult,
    DatasetsError,
    Message,
    ReviewState,
)
from nx_engine.core.ids import new_id
from nx_engine.core.types import ContractModel
from nx_engine.modules.datasets import store
from nx_engine.modules.datasets.models import (
    DatasetRecord,
    MemberRecord,
    ReviewItemRecord,
    ReviewRecord,
    ReviewSampleRecord,
    RowPassage,
    RowRecord,
    RubricRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.shares import Counted, Share, simple, together, weighted
from nx_engine.modules.datasets.support import BY_CHECK, NOT_BETTER

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

# The value of `left_out` for a row that a reviewer rejected.
REJECTED = "rejected"

# What the app proposes until the user writes a rubric for the model line.
PROPOSED = (
    "The answer is right, and the passage says it.",
    "The answer is complete, and has nothing that was not asked.",
    "The question is one that people really ask.",
    "The words and the tone are the ones that we use.",
)
_APP = "Nx FineTuningApp (proposed)"

# This many decisions in a row, all accepted and this quick, give a quiet hint (proposed).
HINT_ROWS = 10
HINT_SECONDS = 3.0

type Point = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class ReviewMethod(StrEnum):
    RANDOM = "random"
    """Every row has the same chance. The sample speaks for the whole set."""
    BALANCED = "balanced"
    """As many rows from each category. Small categories get enough rows to say something."""
    DOUBTFUL = "doubtful"
    """First the rows with which the check had trouble. It finds mistakes, and says nothing about
    the whole set."""


class ReviewDecision(StrEnum):
    ACCEPT = "accept"
    EDIT = "edit"
    REJECT = "reject"


_STATE = {
    ReviewDecision.ACCEPT: ReviewState.ACCEPTED,
    ReviewDecision.EDIT: ReviewState.EDITED,
    ReviewDecision.REJECT: ReviewState.REJECTED,
}


class ReviewItemState(StrEnum):
    OPEN = "open"
    SKIPPED = "skipped"
    ACCEPTED = "accepted"
    EDITED = "edited"
    REJECTED = "rejected"
    GONE = "gone"
    """It was taken out of the version after the sample was made."""


class SampleSettings(ContractModel):
    method: ReviewMethod = ReviewMethod.RANDOM
    size: int = Field(default=100, ge=1, le=1000)


class NewDecision(ContractModel):
    decision: ReviewDecision
    points: list[int] = Field(
        default_factory=list,
        max_length=9,
        description="The points of the rubric that the row did not meet, counted from 1",
    )
    comment: str = Field(default="", max_length=2000)
    seconds: float = Field(
        ge=0, le=86_400, description="How long the row was on the screen before the decision"
    )


class RubricNotValidError(DatasetsError):
    code = "datasets.rubric_not_valid"


class ReasonMissingError(DatasetsError):
    code = "datasets.reason_missing"


class NothingToReviewError(DatasetsError):
    code = "datasets.nothing_to_review"


class RowIsSharedError(DatasetsError):
    code = "datasets.row_is_shared"


class SampleNotFoundError(DatasetsError):
    code = "datasets.sample_not_found"
    status = 404


@dataclass(frozen=True, slots=True, kw_only=True)
class Rubric:
    version: int
    points: tuple[str, ...]
    created_by: str
    # None for the one that the app proposes, as long as nobody used it.
    created_at: datetime | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewDetails:
    """The last decision about a row, with everything that was stored."""

    decision: ReviewDecision
    # The points that the row did not meet, in the words of that rubric.
    points: tuple[str, ...]
    comment: str
    decided_by: str
    decided_at: datetime
    seconds: float
    rubric_version: int
    # The rubric was changed after this decision.
    old_rubric: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class SampleItem:
    row_id: str
    state: ReviewItemState
    old_rubric: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Sample:
    id: str
    method: ReviewMethod
    created_by: str
    created_at: datetime
    items: tuple[SampleItem, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class TogetherDecision:
    """A decision that comes out of the review by several experts."""

    # The rubric of their round. The one of today can have other points.
    rubric_key: int
    names: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Hint:
    """Many rows were accepted very quickly."""

    rows: int
    seconds: float


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewStatus:
    rubric: Rubric
    sample: Sample | None
    # From random and balanced samples only. None when there is none.
    whole: Share | None
    categories: Mapping[str | None, Share] = field(default_factory=dict)
    # All decisions about rows of this version, from every sample.
    decisions: Mapping[ReviewDecision, int] = field(default_factory=dict)
    old_rubric: int = 0
    # Rows that were edited here and still wait for the check, or that it rejected.
    edited_waiting: int = 0
    edited_rejected: int = 0
    seconds: float | None = None
    hint: Hint | None = None


class Reviews:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    # The rubric

    def _current(self, session: Session, scope: str) -> RubricRecord | None:
        return session.scalar(
            select(RubricRecord)
            .where(RubricRecord.scope == scope)
            .order_by(RubricRecord.version.desc())
            .limit(1)
        )

    @staticmethod
    def view(found: RubricRecord | None) -> Rubric:
        if found is None:
            return Rubric(version=1, points=PROPOSED, created_by=_APP, created_at=None)
        return Rubric(
            version=found.version,
            points=tuple(json.loads(found.points)),
            created_by=found.created_by,
            created_at=found.created_at,
        )

    def rubric(self, project_id: str, line_id: str | None) -> Rubric:
        with self._datasets.reading() as session:
            return self.view(self._current(session, line_id or project_id))

    def set_rubric(self, project_id: str, line_id: str | None, points: Sequence[str]) -> Rubric:
        """Write a new version. Decisions keep the version that they were made with."""
        points = [p.strip() for p in points]
        if not 1 <= len(points) <= 9 or not all(points) or len(set(points)) < len(points):
            raise RubricNotValidError(
                "A rubric has one to nine points, and each says something else.",
                next_step="Put points together until there are nine or fewer.",
            )
        self._datasets.require_writable(line_id)
        with self._datasets.session() as session:
            scope = line_id or project_id
            old = self._current(session, scope)
            if self.view(old).points == tuple(points):
                return self.view(old)
            found = self._write_rubric(
                session, scope, 2 if old is None else old.version + 1, points, self._datasets.user()
            )
            self._datasets.audit.record(
                "datasets.rubric_changed",
                "dataset_rubric",
                scope,
                {"version": found.version, "points": len(points)},
                project_id=project_id,
                session=session,
            )
            return self.view(found)

    def current_or_proposed(self, session: Session, scope: str) -> RubricRecord:
        """The rubric that a decision of now names. The proposed one is stored with its first use."""
        return self._current(session, scope) or self._write_rubric(
            session, scope, 1, PROPOSED, _APP
        )

    def is_current(self, session: Session, scope: str, rubric_key: int) -> bool:
        current = self._current(session, scope)
        return current is None or current.key == rubric_key

    def _write_rubric(
        self, session: Session, scope: str, version: int, points: Sequence[str], user: str
    ) -> RubricRecord:
        if version == 2 and self._current(session, scope) is None:
            self._write_rubric(session, scope, 1, PROPOSED, _APP)
        found = RubricRecord(
            scope=scope,
            version=version,
            points=json.dumps(points, ensure_ascii=False),
            created_by=user,
            created_at=self._datasets.now(),
        )
        session.add(found)
        session.flush()
        return found

    # Samples

    def start(self, version_id: str, settings: SampleSettings) -> Sample:
        """Choose the rows for a review. A new sample takes the place of the last one.

        Rows of an earlier random or balanced sample are not chosen again, so that all of them
        together are one larger sample.
        """
        m, r = MemberRecord, RowRecord
        hidden = self._datasets.hidden_rows()
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            s, i = ReviewSampleRecord, ReviewItemRecord
            taken = select(i.row_key).join(s, s.key == i.sample_key)
            taken = taken.where(s.version_key == version.key)
            query = (
                select(m.row_key, r.row_id, r.category, m.check, self._has_passage())
                .join(r, r.rev == m.rev)
                .where(
                    m.version_key == version.key,
                    m.row_key.not_in(self._datasets.shared.held(version.key)),
                )
            )
            if settings.method is ReviewMethod.DOUBTFUL:
                query = query.where(m.left_out.is_(None), m.review == ReviewState.UNREVIEWED.value)
            else:
                # A row that was rejected in a review of doubtful rows still belongs to the whole.
                query = query.where(
                    or_(m.left_out.is_(None), m.left_out == REJECTED),
                    m.row_key.not_in(taken.where(s.method != ReviewMethod.DOUBTFUL.value)),
                )
            sample_id = new_id()
            groups: dict[object, list[tuple[bytes, int]]] = {}
            for row_key, row_id, category, check, cites in session.execute(query):
                if row_id in hidden:
                    continue
                order = hashlib.sha256(f"{sample_id} {row_id}".encode()).digest()
                match settings.method:
                    case ReviewMethod.RANDOM:
                        group: object = None
                    case ReviewMethod.BALANCED:
                        group = category
                    case ReviewMethod.DOUBTFUL:
                        group = _doubt(CheckResult(check), cites=cites)
                groups.setdefault(group, []).append((order, row_key))
            for rows in groups.values():
                rows.sort()
            if not groups:
                raise NothingToReviewError(
                    "Every row of this version has been in a sample already."
                    if version.changes
                    else "This version has no rows.",
                    next_step="Add rows, or start a new sample when there are more.",
                )
            keys = self._choose(settings, groups)
            sample = ReviewSampleRecord(
                id=sample_id,
                version_key=version.key,
                method=settings.method.value,
                created_by=self._datasets.user(),
                created_at=self._datasets.now(),
            )
            session.add(sample)
            session.flush()
            session.execute(
                insert(i),
                [
                    {"sample_key": sample.key, "position": p, "row_key": key, "skipped": False}
                    for p, key in enumerate(keys)
                ],
            )
            self._datasets.audit.record(
                "datasets.review_started",
                "dataset_version",
                version_id,
                {"sample_id": sample_id, "method": settings.method.value, "rows": len(keys)},
                project_id=dataset.project_id,
                session=session,
            )
            return self._sample(session, sample, scope_of(dataset))

    @staticmethod
    def _has_passage() -> Any:
        return exists().where(RowPassage.rev == MemberRecord.rev)

    @staticmethod
    def _choose(
        settings: SampleSettings, groups: Mapping[object, Sequence[tuple[bytes, int]]]
    ) -> list[int]:
        if settings.method is ReviewMethod.DOUBTFUL:
            ordered = [row for doubt in sorted(groups, key=str) for row in groups[doubt]]
            return [key for _, key in ordered[: settings.size]]
        chosen: list[tuple[bytes, int]] = []
        depth = 0
        while len(chosen) < settings.size and any(len(g) > depth for g in groups.values()):
            layer = sorted(g[depth] for g in groups.values() if len(g) > depth)
            chosen += layer[: settings.size - len(chosen)]
            depth += 1
        # Mixed, so that a person who stops early has seen every category.
        return [key for _, key in (sorted(chosen) if len(groups) == 1 else chosen)]

    def _sample(self, session: Session, sample: ReviewSampleRecord, scope: str) -> Sample:
        m, r, i, d = MemberRecord, RowRecord, ReviewItemRecord, ReviewRecord
        current = self._current(session, scope)
        found = session.execute(
            select(i.skipped, m.left_out, m.review, m.review_key, d.rubric_key, r.row_id)
            .select_from(i)
            .join(m, (m.version_key == sample.version_key) & (m.row_key == i.row_key))
            .join(r, r.rev == m.rev)
            .outerjoin(d, d.key == m.review_key)
            .where(i.sample_key == sample.key)
            .order_by(i.position)
        )
        items = []
        for row in found:
            if row.review_key is not None:
                state = ReviewItemState(row.review)
            elif row.left_out is not None:
                state = ReviewItemState.GONE
            else:
                state = ReviewItemState.SKIPPED if row.skipped else ReviewItemState.OPEN
            old = row.rubric_key is not None and current is not None
            items.append(
                SampleItem(
                    row_id=row.row_id,
                    state=state,
                    old_rubric=old and row.rubric_key != current.key,  # type: ignore[union-attr]
                )
            )
        return Sample(
            id=sample.id,
            method=ReviewMethod(sample.method),
            created_by=sample.created_by,
            created_at=sample.created_at,
            items=tuple(items),
        )

    def skip(self, version_id: str, sample_id: str, row_id: str) -> None:
        """Leave a row for later. It comes again at the end of the sample."""
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            member = self._datasets.member(session, version.key, row_id)
            sample = session.scalar(
                select(ReviewSampleRecord.key).where(
                    ReviewSampleRecord.id == sample_id,
                    ReviewSampleRecord.version_key == version.key,
                )
            )
            i = ReviewItemRecord
            result = session.execute(
                update(i)
                .where(i.sample_key == sample, i.row_key == member.row_key)
                .values(skipped=True)
                .execution_options(synchronize_session=False)
            )
            if not store.rowcount(result):
                raise SampleNotFoundError(
                    "This row is not in the sample.", next_step="Open the review again."
                )
            self._datasets.audit.record(
                "datasets.row_skipped",
                "dataset_row",
                row_id,
                {"version_id": version_id, "sample_id": sample_id},
                project_id=dataset.project_id,
                session=session,
            )

    # Decisions

    def decide(
        self,
        version_id: str,
        row_id: str,
        said: NewDecision,
        *,
        messages: tuple[Message, ...] | None = None,
        chosen: tuple[Message, ...] | None = None,
        rejected: tuple[Message, ...] | None = None,
        reason: str | None = None,
        together: TogetherDecision | None = None,
    ) -> Hint | None:
        """Store what a person decided about a row, and do it.

        `reason` says why the better answer of an edited pair is better. `together` is for what
        several experts decided. Nobody else can decide while they still judge the row.
        """
        self._datasets.require_visible(row_id)
        has_text = (messages, chosen, rejected) != (None, None, None)
        if has_text != (said.decision is ReviewDecision.EDIT):
            raise ReasonMissingError(
                "Only an edit comes with a new text.",
                next_step="Send the new text with the decision `edit`.",
            )
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            before = self._datasets.member(session, version.key, row_id)
            if together is None:
                if self._datasets.shared.holds(session, version.key, before.row_key):
                    raise RowIsSharedError(
                        "Several experts judge this row now, so nobody decides about it alone.",
                        next_step="Wait for their answers, or choose another row.",
                    )
                rubric = self.current_or_proposed(session, scope_of(dataset))
            else:
                rubric = session.get_one(RubricRecord, together.rubric_key)
            require_reason(said, len(json.loads(rubric.points)))
            rev, left_out = before.rev, before.left_out
            if said.decision is ReviewDecision.EDIT:
                self._datasets.write_edit(
                    session,
                    version,
                    before,
                    messages=messages,
                    chosen=chosen,
                    rejected=rejected,
                    reason=reason,
                )
                edited = self._datasets.member(session, version.key, row_id)
                rev = edited.rev
                # Two answers that say the same stay out, also when a reviewer wrote them.
                left_out = NOT_BETTER if edited.left_out == NOT_BETTER else None
                if rev == before.rev:
                    raise ReasonMissingError(
                        "The text is the same as before.",
                        next_step="Change it, or accept the row as it is.",
                    )
            record = ReviewRecord(
                version_key=version.key,
                rev=before.rev,
                new_rev=None if rev == before.rev else rev,
                decision=said.decision.value,
                rubric_key=rubric.key,
                points=json.dumps(sorted(set(said.points))),
                comment=said.comment.strip(),
                decided_by=self._datasets.user() if together is None else together.names,
                decided_at=self._datasets.now(),
                seconds=round(said.seconds, 1),
            )
            session.add(record)
            session.flush()
            state = _STATE[said.decision]
            if said.decision is ReviewDecision.ACCEPT and before.review == ReviewState.EDITED.value:
                # The row was not good as it was written, and that stays true.
                state = ReviewState.EDITED
            if said.decision is ReviewDecision.REJECT:
                left_out = REJECTED
            elif left_out == REJECTED:
                left_out = None
            m = MemberRecord
            session.execute(
                update(m)
                .where(m.version_key == version.key, m.position == before.position)
                .values(review=state.value, review_key=record.key, left_out=left_out)
                .execution_options(synchronize_session=False)
            )
            changed = left_out != before.left_out or rev != before.rev
            if changed:
                store.touch(session, version.key)
            self._datasets.audit.record(
                "datasets.row_reviewed",
                "dataset_row",
                row_id,
                {
                    "version_id": version_id,
                    "decision": said.decision.value,
                    "rubric_version": rubric.version,
                },
                project_id=dataset.project_id,
                session=session,
            )
            was_checked, judge = self._datasets.support.last_judge(session, before.rev)
            hint = self._hint(session, version.key, record.decided_by)
        if changed:
            self._datasets.check_in_background(version_id)
        if rev != before.rev and was_checked:
            # The new text can say something that no passage says (DAT-3).
            self._datasets.support.check_edited(version_id, row_id, judge)
        return hint

    @staticmethod
    def _hint(session: Session, version_key: int, user: str) -> Hint | None:
        d = ReviewRecord
        last = session.execute(
            select(d.decision, d.seconds)
            .where(d.version_key == version_key, d.decided_by == user)
            .order_by(d.key.desc())
            .limit(HINT_ROWS)
        ).all()
        if len(last) < HINT_ROWS or any(
            row.decision != ReviewDecision.ACCEPT.value for row in last
        ):
            return None
        seconds = median(row.seconds for row in last)
        return Hint(rows=HINT_ROWS, seconds=seconds) if seconds < HINT_SECONDS else None

    def details(self, session: Session, review_key: int, scope: str) -> ReviewDetails:
        found = session.get_one(ReviewRecord, review_key)
        rubric = session.get_one(RubricRecord, found.rubric_key)
        current = self._current(session, scope)
        points = json.loads(rubric.points)
        return ReviewDetails(
            decision=ReviewDecision(found.decision),
            points=tuple(points[p - 1] for p in json.loads(found.points)),
            comment=found.comment,
            decided_by=found.decided_by,
            decided_at=found.decided_at,
            seconds=found.seconds,
            rubric_version=rubric.version,
            old_rubric=current is not None and current.key != rubric.key,
        )

    # What it all says

    def status(self, version_id: str) -> ReviewStatus:
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find(session, version_id)
            scope = scope_of(dataset)
            s = ReviewSampleRecord
            samples = session.scalars(
                select(s).where(s.version_key == version.key).order_by(s.key)
            ).all()
            whole, categories = self._shares(session, version, samples)
            m, d = MemberRecord, ReviewRecord
            decided = {
                ReviewDecision(decision): (count, seconds)
                for decision, count, seconds in session.execute(
                    select(d.decision, func.count(), func.sum(d.seconds))
                    .join(m, m.review_key == d.key)
                    .where(m.version_key == version.key)
                    .group_by(d.decision)
                )
            }
            count = sum(n for n, _ in decided.values())
            current = self._current(session, scope)
            return ReviewStatus(
                rubric=self.view(current),
                sample=self._sample(session, samples[-1], scope) if samples else None,
                whole=whole,
                categories=categories,
                decisions={decision: n for decision, (n, _) in decided.items()},
                old_rubric=self._with_old_rubric(session, version, current),
                edited_waiting=self._edited(
                    session, version, m.left_out.is_(None), m.check == "not_checked"
                ),
                edited_rejected=self._edited(session, version, m.left_out.in_(BY_CHECK)),
                seconds=sum(t for _, t in decided.values()) / count if count else None,
                hint=self._hint(session, version.key, self._datasets.user()),
            )

    @staticmethod
    def _with_old_rubric(
        session: Session, version: VersionRecord, current: RubricRecord | None
    ) -> int:
        if current is None:
            return 0
        m, d = MemberRecord, ReviewRecord
        return (
            session.scalar(
                select(func.count())
                .select_from(m)
                .join(d, d.key == m.review_key)
                .where(m.version_key == version.key, d.rubric_key != current.key)
            )
            or 0
        )

    def _edited(self, session: Session, version: VersionRecord, *conditions: Any) -> int:
        m = MemberRecord
        return (
            session.scalar(
                select(func.count()).where(
                    m.version_key == version.key,
                    m.review == ReviewState.EDITED.value,
                    self._has_passage(),
                    *conditions,
                )
            )
            or 0
        )

    def _shares(
        self, session: Session, version: VersionRecord, samples: Sequence[ReviewSampleRecord]
    ) -> tuple[Share | None, dict[str | None, Share]]:
        fair = [s for s in samples if s.method != ReviewMethod.DOUBTFUL.value]
        if not fair:
            return None, {}
        m, r, i = MemberRecord, RowRecord, ReviewItemRecord
        reviewed: dict[str | None, dict[str, int]] = {}
        for category, review, count in session.execute(
            select(r.category, m.review, func.count())
            .select_from(m)
            .join(r, r.rev == m.rev)
            .where(
                m.version_key == version.key,
                m.review_key.is_not(None),
                m.row_key.in_(select(i.row_key).where(i.sample_key.in_([s.key for s in fair]))),
            )
            .group_by(r.category, m.review)
        ):
            reviewed.setdefault(category, {})[review] = count
        rows: dict[str | None, int] = {
            category: count
            for category, count in session.execute(
                select(r.category, func.count())
                .select_from(m)
                .join(r, r.rev == m.rev)
                .where(
                    m.version_key == version.key,
                    or_(m.left_out.is_(None), m.review_key.is_not(None)),
                )
                .group_by(r.category)
            )
        }
        parts = {
            category: Counted(
                rows=count,
                reviewed=sum(reviewed.get(category, {}).values()),
                accepted=reviewed.get(category, {}).get(ReviewState.ACCEPTED.value, 0),
            )
            for category, count in sorted(rows.items(), key=lambda it: (it[0] is None, it[0]))
        }
        balanced = any(s.method == ReviewMethod.BALANCED.value for s in fair)
        whole = weighted(parts.values()) if balanced else simple(together(parts.values()))
        return whole, {category: simple(part) for category, part in parts.items()}


def _doubt(check: CheckResult, *, cites: bool) -> int:
    """Where a row stands in a sample of doubtful rows. The lowest number comes first."""
    match check:
        case CheckResult.FAILED:
            # A person put it back although the check rejected it.
            return 0
        case CheckResult.REVIEW:
            return 1
        case CheckResult.UNSURE:
            return 2
        case CheckResult.NOT_CHECKED:
            return 3 if cites else 4
        case CheckResult.PASSED:
            return 5


def scope_of(dataset: DatasetRecord) -> str:
    """Whose rubric counts. A dataset without a model line uses the one of its project."""
    return dataset.line_id or dataset.project_id


def original_rev(session: Session, review_key: int) -> int | None:
    """The text that a reviewer edited."""
    found = session.get_one(ReviewRecord, review_key)
    return None if found.new_rev is None else found.rev


def require_reason(said: NewDecision, points: int) -> None:
    if any(not 1 <= p <= points for p in said.points):
        raise ReasonMissingError(
            f"The rubric has {points} points, and the reason names another one.",
            next_step="Load the review again. The rubric may have changed.",
        )
    if said.decision is ReviewDecision.ACCEPT:
        if said.points:
            raise ReasonMissingError(
                "An accepted row meets every point of the rubric.",
                next_step="Edit or reject the row, or take the points away.",
            )
    elif not said.points and not said.comment.strip():
        raise ReasonMissingError(
            "A reason is missing.",
            next_step="Choose the point of the rubric that the row does not meet, or write "
            "a sentence.",
        )
