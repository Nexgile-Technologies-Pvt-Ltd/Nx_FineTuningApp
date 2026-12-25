"""How far the review by several experts is, how much they agree, and whether that is enough for a
release (DAT-14)."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import VersionState
from nx_engine.contracts.security import Identity
from nx_engine.core import registry
from nx_engine.modules.datasets.agreement import Agreement, agreement, unclear_points
from nx_engine.modules.datasets.models import (
    RowRecord,
    RubricRecord,
    SharedCategoryRecord,
    SharedItemRecord,
    SharedRoundRecord,
    SharedTaskRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.review import scope_of
from nx_engine.modules.datasets.shared_plan import (
    AgreementState,
    CategoryView,
    ExpertView,
    ItemState,
    SharedPlan,
    SharedReviewNotPossibleError,
    SharedStatus,
    TaskState,
    UnclearView,
    named,
    settings_of,
)
from nx_engine.modules.datasets.shared_review import current_plan, live, rows_by_category

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

# A category that grew by more than this after its sample was taken needs another one (proposed).
GROWTH = 0.1


class SharedResults:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    def status(self, version_id: str) -> SharedStatus:
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find(session, version_id)
            scope = scope_of(dataset)
            plan = settings_of(current_plan(session, scope))
            if plan is None:
                return SharedStatus(plan=None)
            rows = rows_by_category(session, version.key)
            parts = self._parts(session, version)
            views = self._views(session, version, plan, rows, parts)
            unclear, old = self._unclear(session, version.key, scope, parts)
            planned = {it.category for it in plan.categories}
            return SharedStatus(
                plan=plan,
                categories=tuple(views),
                without_plan=tuple(
                    sorted(rows.keys() - planned, key=lambda it: (it is None, it or ""))
                ),
                experts=self._experts(session, version.key),
                unclear=unclear,
                old_rubric=old,
            )

    def _parts(self, session: Session, version: VersionRecord) -> dict[str | None, list[_Part]]:
        """The rounds of each category, the newest one last. Those of the versions before this one
        are there too, because this one began with their rows."""
        c, o, v = SharedCategoryRecord, SharedRoundRecord, VersionRecord
        out: dict[str | None, list[_Part]] = {}
        at: VersionRecord | None = version
        while at is not None:
            mine: dict[str | None, list[_Part]] = {}
            for part, round_ in session.execute(
                select(c, o)
                .join(o, o.key == c.round_key)
                .where(o.version_key == at.key)
                .order_by(c.key)
            ):
                found = _Part(record=part, round=round_, number=at.number, own=at is version)
                mine.setdefault(part.category, []).append(found)
            for category, found_here in mine.items():
                out[category] = found_here + out.get(category, [])
            parent = at.parent_version_id
            at = None if parent is None else session.scalar(select(v).where(v.id == parent))
        return out

    def _views(
        self,
        session: Session,
        version: VersionRecord,
        plan: SharedPlan,
        rows: Mapping[str | None, int],
        parts: Mapping[str | None, Sequence[_Part]],
    ) -> list[CategoryView]:
        out = []
        for it in plan.categories:
            count = rows.get(it.category, 0)
            own = parts.get(it.category, ())
            if not count:
                continue
            if not own:
                view = CategoryView(
                    category=it.category, state=AgreementState.NOT_STARTED, rows=count
                )
                out.append(view)
                continue
            last = own[-1]
            # Together, so that nobody can start small rounds until one of them fits.
            by_rubric: dict[int, list[_Part]] = {}
            for part in own:
                by_rubric.setdefault(part.round.rubric_key, []).append(part)
            facts = self._facts(session, by_rubric.pop(last.round.rubric_key))
            state = _state(facts, last, plan, count)
            out.append(
                CategoryView(
                    category=it.category,
                    state=state,
                    rows=count,
                    sample=facts.sample,
                    waiting=facts.waiting,
                    late=facts.late,
                    nobody=facts.nobody,
                    disputed=facts.disputed,
                    agreement=facts.agreement,
                    started_at=last.round.started_at,
                    from_version=None if last.own else last.number,
                    earlier=tuple(
                        self._facts(session, parts).agreement for parts in by_rubric.values()
                    ),
                    allowed_reason=last.record.allowed_reason,
                    allowed_by=last.record.allowed_by,
                    allowed_at=last.record.allowed_at,
                )
            )
        return out

    def _facts(self, session: Session, parts: Sequence[_Part]) -> _Facts:
        """What the experts said about one category in all rounds with one rubric."""
        i, t = SharedItemRecord, SharedTaskRecord
        keys = [it.record.key for it in parts]
        # Nobody can answer any more in a version before this one, so nothing there is awaited.
        here = {it.record.key for it in parts if it.own} or set(keys)
        states: dict[int, str] = {
            key: state
            for key, state in session.execute(
                select(i.key, i.state).where(i.category_key.in_(keys))
            )
        }
        awaited: set[int] = set()
        for version_key in {it.round.version_key for it in parts}:
            awaited |= set(
                session.scalars(live(select(i.key), version_key).where(i.category_key.in_(here)))
            )
        now = self._datasets.now()
        waiting = late = nobody = 0
        said: defaultdict[int, list[str]] = defaultdict(list)
        missing = set()
        for item_key, state, answer, due_at, person in session.execute(
            select(t.item_key, t.state, t.answer, t.due_at, t.person_id)
            .join(i, i.key == t.item_key)
            .where(i.category_key.in_(keys), t.state != TaskState.MOVED.value)
        ):
            if state == TaskState.ANSWERED.value:
                said[item_key].append(answer or "")
                continue
            missing.add(item_key)
            if state == TaskState.OPEN.value and item_key in awaited:
                waiting += 1
                late += due_at <= now
                nobody += person is None
        done = (ItemState.AGREED.value, ItemState.DECIDED.value)
        return _Facts(
            sample=sum(state in done or key in awaited for key, state in states.items()),
            waiting=waiting,
            late=late,
            nobody=nobody,
            disputed=sum(states[key] == ItemState.DISPUTED.value for key in awaited),
            # Only rows that everybody has judged. Nobody can learn from it what a colleague said
            # about a row that they still have to judge.
            agreement=agreement(said[key] for key in states if key not in missing),
        )

    def _experts(self, session: Session, version_key: int) -> tuple[ExpertView, ...]:
        i, t = SharedItemRecord, SharedTaskRecord
        c, o = SharedCategoryRecord, SharedRoundRecord
        now = self._datasets.now()
        names: dict[str, str] = {}
        due: defaultdict[str, list[datetime]] = defaultdict(list)
        answered: Counter[str] = Counter()
        there = set(session.scalars(live(select(i.key), version_key)))
        for person_id, name, state, due_at, item_key in session.execute(
            select(t.person_id, t.person_name, t.state, t.due_at, i.key)
            .join(i, i.key == t.item_key)
            .join(c, c.key == i.category_key)
            .join(o, o.key == c.round_key)
            .where(
                o.version_key == version_key,
                t.person_id.is_not(None),
                t.state.in_([TaskState.OPEN.value, TaskState.ANSWERED.value]),
            )
            .order_by(t.key)
        ):
            assert person_id is not None
            if state == TaskState.ANSWERED.value:
                answered[person_id] += 1
            elif item_key in there:
                due[person_id].append(due_at)
            else:
                continue
            names[person_id] = name or ""
        return tuple(
            ExpertView(
                name=name,
                open=len(due[key]),
                late=sum(at <= now for at in due[key]),
                answered=answered[key],
                due_at=min(due[key], default=None),
            )
            for key, name in sorted(names.items(), key=lambda it: it[1].casefold())
        )

    def _unclear(
        self,
        session: Session,
        version_key: int,
        scope: str,
        parts: Mapping[str | None, Sequence[_Part]],
    ) -> tuple[tuple[UnclearView, ...], bool]:
        """Points of the rubric that experts saw differently, from the newest rounds here."""
        here = [it for found in parts.values() for it in found if it.own]
        if not here:
            return (), False
        # Another rubric has other points, so only the rounds with the newest one can be counted
        # together.
        rubric_key = max(it.round.rubric_key for it in here)
        keys = [it.record.key for it in here if it.round.rubric_key == rubric_key]
        i, t, r = SharedItemRecord, SharedTaskRecord, RowRecord
        said: defaultdict[str, list[list[int]]] = defaultdict(list)
        for row_id, points in session.execute(
            select(r.row_id, t.points)
            .select_from(t)
            .join(i, i.key == t.item_key)
            .join(r, r.rev == i.rev)
            .where(
                i.category_key.in_(keys),
                i.state.in_(
                    [ItemState.AGREED.value, ItemState.DISPUTED.value, ItemState.DECIDED.value]
                ),
                t.state == TaskState.ANSWERED.value,
            )
            .order_by(i.key)
        ):
            said[row_id].append(json.loads(points or "[]"))
        texts = json.loads(session.get_one(RubricRecord, rubric_key).points)
        return (
            tuple(UnclearView(text=texts[it.point - 1], found=it) for it in unclear_points(said)),
            not self._datasets.reviews.is_current(session, scope, rubric_key),
        )

    def allow(self, version_id: str, category: str | None, reason: str) -> None:
        """Release a category although its measure is below the minimum.

        Only where nearly all answers are the same one, because alpha can mislead there.
        """
        self._datasets.draft(version_id)
        reason = reason.strip()
        if not reason:
            raise SharedReviewNotPossibleError(
                "A reason is missing.", next_step="Say why the category is good enough."
            )
        view = next(
            (it for it in self.status(version_id).categories if it.category == category), None
        )
        if view is None or view.state is not AgreementState.BELOW:
            raise SharedReviewNotPossibleError(
                f"{named(category)} is not below the minimum.", next_step="Load the page again."
            )
        if not view.agreement.lopsided:
            raise SharedReviewNotPossibleError(
                "The experts disagree in this category, and that cannot be allowed.",
                next_step="Write the unclear points of the rubric more clearly, then start "
                "another round.",
            )
        t, i = SharedTaskRecord, SharedItemRecord
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            parts = self._parts(session, version)[category]
            part = parts[-1]
            rubric_key = part.round.rubric_key
            judged = [it.record.key for it in parts if it.round.rubric_key == rubric_key]
            people = session.scalars(
                select(t.person_id)
                .join(i, i.key == t.item_key)
                .where(i.category_key.in_(judged), t.state == TaskState.ANSWERED.value)
                .distinct()
            )
            registry.get(Identity).check_not_own_work([it for it in people if it])
            part.record.allowed_reason = reason
            part.record.allowed_by = self._datasets.user()
            part.record.allowed_at = self._datasets.now()
            self._datasets.audit.record(
                "datasets.shared_category_allowed",
                "dataset_version",
                version_id,
                {"round": part.round.id, "rows": view.agreement.rows, "same": view.agreement.same},
                project_id=dataset.project_id,
                session=session,
            )

    def problems(self, session: Session, version: VersionRecord) -> list[tuple[str, str, str]]:
        """What stops a freeze: a code, what is wrong, and the next step."""
        if version.state != VersionState.DRAFT.value:
            return []
        _, dataset = self._datasets.find(session, version.id)
        plan = settings_of(current_plan(session, scope_of(dataset)))
        if plan is None:
            return []
        views = self._views(
            session,
            version,
            plan,
            rows_by_category(session, version.key),
            self._parts(session, version),
        )
        out = []
        for state, code, words, next_step in _PROBLEMS:
            found = [it for it in views if it.state is state]
            if found:
                names = [named(it.category) + _value(it) for it in found[:3]]
                if len(found) > 3:
                    names.append(f"{len(found) - 3} more")
                out.append((code, words.format(_list(names), minimum=plan.minimum), next_step))
        return out


_TO_REVIEW = "Open “Review”, “Several experts”."
_PROBLEMS = (
    (
        AgreementState.NOT_STARTED,
        "datasets.shared_review_not_started",
        "The experts have not judged {} yet.",
        f"{_TO_REVIEW} Start a round there.",
    ),
    (
        AgreementState.WAITING,
        "datasets.shared_review_waiting",
        "Answers of the experts, or decisions, are missing for {}.",
        f"{_TO_REVIEW} It shows whose answers are missing.",
    ),
    (
        AgreementState.GREW,
        "datasets.shared_review_too_old",
        "Many rows came in after the experts judged {}, so their sample does not speak for the "
        "category any more.",
        f"{_TO_REVIEW} Start another round there.",
    ),
    (
        AgreementState.BELOW,
        "datasets.agreement_too_low",
        "The experts agree too little about {}. The lowest agreement for a release is "
        "{minimum:.2f}.",
        f"{_TO_REVIEW} It shows which points of the rubric are unclear. Write them more clearly, "
        "then start another round.",
    ),
)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Part:
    record: SharedCategoryRecord
    round: SharedRoundRecord
    # The number of the version that it belongs to.
    number: int
    own: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class _Facts:
    sample: int
    waiting: int
    late: int
    nobody: int
    disputed: int
    agreement: Agreement


def _state(facts: _Facts, part: _Part, plan: SharedPlan, rows: int) -> AgreementState:
    if not part.own and (facts.waiting or facts.disputed):
        # Nobody can answer in a version that is frozen.
        return AgreementState.NOT_STARTED
    if rows > part.record.rows * (1 + GROWTH):
        return AgreementState.GREW
    if facts.waiting or facts.disputed:
        return AgreementState.WAITING
    if not facts.agreement.rows:
        return AgreementState.NOT_STARTED
    if facts.agreement.alpha is None or facts.agreement.alpha >= plan.minimum:
        return AgreementState.MET
    if part.record.allowed_reason is not None and facts.agreement.lopsided:
        return AgreementState.ALLOWED
    return AgreementState.BELOW


def _value(view: CategoryView) -> str:
    alpha = view.agreement.alpha
    return "" if view.state is not AgreementState.BELOW or alpha is None else f" ({alpha:.2f})"


def _list(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
