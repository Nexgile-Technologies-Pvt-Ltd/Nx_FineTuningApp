"""Several experts judge the same rows, and nobody sees the answers of the others first (DAT-16).

* A **plan** says who judges which category, how many experts each row gets, how much time they
  have, and how much they must agree. It belongs to a model line, like the rubric.
* A **round** takes a sample of each category and gives every row to so many experts.
* When all of them said the same about a row, that is the decision. When they did not, a **third
  person** decides, who has not judged this row before.
* Nobody gets a row that they wrote, or one that comes from a document of theirs.

How much the experts agree is in `agreement.py`. As long as a category of the plan has not reached
the minimum, the version cannot be frozen (DAT-14).

Only a team server knows more than one person, so the desktop app has nothing to share.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections import Counter, defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from itertools import batched
from statistics import median
from typing import TYPE_CHECKING, Any

from sqlalchemy import case, exists, func, select, true, update
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import (
    DatasetsError,
    Message,
    ReviewState,
    RowPurpose,
    VersionFrozenError,
    VersionNotFoundError,
    VersionState,
)
from nx_engine.contracts.security import Identity, Person, Right
from nx_engine.core import registry
from nx_engine.core.ids import new_id
from nx_engine.modules.datasets import store
from nx_engine.modules.datasets.experts import Giving
from nx_engine.modules.datasets.models import (
    DatasetRecord,
    MemberRecord,
    ReviewRecord,
    RowRecord,
    RubricRecord,
    SharedCategoryRecord,
    SharedItemRecord,
    SharedPlanRecord,
    SharedRoundRecord,
    SharedTaskRecord,
    VersionRecord,
)
from nx_engine.modules.datasets.review import (
    Hint,
    NewDecision,
    ReviewDecision,
    TogetherDecision,
    require_reason,
    scope_of,
)
from nx_engine.modules.datasets.shared_plan import (
    GivenAnswer,
    ItemState,
    MyRow,
    MyTask,
    MyTasks,
    MyWork,
    NewSharedAnswer,
    NoSharedTaskError,
    PlanView,
    SharedPlan,
    SharedReviewNotPossibleError,
    Started,
    TaskState,
    named,
    settings_of,
)

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

# The states in which all answers about a row are there.
_JUDGED = (ItemState.AGREED.value, ItemState.DISPUTED.value, ItemState.DECIDED.value)

log = logging.getLogger(__name__)

# How often the app looks for tasks that are late or have nobody.
LOOK_SECONDS = 600.0
CLOSE_SECONDS = 5.0


class SharedReviews:
    def __init__(self, datasets: DatasetsService) -> None:
        self._datasets = datasets

    # The plan

    @staticmethod
    def _people(project_id: str) -> dict[str, Person]:
        found = registry.get(Identity).people_with(Right.REVIEW, project_id)
        return {person.id: person for person in found if not person.is_shared}

    def plan(self, project_id: str, line_id: str | None) -> PlanView:
        with self._datasets.reading() as session:
            found = current_plan(session, line_id or project_id)
            people = sorted(self._people(project_id).values(), key=lambda p: p.name.casefold())
            return PlanView(
                plan=settings_of(found),
                version=0 if found is None else found.version,
                created_by=None if found is None else found.created_by,
                created_at=None if found is None else found.created_at,
                people=tuple(people),
            )

    def set_plan(self, project_id: str, line_id: str | None, plan: SharedPlan | None) -> PlanView:
        """Write a new version of the plan. None switches the review by several experts off."""
        self._datasets.require_writable(line_id)
        if plan is not None:
            self._require_possible(plan, self._people(project_id))
        with self._datasets.session() as session:
            scope = line_id or project_id
            old = current_plan(session, scope)
            if settings_of(old) != plan:
                number = 1 if old is None else old.version + 1
                session.add(
                    SharedPlanRecord(
                        scope=scope,
                        version=number,
                        settings=None if plan is None else plan.model_dump_json(),
                        created_by=self._datasets.user(),
                        created_at=self._datasets.now(),
                    )
                )
                details: dict[str, str | int | bool] = {"version": number, "on": plan is not None}
                if plan is not None:
                    details |= {
                        "categories": len(plan.categories),
                        "reviewers": plan.reviewers,
                        "rows": plan.rows,
                        "days": plan.days,
                        "minimum": f"{plan.minimum:g}",
                    }
                self._datasets.audit.record(
                    "datasets.shared_plan_changed",
                    "dataset_shared_plan",
                    scope,
                    details,
                    project_id=project_id,
                    session=session,
                )
        return self.plan(project_id, line_id)

    @staticmethod
    def _require_possible(plan: SharedPlan, people: Mapping[str, Person]) -> None:
        if not people:
            raise SharedReviewNotPossibleError(
                "The app knows nobody else who may review in this project.",
                next_step="Several people can review together on a team server, after they have "
                "signed in and have a role that may review.",
            )
        chosen = {*plan.deciders, *(p for it in plan.categories for p in it.experts)}
        if chosen - people.keys():
            raise SharedReviewNotPossibleError(
                "Somebody in this plan may not review in this project.",
                next_step="Choose people from the list. It has everybody who may review.",
            )
        for it in plan.categories:
            if not any(len(set(it.experts) - {d}) >= plan.reviewers for d in plan.deciders):
                raise SharedReviewNotPossibleError(
                    f"{named(it.category)} needs {plan.reviewers} experts, and another person "
                    "who decides when they disagree.",
                    next_step="Add an expert, or somebody else who decides.",
                )

    # A round

    def start(self, version_id: str, categories: Collection[str | None] | None = None) -> Started:
        """Take a new sample of these categories, or of all in the plan, and give out the tasks.

        Answers that are still missing in an earlier round of the same category are not needed
        any more. Those that are there count on, as long as the rubric is the same.
        """
        hidden = self._datasets.hidden_rows()
        started = Counter[str]()
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            scope = scope_of(dataset)
            found = current_plan(session, scope)
            plan = settings_of(found)
            if found is None or plan is None:
                raise SharedReviewNotPossibleError(
                    "Nobody has said yet who judges which category.",
                    next_step="Make the plan for the experts first.",
                )
            wanted = [
                it for it in plan.categories if categories is None or it.category in categories
            ]
            if categories is not None and len(wanted) < len(set(categories)):
                raise SharedReviewNotPossibleError(
                    "One of these categories has no experts.",
                    next_step="Add it to the plan first.",
                )
            people = self._people(dataset.project_id)
            rows = rows_by_category(session, version.key)
            round_ = SharedRoundRecord(
                id=new_id(),
                version_key=version.key,
                plan_key=found.key,
                rubric_key=self._datasets.reviews.current_or_proposed(session, scope).key,
                started_by=self._datasets.user(),
                started_at=self._datasets.now(),
            )
            session.add(round_)
            session.flush()
            giving = Giving(self._datasets, session, plan, people)
            for it in wanted:
                keys = self._sample(session, version.key, it.category, round_, hidden)
                chosen: list[tuple[int, int, list[str]]] = []
                for part in batched(keys, 100):
                    if len(chosen) >= plan.rows:
                        break
                    authors = giving.authors(rev for _, rev in part)
                    for row_key, rev in part:
                        experts = giving.choose(it.experts, authors[rev], plan.reviewers, str(rev))
                        if experts is None:
                            started["passed_over"] += 1
                            continue
                        chosen.append((row_key, rev, experts))
                        if len(chosen) >= plan.rows:
                            break
                if chosen:
                    self._close(session, round_, it.category, [key for key, _, _ in chosen])
                    self._give_out(session, round_, it.category, rows[it.category], chosen, giving)
                    started["rows"] += len(chosen)
            if not started["rows"]:
                raise SharedReviewNotPossibleError(
                    f"{started['passed_over']:,} rows are left, and too few experts may judge "
                    "them. Nobody judges a row that they wrote, or that comes from a document of "
                    "theirs."
                    if started["passed_over"]
                    else "Several experts have judged every row of these categories with this "
                    "rubric.",
                    next_step="Add experts to the plan."
                    if started["passed_over"]
                    else "Write the unclear points of the rubric more clearly, or add rows.",
                )
            self._datasets.audit.record(
                "datasets.shared_review_started",
                "dataset_version",
                version_id,
                {"round": round_.id, "rows": started["rows"], "plan": found.version},
                project_id=dataset.project_id,
                session=session,
            )
        return Started(rows=started["rows"], passed_over=started["passed_over"])

    @staticmethod
    def _sample(
        session: Session,
        version_key: int,
        category: str | None,
        round_: SharedRoundRecord,
        hidden: Collection[str],
    ) -> list[tuple[int, int]]:
        """Rows to judge, in a random order that the round always gives again.

        First come rows that nobody has judged. A small category has none left after its first
        round. Then come those of a round that ended before all answers were there, and those that
        have a decision, except by several experts with this rubric. Their new decision replaces it.
        """
        m, r, d, i = MemberRecord, RowRecord, ReviewRecord, SharedItemRecord
        c, o = SharedCategoryRecord, SharedRoundRecord
        rounds = select(i.row_key).join(c, c.key == i.category_key).join(o, o.key == c.round_key)
        judged = rounds.with_only_columns(i.rev).where(
            o.rubric_key == round_.rubric_key, i.state.in_(_JUDGED)
        )
        found = session.execute(
            select(
                m.row_key,
                m.rev,
                r.row_id,
                case(
                    (m.review != ReviewState.UNREVIEWED.value, 2),
                    (m.row_key.in_(rounds.where(o.version_key == version_key)), 1),
                    else_=0,
                ),
            )
            .join(r, r.rev == m.rev)
            .outerjoin(d, d.key == m.review_key)
            .where(
                m.version_key == version_key,
                m.left_out.is_(None),
                r.category.is_not_distinct_from(category),
                # There is no answer to judge in a row that is only a question.
                r.purpose != RowPurpose.QUESTION.value,
                # A row that was edited has another text now than the one that they judged.
                func.coalesce(d.rev, m.rev).not_in(judged),
            )
        )
        ordered = sorted(
            (turn, hashlib.sha256(f"{round_.id} {row_id}".encode()).digest(), row_key, rev)
            for row_key, rev, row_id, turn in found
            if row_id not in hidden
        )
        return [(row_key, rev) for _, _, row_key, rev in ordered]

    @staticmethod
    def _close(
        session: Session,
        round_: SharedRoundRecord,
        category: str | None,
        again: Sequence[int],
    ) -> None:
        """End what is open in this category. Of the rows in `again`, only the new round counts.

        A disagreement about the same rubric still waits for a decision, because it counts.
        """
        i, c, o = SharedItemRecord, SharedCategoryRecord, SharedRoundRecord
        items = (
            select(i.key)
            .join(c, c.key == i.category_key)
            .join(o, o.key == c.round_key)
            .where(o.version_key == round_.version_key)
        )
        disputed = i.state == ItemState.DISPUTED.value
        open_ones = items.where(
            c.category.is_not_distinct_from(category),
            (i.state == ItemState.OPEN.value) | (disputed & (o.rubric_key != round_.rubric_key)),
        )
        _set_items(session, session.scalars(open_ones).all(), ItemState.CLOSED)
        for part in batched(again, store.BATCH):
            agreed = items.where(i.row_key.in_(part), i.state == ItemState.AGREED.value)
            _set_items(session, session.scalars(agreed).all(), ItemState.DECIDED)

    def _give_out(
        self,
        session: Session,
        round_: SharedRoundRecord,
        category: str | None,
        rows: int,
        chosen: Sequence[tuple[int, int, list[str]]],
        giving: Giving,
    ) -> None:
        part = SharedCategoryRecord(
            round_key=round_.key,
            category=category,
            rows=rows,
            allowed_reason=None,
            allowed_by=None,
            allowed_at=None,
        )
        session.add(part)
        session.flush()
        items = [
            SharedItemRecord(
                category_key=part.key,
                row_key=row_key,
                rev=rev,
                state=ItemState.OPEN.value,
                decided_by=None,
                decided_at=None,
            )
            for row_key, rev, _ in chosen
        ]
        session.add_all(items)
        session.flush()
        for item, (_, _, experts) in zip(items, chosen, strict=True):
            for person_id in experts:
                session.add(giving.task(item.key, person_id, self._datasets.now()))
        session.flush()

    # What an expert does

    def mine(self, version_id: str) -> MyTasks:
        """The rows that wait for the person who asks: first those to judge, then those to decide
        about."""
        me = registry.get(Identity).current().id
        hidden = self._datasets.hidden_rows()
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find(session, version_id)
            if not me or version.state != VersionState.DRAFT.value:
                return MyTasks(tasks=(), answered=0)
            found = self._waiting(session, version, dataset, me)
            answered = session.scalar(
                select(func.count())
                .select_from(SharedTaskRecord)
                .join(SharedItemRecord, SharedItemRecord.key == SharedTaskRecord.item_key)
                .join(
                    SharedCategoryRecord,
                    SharedCategoryRecord.key == SharedItemRecord.category_key,
                )
                .join(SharedRoundRecord, SharedRoundRecord.key == SharedCategoryRecord.round_key)
                .where(
                    SharedRoundRecord.version_key == version.key,
                    SharedTaskRecord.person_id == me,
                    SharedTaskRecord.state == TaskState.ANSWERED.value,
                )
            )
        return MyTasks(
            tasks=tuple(it for it in found if it.row_id not in hidden), answered=answered or 0
        )

    def _waiting(
        self,
        session: Session,
        version: VersionRecord,
        dataset: DatasetRecord,
        me: str,
        only: str | None = None,
    ) -> list[MyTask]:
        """What waits for this person: all of it, or `only` this row."""
        i, t, r = SharedItemRecord, SharedTaskRecord, RowRecord
        this = true() if only is None else r.row_id == only
        now = self._datasets.now()
        to_judge = [
            MyTask(row_id=row_id, due_at=due, late=due <= now)
            for row_id, due in session.execute(
                live(select(r.row_id, t.due_at), version.key)
                .join(t, t.item_key == i.key)
                .where(t.person_id == me, t.state == TaskState.OPEN.value, this)
                .order_by(i.key)
            )
        ]
        plan = settings_of(current_plan(session, scope_of(dataset)))
        if plan is None or me not in plan.deciders:
            return to_judge
        judged = exists().where(
            t.item_key == i.key, t.person_id == me, t.state == TaskState.ANSWERED.value
        )
        found = session.execute(
            live(select(r.row_id, i.rev), version.key)
            .where(i.state == ItemState.DISPUTED.value, ~judged, this)
            .order_by(i.key)
        ).all()
        giving = Giving(self._datasets, session, plan, self._people(dataset.project_id))
        authors = giving.authors(rev for _, rev in found)
        return to_judge + [
            MyTask(row_id=row_id, decides=True)
            for row_id, rev in found
            if giving.may_judge(me, authors[rev])
        ]

    def _my_task(self, version_id: str, row_id: str) -> MyTask:
        me = registry.get(Identity).current().id
        with self._datasets.reading() as session:
            version, dataset = self._datasets.find(session, version_id)
            if me and version.state == VersionState.DRAFT.value:
                for task in self._waiting(session, version, dataset, me, row_id):
                    return task
        raise NoSharedTaskError(
            "This row does not wait for you.",
            next_step="Go back to your list. The row may have gone to another person after its "
            "due date, or it was changed or taken out.",
        )

    def row(self, version_id: str, row_id: str) -> MyRow:
        """A row that waits for the person who asks, without a word about the other answers.

        Only somebody who has to decide sees them, and then all of them are there.
        """
        self._datasets.require_visible(row_id)
        task = self._my_task(version_id, row_id)
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            item, round_ = self._item(session, version.key, row_id)
            rubric = session.get_one(RubricRecord, round_.rubric_key)
            answers = self._answers(session, [item.key])[item.key] if task.decides else ()
            details = self._datasets.trails.details(version_id, row_id)
            return MyRow(
                task=task,
                # What somebody decided before stays out, so that it leads nobody.
                details=replace(
                    details,
                    row=replace(details.row, review=ReviewState.UNREVIEWED),
                    review=None,
                ),
                rubric=self._datasets.reviews.view(rubric),
                answers=tuple(_given(it, rubric) for it in answers),
            )

    @staticmethod
    def _item(
        session: Session, version_key: int, row_id: str, *, change: bool = False
    ) -> tuple[SharedItemRecord, SharedRoundRecord]:
        """The row in its newest round. `change` keeps others from answering at the same moment."""
        i, o = SharedItemRecord, SharedRoundRecord
        query = live(select(i, o), version_key).where(RowRecord.row_id == row_id)
        found = session.execute(
            (query.with_for_update(of=i) if change else query).order_by(o.key.desc()).limit(1)
        ).one_or_none()
        if found is None:
            raise NoSharedTaskError(
                "This row is in no review by several experts.",
                next_step="Go back to your list.",
            )
        return found[0], found[1]

    @staticmethod
    def _answers(
        session: Session, item_keys: Collection[int]
    ) -> defaultdict[int, list[SharedTaskRecord]]:
        """The answers about each row, in a random order that is the same each time."""
        t = SharedTaskRecord
        out: defaultdict[int, list[SharedTaskRecord]] = defaultdict(list)
        for keys in batched(item_keys, store.BATCH):
            for task in session.scalars(
                select(t).where(t.item_key.in_(keys), t.state == TaskState.ANSWERED.value)
            ):
                out[task.item_key].append(task)
        for tasks in out.values():
            tasks.sort(key=lambda it: hashlib.sha256(f"{it.key} {it.person_id}".encode()).digest())
        return out

    def answer(self, version_id: str, row_id: str, said: NewSharedAnswer) -> None:
        """Store what an expert says about a row. It cannot be changed any more.

        With the last answer, the row is decided when all said the same.
        """
        self._datasets.draft(version_id)
        self._datasets.require_visible(row_id)
        if self._my_task(version_id, row_id).decides:
            raise SharedReviewNotPossibleError(
                "All experts have judged this row, and you decide about it.",
                next_step="Load the page again, then decide.",
            )
        me = registry.get(Identity).current().id
        t = SharedTaskRecord
        with self._datasets.session() as session:
            version, dataset = self._datasets.find_draft(session, version_id)
            item, round_ = self._item(session, version.key, row_id, change=True)
            task = session.scalar(
                select(t).where(
                    t.item_key == item.key, t.person_id == me, t.state == TaskState.OPEN.value
                )
            )
            if task is None:
                raise NoSharedTaskError(
                    "This row does not wait for you any more.", next_step="Go back to your list."
                )
            rubric = session.get_one(RubricRecord, round_.rubric_key)
            decision = NewDecision(**said.model_dump())
            require_reason(decision, len(json.loads(rubric.points)))
            task.state = TaskState.ANSWERED.value
            task.answer = said.decision.value
            task.points = json.dumps(sorted(set(said.points)))
            task.comment = said.comment.strip()
            task.seconds = round(said.seconds, 1)
            task.answered_at = self._datasets.now()
            session.flush()
            complete = not session.scalar(
                select(exists().where(t.item_key == item.key, t.state == TaskState.OPEN.value))
            )
            same = len({it.answer for it in self._answers(session, [item.key])[item.key]}) == 1
            if complete:
                item.state = (ItemState.AGREED if same else ItemState.DISPUTED).value
            self._datasets.audit.record(
                "datasets.shared_answer_sent",
                "dataset_row",
                row_id,
                # What the answer was stays out, because others may still have to judge the row.
                {"version_id": version_id, "round": round_.id},
                project_id=dataset.project_id,
                session=session,
            )
        if complete and same:
            self._apply(version_id, row_id)

    def _apply(self, version_id: str, row_id: str) -> None:
        """All experts said the same. That is the decision about the row."""
        with self._datasets.reading() as session:
            version, _ = self._datasets.find(session, version_id)
            item, round_ = self._item(session, version.key, row_id)
            answers = self._answers(session, [item.key])[item.key]
            points = {p for it in answers for p in json.loads(it.points or "[]")}
            comments = dict.fromkeys(it.comment for it in answers if it.comment)
            said = NewDecision(
                decision=ReviewDecision(answers[0].answer or ""),
                points=sorted(points),
                comment="\n\n".join(comments)[:2000],
                seconds=median(it.seconds or 0 for it in answers),
            )
            names = sorted({it.person_name or "" for it in answers}, key=str.casefold)
            together = TogetherDecision(rubric_key=round_.rubric_key, names=", ".join(names))
        self._datasets.reviews.decide(version_id, row_id, said, together=together)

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
    ) -> Hint | None:
        """A third person decides about a row on which the experts disagree."""
        self._datasets.draft(version_id)
        if not self._my_task(version_id, row_id).decides:
            raise SharedReviewNotPossibleError(
                "You judge this row together with others, so another person decides about it.",
                next_step="Send your answer. It counts as much as the others.",
            )
        with self._datasets.reading() as session:
            version, _ = self._datasets.find_draft(session, version_id)
            item, round_ = self._item(session, version.key, row_id)
            item_key, rubric_key = item.key, round_.rubric_key
        hint = self._datasets.reviews.decide(
            version_id,
            row_id,
            said,
            messages=messages,
            chosen=chosen,
            rejected=rejected,
            reason=reason,
            together=TogetherDecision(rubric_key=rubric_key, names=self._datasets.user()),
        )
        with self._datasets.session() as session:
            self._set_decided(session, item_key, self._datasets.user())
        return hint

    def _set_decided(self, session: Session, item_key: int, name: str) -> None:
        item = session.get_one(SharedItemRecord, item_key)
        item.state = ItemState.DECIDED.value
        item.decided_by = name
        item.decided_at = self._datasets.now()

    def my_work(self, project_id: str) -> list[MyWork]:
        """The drafts in which something waits for the person who asks."""
        me = registry.get(Identity).current().id
        if not me:
            return []
        i, c, o = SharedItemRecord, SharedCategoryRecord, SharedRoundRecord
        v, d = VersionRecord, DatasetRecord
        with self._datasets.reading() as session:
            drafts = session.execute(
                select(v.id, v.number, d.name)
                .join(d, d.id == v.dataset_id)
                .where(
                    d.project_id == project_id,
                    v.state == VersionState.DRAFT.value,
                    exists().where(
                        o.version_key == v.key,
                        c.round_key == o.key,
                        i.category_key == c.key,
                        i.state.in_([ItemState.OPEN.value, ItemState.DISPUTED.value]),
                    ),
                )
                .order_by(v.key.desc())
            ).all()
        out = []
        for version_id, number, name in drafts:
            tasks = self.mine(version_id).tasks
            open_ones = [it for it in tasks if not it.decides]
            to_decide = len(tasks) - len(open_ones)
            if open_ones or to_decide:
                out.append(
                    MyWork(
                        version_id=version_id,
                        dataset_name=name,
                        number=number,
                        open=len(open_ones),
                        late=sum(it.late for it in open_ones),
                        to_decide=to_decide,
                        due_at=min((it.due_at for it in open_ones if it.due_at), default=None),
                    )
                )
        return out

    def holds(self, session: Session, version_key: int, row_key: int) -> bool:
        """Experts still judge this row, so nobody may decide about it alone."""
        found = self.held(version_key).where(SharedItemRecord.row_key == row_key).limit(1)
        return session.scalar(found) is not None

    @staticmethod
    def held(version_key: int) -> Any:
        """The keys of the rows that experts still judge, for a query."""
        return live(select(SharedItemRecord.row_key), version_key).where(
            SharedItemRecord.state != ItemState.AGREED.value
        )

    # Late tasks, and people who left

    def look_after_all(self) -> int:
        """Look after every draft of this server, and say how many tasks went to others."""
        i, c, o, v = SharedItemRecord, SharedCategoryRecord, SharedRoundRecord, VersionRecord
        with registry.get(Identity).whole_server():
            with self._datasets.reading() as session:
                ids = session.scalars(
                    select(v.id)
                    .where(
                        v.state == VersionState.DRAFT.value,
                        exists().where(
                            o.version_key == v.key,
                            c.round_key == o.key,
                            i.category_key == c.key,
                            i.state.in_(
                                [
                                    ItemState.OPEN.value,
                                    ItemState.DISPUTED.value,
                                    ItemState.AGREED.value,
                                ]
                            ),
                        ),
                    )
                    .order_by(v.key)
                ).all()
            return sum(self.look_after(version_id) for version_id in ids)

    def look_after(self, version_id: str) -> int:
        """Give late tasks, and those of people who left, to others. Close what is gone.

        Answers stay, also those of people who left.
        """
        hidden = self._datasets.hidden_rows()
        moved = Counter[str]()
        with self._datasets.session() as session:
            try:
                version, dataset = self._datasets.find_draft(session, version_id)
            except (VersionFrozenError, VersionNotFoundError):
                return 0
            to_apply = self._tidy(session, version.key, hidden)
            plan = settings_of(current_plan(session, scope_of(dataset)))
            people = self._people(dataset.project_id)
            if plan is not None:
                giving = Giving(self._datasets, session, plan, people)
                self._move(session, version.key, plan, giving, moved)
            if moved:
                self._datasets.audit.record(
                    "datasets.shared_tasks_moved",
                    "dataset_version",
                    version_id,
                    {"late": moved["late"], "left": moved["left"], "nobody": moved["nobody"]},
                    project_id=dataset.project_id,
                    session=session,
                )
        for row_id in to_apply:
            try:
                self._apply(version_id, row_id)
            except DatasetsError:
                log.warning("The answers of the experts could not be used for a row.")
        return moved["late"] + moved["left"]

    def _tidy(self, session: Session, version_key: int, hidden: Collection[str]) -> list[str]:
        """Close rows that were changed or taken out. Returns the rows whose decision is missing,
        because the app stopped after the last answer."""
        i, t, m = SharedItemRecord, SharedTaskRecord, MemberRecord
        c, o, r, d = SharedCategoryRecord, SharedRoundRecord, RowRecord, ReviewRecord
        last_answer = (
            select(func.max(t.answered_at))
            .where(t.item_key == i.key)
            .correlate(i)
            .scalar_subquery()
        )
        found = session.execute(
            select(i.key, i.state, i.rev, m.rev, m.left_out, d.decided_at, last_answer, r.row_id)
            .select_from(i)
            .join(c, c.key == i.category_key)
            .join(o, o.key == c.round_key)
            .outerjoin(m, (m.version_key == o.version_key) & (m.row_key == i.row_key))
            .outerjoin(r, r.rev == m.rev)
            .outerjoin(d, d.key == m.review_key)
            .where(
                o.version_key == version_key,
                i.state.in_(
                    [ItemState.OPEN.value, ItemState.DISPUTED.value, ItemState.AGREED.value]
                ),
            )
        ).all()
        gone, to_apply = [], []
        for key, state, rev, now_rev, left_out, decided_at, answered_at, row_id in found:
            # An older decision is the one that this round replaces.
            decided = decided_at and answered_at and decided_at >= answered_at
            if state == ItemState.DISPUTED.value and decided:
                # The app stopped before it could note that the third person had decided.
                self._set_decided(session, key, "")
            elif state != ItemState.AGREED.value:
                if now_rev != rev or left_out is not None or row_id in hidden:
                    gone.append(key)
            elif not decided and (now_rev, left_out) == (rev, None) and row_id not in hidden:
                to_apply.append(row_id)
        _set_items(session, gone, ItemState.GONE)
        return to_apply

    def _move(
        self,
        session: Session,
        version_key: int,
        plan: SharedPlan,
        giving: Giving,
        moved: Counter[str],
    ) -> None:
        i, t = SharedItemRecord, SharedTaskRecord
        c, o = SharedCategoryRecord, SharedRoundRecord
        now = self._datasets.now()
        tasks = [
            (task, category, rev)
            for task, category, rev in session.execute(
                select(t, c.category, i.rev)
                .join(i, i.key == t.item_key)
                .join(c, c.key == i.category_key)
                .join(o, o.key == c.round_key)
                .where(o.version_key == version_key, t.state == TaskState.OPEN.value)
                .order_by(t.key)
            )
            if task.due_at <= now or task.person_id not in giving.people
        ]
        if not tasks:
            return
        experts = {it.category: it.experts for it in plan.categories}
        authors = giving.authors(rev for _, _, rev in tasks)
        # Everybody who has or had the row, and whether their answer still counts for it.
        involved: defaultdict[int, dict[str, bool]] = defaultdict(dict)
        for keys in batched({task.item_key for task, _, _ in tasks}, store.BATCH):
            for item_key, person, state in session.execute(
                select(t.item_key, t.person_id, t.state).where(
                    t.item_key.in_(keys), t.person_id.is_not(None)
                )
            ):
                involved[item_key][person or ""] = state != TaskState.MOVED.value
        for task, category, rev in tasks:
            had = involved[task.item_key]
            possible = [p for p in experts.get(category, ()) if p not in had]
            judges = [p for p, counts in had.items() if counts and p != task.person_id]
            chosen = giving.choose(possible, authors[rev], 1, str(rev), judged=judges)
            here = task.person_id in giving.people
            if chosen is not None:
                task.state = TaskState.MOVED.value
                session.add(giving.task(task.item_key, chosen[0], now))
                had[chosen[0]] = True
                moved["late" if here else "left"] += 1
            elif not here and task.person_id is not None:
                # It waits until the plan has another expert.
                task.state = TaskState.MOVED.value
                session.add(giving.task(task.item_key, None, now))
                moved["nobody"] += 1
        session.flush()

    def forget(self, session: Session, version_key: int) -> None:
        """Remove everything about a deleted version. The comments can quote its rows."""
        i, t = SharedItemRecord, SharedTaskRecord
        c, o = SharedCategoryRecord, SharedRoundRecord
        rounds = select(o.key).where(o.version_key == version_key)
        parts = select(c.key).where(c.round_key.in_(rounds))
        items = select(i.key).where(i.category_key.in_(parts))
        for table, condition in (
            (t, t.item_key.in_(items)),
            (i, i.category_key.in_(parts)),
            (c, c.round_key.in_(rounds)),
            (o, o.version_key == version_key),
        ):
            session.execute(
                table.__table__.delete().where(condition)  # type: ignore[attr-defined]
            )


def current_plan(session: Session, scope: str) -> SharedPlanRecord | None:
    p = SharedPlanRecord
    return session.scalar(select(p).where(p.scope == scope).order_by(p.version.desc()).limit(1))


def rows_by_category(session: Session, version_key: int) -> dict[str | None, int]:
    """How many rows with an answer each category has now."""
    m, r = MemberRecord, RowRecord
    found = session.execute(
        select(r.category, func.count())
        .select_from(m)
        .join(r, r.rev == m.rev)
        .where(
            m.version_key == version_key,
            m.left_out.is_(None),
            r.purpose != RowPurpose.QUESTION.value,
        )
        .group_by(r.category)
    )
    return {category: count for category, count in found}


class Watch:
    """Looks after late tasks again and again, in a thread of its own."""

    def __init__(self, reviews: SharedReviews, seconds: float = LOOK_SECONDS) -> None:
        self._reviews = reviews
        self._seconds = seconds
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, name="datasets-experts", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def close(self) -> None:
        self._closed.set()
        if self._thread.is_alive():
            self._thread.join(CLOSE_SECONDS)

    def _run(self) -> None:
        while not self._closed.wait(self._seconds):
            try:
                self._reviews.look_after_all()
            except Exception:
                # Without this, one bad moment would end it for good, and nobody would notice.
                log.exception("The tasks of the experts could not be looked after.")


def live(query: Any, version_key: int) -> Any:
    """Rows of a round that still stand in the version with the text that the experts judge.

    A row that they rejected is left out of the version, and still counts here.
    """
    i, c, o, m = SharedItemRecord, SharedCategoryRecord, SharedRoundRecord, MemberRecord
    states = [ItemState.OPEN.value, ItemState.DISPUTED.value, ItemState.AGREED.value]
    return (
        query.select_from(i)
        .join(c, c.key == i.category_key)
        .join(o, o.key == c.round_key)
        .join(m, (m.version_key == o.version_key) & (m.row_key == i.row_key) & (m.rev == i.rev))
        .join(RowRecord, RowRecord.rev == i.rev)
        .where(
            o.version_key == version_key,
            i.state.in_(states),
            (i.state == ItemState.AGREED.value) | m.left_out.is_(None),
        )
    )


def _set_items(session: Session, keys: Collection[int], state: ItemState) -> None:
    i, t = SharedItemRecord, SharedTaskRecord
    for part in batched(keys, store.BATCH):
        session.execute(
            update(i)
            .where(i.key.in_(part))
            .values(state=state.value)
            .execution_options(synchronize_session=False)
        )
        session.execute(
            update(t)
            .where(t.item_key.in_(part), t.state == TaskState.OPEN.value)
            .values(state=TaskState.CLOSED.value)
            .execution_options(synchronize_session=False)
        )


def _given(task: SharedTaskRecord, rubric: RubricRecord) -> GivenAnswer:
    texts = json.loads(rubric.points)
    return GivenAnswer(
        decision=ReviewDecision(task.answer or ""),
        points=tuple(texts[p - 1] for p in json.loads(task.points or "[]")),
        comment=task.comment or "",
    )
