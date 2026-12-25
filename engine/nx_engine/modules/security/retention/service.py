"""Deletes what is too old, once a day, and writes a certificate about it (ADM-10).

Each item is noted before it is deleted, and again afterwards. So after a stop in the middle, the next start
knows which one it was, deletes the rest of it, and goes on. A round without anything to delete leaves nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from itertools import islice
from typing import Any, Final

import sqlalchemy as sa

from nx_engine.contracts.projects import Project, Projects
from nx_engine.contracts.security import (
    THE_APP,
    AuditCategory,
    AuditResult,
    BackupsHold,
    DataKind,
    DeletedNow,
    DeletionResult,
    Keeper,
    StillInUseError,
    StoredItem,
    UnderHoldError,
)
from nx_engine.core import registry
from nx_engine.core.errors import NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.alerts.service import Alerts
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.models import DeletedItemRow, DeletionRow, Sessions, SettingRow
from nx_engine.modules.security.retention.backups import in_backups
from nx_engine.modules.security.retention.holds import Holds
from nx_engine.modules.security.retention.keepers import (
    ActivityLogKeeper,
    DatasetKeeper,
    DocumentKeeper,
)
from nx_engine.modules.security.retention.limits import (
    TITLES,
    Limit,
    Limits,
    Plan,
    TimeLimitNotValidError,
    plan,
)
from nx_engine.modules.security.retention.questions import Choice, Question, Questions

_log = logging.getLogger(__name__)

EVERY: Final = timedelta(days=1)
_LAST_ROUND: Final = "retention.last_round"
_DELETING, _DELETED, _FAILED = "deleting", "deleted", "failed"
PREVIEW: Final = 100
"""Items that the preview shows of each kind of data in each project (proposed)."""
_AT_ONCE: Final = 100
_IN_USE: Final = "Somebody has confirmed it, although something still needed it."
_NOBODY_GOES_ON: Final = timedelta(hours=1)
"""After this time the daily round ends a deletion that somebody has asked for (proposed). Until then it may
still go on, perhaps in the process of a job."""
_NUMBERS: Final = {("router", DataKind.LOG): "traffic"}
"""Data from which the charts of a model line count something for each day, and the name of that chart (#56).
The costs stay in the ledger, and `monitoring` keeps its numbers when the answers go."""


class DeletionNotFoundError(NotFoundError):
    code = "security.deletion_not_found"

    def __init__(self) -> None:
        super().__init__("This deletion does not exist.", next_step="Load the page again.")


@dataclass(frozen=True, slots=True, kw_only=True)
class Coming:
    """An item that the rules want to delete."""

    item: StoredItem
    on: datetime
    is_held: bool
    question: Question | None
    """Somebody has to decide first, or has decided to keep it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ComingGroup:
    plan: Plan
    project_name: str | None
    items: Sequence[Coming]
    there_are_more: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class Deletion:
    id: str
    started_at: datetime
    finished_at: datetime | None
    items: int
    failed: int
    with_rest: int
    backups: BackupsHold | None
    digest: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class DeletedItem:
    position: int
    module: str
    kind: str
    id: str
    name: str
    project_id: str | None
    since: datetime
    content_digest: str | None
    rule: str
    decided: str | None
    state: str
    at: datetime
    left: Sequence[str]
    problem: str | None


class RetentionService:
    """Implements `nx_engine.contracts.security.Retention`, and has what the own screen needs."""

    def __init__(
        self,
        sessions: Sessions,
        audit: AuditService,
        alerts: Alerts,
        sent_until: Callable[[], int | None],
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        """`sent_until`: the clean-up of the activity log waits for a SIEM up to this entry."""
        self._sessions = sessions
        self._audit = audit
        self.now = now
        self._sent_until = sent_until
        self.holds = Holds(sessions, audit, alerts, now)
        self.limits = Limits(sessions, audit, now)
        self.questions = Questions(sessions, audit, now)
        self._lock = threading.Lock()
        self._one_round = threading.Lock()
        self._stopping = threading.Event()
        self._keepers: dict[str, Keeper] = {}
        for keeper in (
            DocumentKeeper(self._is_deleted),
            DatasetKeeper(),
            ActivityLogKeeper(audit, self._log_stops),
        ):
            self.register(keeper)

    def _log_stops(self) -> Sequence[int]:
        held, sent = self.holds.first_entry_held(), self._sent_until()
        return [*([held - 1] if held else ()), *([sent] if sent is not None else ())]

    # -- for the other modules -------------------------------------------------------------- #

    def register(self, keeper: Keeper) -> None:
        with self._lock:
            self._keepers[keeper.module] = keeper

    def held_projects(self) -> Collection[str]:
        return self.holds.held_projects()

    def refuse_held(self, *, project_id: str | None = None, object_id: str | None = None) -> None:
        self.holds.refuse_held(project_id=project_id, object_id=object_id)

    def backups(self) -> BackupsHold:
        return in_backups(self.now())

    def delete_now(
        self, items: Sequence[StoredItem], *, why: str, although_in_use: bool = False
    ) -> DeletionResult:
        for item in items:
            self.refuse_held(project_id=item.project_id, object_id=item.id)
        order = list(DataKind)
        round_id, done = None, list[DeletedNow]()
        decided = _IN_USE if although_in_use else None
        for item in sorted(items, key=lambda it: order.index(it.kind)):
            keepers = self.keepers(item.kind)
            if not keepers:
                says = f"No part of the app can delete {TITLES[item.kind]} yet."
                done.append(DeletedNow(item=item, module="", deleted=False, problem=says))
            for keeper in keepers:
                round_id, position = self._note(round_id, keeper, item, why, decided, asked=True)
                done.append(self._delete_asked(round_id, position, keeper, item, although_in_use))
        if round_id is not None:
            self._finish(round_id)
        return DeletionResult(certificate_id=round_id, items=tuple(done))

    def forget_project(self, project_id: str) -> None:
        self.limits.forget_project(project_id)
        self.questions.forget_project(project_id)

    def set_limit(
        self, kind: DataKind, project_id: str | None, days: int, *, is_law: bool, why: str
    ) -> Limit:
        if not self.keepers(kind):
            raise TimeLimitNotValidError(
                f"No part of the app can delete {TITLES[kind]} by a time limit yet.",
                next_step="Choose another kind of data.",
            )
        if project_id is not None:
            registry.get(Projects).get(project_id)  # it says when there is none
        return self.limits.set(kind, project_id, days, is_law=is_law, why=why)

    # -- what the rules say ------------------------------------------------------------------- #

    def keepers(self, kind: DataKind) -> list[Keeper]:
        with self._lock:
            return [it for it in self._keepers.values() if kind in it.kinds]

    def plans(self, at: datetime) -> list[tuple[Plan, Project | None]]:
        """For every kind of data in every project, and for what belongs to none."""
        limits = self.limits.all()
        if not limits:
            return []
        projects = registry.get(Projects).list_projects(include_archived=True)
        return [
            (found, project)
            for kind in DataKind
            if self.keepers(kind)
            for project in (*projects, None)
            if (found := plan(limits, kind, project.id if project else None, at))
        ]

    def coming(self, within: timedelta) -> list[ComingGroup]:
        """What the next rounds delete, and what stays because of a hold or a decision."""
        now, groups = self.now(), list[ComingGroup]()
        until = now + within
        for found, project in self.plans(until):
            limit = found.law or found.limit
            earliest = max(limit.from_at, now)
            items = list(
                islice(self._older(found, until - timedelta(days=limit.days)), PREVIEW + 1)
            )
            held = self.holds.held_among(it for _, it in items)
            groups.append(
                ComingGroup(
                    plan=found,
                    project_name=project.name if project else None,
                    items=[
                        Coming(
                            item=item,
                            on=max(item.since + timedelta(days=limit.days), earliest),
                            is_held=item.id in held,
                            question=self._question(found, item),
                        )
                        for _, item in items[:PREVIEW]
                    ],
                    there_are_more=len(items) > PREVIEW,
                )
            )
        return [it for it in groups if it.items]

    def _older(self, found: Plan, moment: datetime) -> Iterator[tuple[Keeper, StoredItem]]:
        for keeper in self.keepers(found.kind):
            for item in keeper.older_than(found.kind, moment, project_id=found.project_id):
                yield keeper, item

    def _question(self, found: Plan, item: StoredItem) -> Question | None:
        """What stands between this item and its deletion. None: nothing."""
        now = self.now()
        if found.law and item.since >= now - timedelta(days=found.limit.days):
            about_law = self.questions.ask_about_law(found)
            if about_law.choice is not Choice.DELETE:
                return about_law
        return self.questions.about_item(item)

    # -- the round of each day ------------------------------------------------------------------ #

    def next_round(self) -> datetime:
        with self._sessions.read_session() as session:
            row = session.get(SettingRow, _LAST_ROUND)
        return datetime.fromisoformat(row.value) + EVERY if row else self.now()

    def work(self) -> bool:
        """For the thread. It also ends at once what a stop has cut off."""
        if self._unfinished() is not None or self.next_round() <= self.now():
            self.run()
        return True

    def stop(self) -> None:
        self._stopping.set()

    def run(self) -> str | None:
        """One round. Returns the ID of its certificate, or None when nothing was deleted."""
        with self._one_round:
            now = self.now()
            open_round = self._unfinished()
            if open_round is not None:
                self._go_on(open_round)
            plans = [found for found, _ in self.plans(now)]
            self._forget_old_questions(now)
            for found in plans:
                for keeper, item in self._due(found, now):
                    if self._stopping.is_set():
                        return open_round
                    open_round = self._take(open_round, keeper, found, item)
            if open_round is not None:
                self._note_removed_numbers(open_round, plans)
                if not self._finish(open_round):
                    open_round = None
            with self._sessions.session() as session:
                session.merge(SettingRow(name=_LAST_ROUND, value=now.isoformat()))
            return open_round

    def _forget_old_questions(self, now: datetime) -> None:
        """Those about two rules that do not meet any more, today or when a rule begins or ends."""
        limits = self.limits.all()
        moments = {
            now,
            *(it.from_at for it in limits),
            *(it.until_at for it in limits if it.until_at),
        }
        self.questions.forget_old_laws(
            [it for at in moments if at >= now for it, _ in self.plans(at)]
        )

    def _due(self, found: Plan, now: datetime) -> Iterator[tuple[Keeper, StoredItem]]:
        """What goes today: old enough, under no hold, and with nothing to decide."""
        limit = found.law or found.limit
        older = self._older(found, now - timedelta(days=limit.days))
        while some := list(islice(older, _AT_ONCE)):
            held = self.holds.held_among(item for _, item in some)
            for keeper, item in some:
                if item.id in held:
                    continue
                question = self._question(found, item)
                if question is None or question.choice is Choice.DELETE:
                    yield keeper, item

    def _take(
        self, open_round: str | None, keeper: Keeper, found: Plan, item: StoredItem
    ) -> str | None:
        question = self.questions.about_item(item)
        decided = question if question and question.choice is Choice.DELETE else None
        limit, by_law = self._limit_of(found)
        decided = decided or by_law
        open_round, position = self._note(
            open_round, keeper, item, limit.in_words(), decided.in_words() if decided else None
        )
        self._delete(open_round, position, keeper, item, although_in_use=question is not None)
        return open_round

    def _limit_of(self, found: Plan) -> tuple[Limit, Question | None]:
        """The rule that counts, and the decision for it when a law wants the data gone earlier."""
        by_law = self.questions.ask_about_law(found) if found.law else None
        if found.law and by_law and by_law.choice is Choice.DELETE:
            return found.law, by_law
        return found.limit, None

    def _note_removed_numbers(self, round_id: str, plans: Sequence[Plan]) -> None:
        """A chart begins later when a rule has removed its first days. It finds here since when, and why."""
        for (module, kind), chart in _NUMBERS.items():
            for found in (it for it in plans if it.kind is kind):
                newest = sa.select(sa.func.max(DeletedItemRow.since)).where(
                    DeletedItemRow.deletion_id == round_id,
                    DeletedItemRow.module == module,
                    DeletedItemRow.kind == kind.value,
                    DeletedItemRow.project_id == found.project_id,
                    DeletedItemRow.state == _DELETED,
                )
                with self._sessions.read_session() as session:
                    before = session.scalar(newest)
                if before is None:
                    continue
                limit, _ = self._limit_of(found)
                self._audit.record(
                    "security.data_removed_by_rule", "time_limit", limit.id,
                    {"what": chart, "before": before.isoformat(), "rule_days": limit.days},
                    category=AuditCategory.SECURITY, actor=THE_APP, project_id=found.project_id,
                )  # fmt: skip

    def _note(
        self,
        round_id: str | None,
        keeper: Keeper,
        item: StoredItem,
        rule: str,
        decided: str | None,
        *,
        asked: bool = False,
    ) -> tuple[str, int]:
        """Before the deletion. The first item begins the round."""
        with self._sessions.session() as session:
            if round_id is None:
                round_id = new_id()
                session.add(
                    DeletionRow(
                        id=round_id, started_at=self.now(), finished_at=None, items=0, failed=0,
                        with_rest=0, backups="null", digest=None, is_asked=asked,
                    )
                )  # fmt: skip
                session.flush()
            position = _count(session, round_id) + 1
            session.add(
                DeletedItemRow(
                    deletion_id=round_id, position=position, module=keeper.module,
                    kind=item.kind.value, object_id=item.id, name=item.name,
                    project_id=item.project_id, since=item.since, content_digest=item.digest,
                    rule=rule, decided=decided, state=_DELETING, at=self.now(), left="[]", problem=None,
                )
            )  # fmt: skip
        return round_id, position

    def _delete(
        self,
        round_id: str,
        position: int,
        keeper: Keeper,
        item: StoredItem,
        *,
        although_in_use: bool,
    ) -> None:
        """By a rule. Somebody is asked about what something still needs."""
        try:
            problem, left = self._carry_out(keeper, item, although_in_use)
        except StillInUseError as error:
            if not although_in_use:
                self.questions.ask_about_use(item, error.detail)
                self._take_back(round_id, position)
                return
            problem, left = error.detail, ()
        except UnderHoldError:  # somebody began a hold in this moment
            self._take_back(round_id, position)
            return
        self._write(round_id, position, item, problem, left)

    def _delete_asked(
        self, round_id: str, position: int, keeper: Keeper, item: StoredItem, although_in_use: bool
    ) -> DeletedNow:
        """Because somebody wants it now. They get to know what stands against it, and nobody else is asked."""
        try:
            problem, left = self._carry_out(keeper, item, although_in_use)
        except (StillInUseError, UnderHoldError) as error:
            problem, left = error.detail, ()
        self._write(round_id, position, item, problem, left)
        return DeletedNow(
            item=item, module=keeper.module, deleted=problem is None, left=left, problem=problem
        )

    @staticmethod
    def _carry_out(
        keeper: Keeper, item: StoredItem, although_in_use: bool
    ) -> tuple[str | None, tuple[str, ...]]:
        """What went wrong, and what is left."""
        try:
            keeper.delete(item, although_in_use=although_in_use)
            return None, tuple(keeper.left_of(item))
        except (StillInUseError, UnderHoldError):
            raise
        except Exception as error:
            _log.exception("%s could not delete %s.", keeper.module, item.id)
            return getattr(error, "detail", None) or "An unexpected error.", ()

    def _write(
        self,
        round_id: str,
        position: int,
        item: StoredItem,
        problem: str | None,
        left: Sequence[str],
    ) -> None:
        with self._sessions.session() as session:
            row = session.get_one(DeletedItemRow, (round_id, position))
            row.state, row.problem = _FAILED if problem else _DELETED, problem
            row.left, row.at = json.dumps(left, ensure_ascii=False), self.now()
        if problem is None:
            self.questions.forget(item)

    def _take_back(self, round_id: str, position: int) -> None:
        """Nothing was deleted, so the certificate does not name it."""
        with self._sessions.session() as session:
            session.delete(session.get_one(DeletedItemRow, (round_id, position)))

    def _go_on(self, round_id: str) -> None:
        """Ends the items during which the engine stopped. A keeper can delete the same item twice."""
        query = sa.select(DeletedItemRow).where(
            DeletedItemRow.deletion_id == round_id, DeletedItemRow.state == _DELETING
        )
        with self._sessions.read_session() as session:
            rows = list(session.scalars(query))
            asked = session.get_one(DeletionRow, round_id).is_asked
        for row in rows:
            with self._lock:
                keeper = self._keepers.get(row.module)
            item = StoredItem(
                kind=DataKind(row.kind), id=row.object_id, name=row.name, project_id=row.project_id,
                since=row.since, digest=row.content_digest,
            )  # fmt: skip
            if keeper is None:
                _log.error("Nobody can delete the rest of %s, a part of `%s`.", item.id, row.module)
                continue
            if asked:
                self._delete_asked(round_id, row.position, keeper, item, row.decided == _IN_USE)
                continue
            question = self.questions.about_item(item)
            in_use = question is not None and question.choice is Choice.DELETE
            self._delete(round_id, row.position, keeper, item, although_in_use=in_use)

    def _finish(self, round_id: str) -> bool:
        """Writes the certificate. False: nothing was deleted after all, so there is none."""
        with self._sessions.session() as session:
            row = session.get_one(DeletionRow, round_id)
            actor = None if row.is_asked else THE_APP
            counts = {
                state: count
                for state, count in session.execute(
                    sa.select(DeletedItemRow.state, sa.func.count())
                    .where(DeletedItemRow.deletion_id == round_id)
                    .group_by(DeletedItemRow.state)
                )
            }
            if not counts:
                session.delete(row)
                return False
            row.items = counts.get(_DELETED, 0)
            row.failed = sum(counts.values()) - row.items
            row.with_rest = session.scalar(
                sa.select(sa.func.count()).where(
                    DeletedItemRow.deletion_id == round_id, DeletedItemRow.left != "[]"
                )
            ) or 0  # fmt: skip
        ended = self.now()
        backups = in_backups(ended)
        with self._sessions.session() as session:
            row = session.get_one(DeletionRow, round_id)
            row.finished_at = ended
            row.backups = json.dumps(
                asdict(backups), default=datetime.isoformat, ensure_ascii=False
            )
            session.flush()
            digest = hashlib.sha256()
            for line in self._lines(_deletion(row)):
                digest.update(line)
            row.digest = digest.hexdigest()
            self._audit.record(
                "security.data_deleted", "deletion", round_id,
                {"count": row.items, "failed": row.failed, "with_rest": row.with_rest,
                 "certificate_sha256": row.digest},
                category=AuditCategory.SECURITY, actor=actor, session=session,
                result=AuditResult.FAILED if row.failed and not row.items else AuditResult.SUCCEEDED,
            )  # fmt: skip
        return True

    def _unfinished(self) -> str | None:
        ended = sa.or_(~DeletionRow.is_asked, ~_noted_since(self.now() - _NOBODY_GOES_ON))
        query = sa.select(DeletionRow.id).where(DeletionRow.finished_at.is_(None), ended)
        with self._sessions.read_session() as session:
            return session.scalars(query).first()

    def _is_deleted(self, item: StoredItem) -> bool:
        """Whether a certificate says that this original is gone, with this content."""
        query = sa.select(DeletedItemRow.position).where(
            DeletedItemRow.object_id == item.id,
            DeletedItemRow.module == DocumentKeeper.module,
            DeletedItemRow.state == _DELETED,
            DeletedItemRow.content_digest == item.digest,
        )
        with self._sessions.read_session() as session:
            return session.scalars(query).first() is not None

    # -- certificates --------------------------------------------------------------------------- #

    def deletions(self, *, before: str | None = None, limit: int = 50) -> list[Deletion]:
        query = sa.select(DeletionRow).order_by(DeletionRow.id.desc()).limit(limit)
        if before is not None:
            query = query.where(DeletionRow.id < before)
        with self._sessions.read_session() as session:
            return [_deletion(row) for row in session.scalars(query)]

    def deletion(self, deletion_id: str) -> Deletion:
        with self._sessions.read_session() as session:
            row = session.get(DeletionRow, deletion_id)
            if row is None:
                raise DeletionNotFoundError
            return _deletion(row)

    def items(self, deletion_id: str, *, after: int = 0, limit: int = 200) -> list[DeletedItem]:
        query = (
            sa.select(DeletedItemRow)
            .where(DeletedItemRow.deletion_id == deletion_id, DeletedItemRow.position > after)
            .order_by(DeletedItemRow.position)
            .limit(limit)
        )
        with self._sessions.read_session() as session:
            return [_item(row) for row in session.scalars(query)]

    def certificate(self, deletion_id: str) -> Iterator[bytes]:
        """The file: first a line about the round, then a line for each item. Its SHA-256 is in the activity
        log, so whoever has the file can prove that nobody changed it."""
        found = self.deletion(deletion_id)
        if found.finished_at is None:
            raise DeletionNotFoundError
        return self._lines(found)

    def _lines(self, found: Deletion) -> Iterator[bytes]:
        head = {
            "certificate": found.id, "started_at": found.started_at,
            "finished_at": found.finished_at, "deleted": found.items, "not_deleted": found.failed,
            "with_rest": found.with_rest, "backups": asdict(found.backups) if found.backups else None,
        }  # fmt: skip
        yield _line(head)
        after = 0
        while some := self.items(found.id, after=after):
            for item in some:
                yield _line(asdict(item))
            after = some[-1].position


def _noted_since(moment: datetime) -> sa.ColumnElement[bool]:
    return sa.exists().where(
        DeletedItemRow.deletion_id == DeletionRow.id, DeletedItemRow.at >= moment
    )


def _count(session: Any, round_id: str) -> int:
    query = sa.select(sa.func.max(DeletedItemRow.position))
    return session.scalar(query.where(DeletedItemRow.deletion_id == round_id)) or 0


def _line(values: dict[str, Any]) -> bytes:
    text = json.dumps(values, ensure_ascii=False, default=datetime.isoformat)
    return f"{text}\n".encode()


def _deletion(row: DeletionRow) -> Deletion:
    said = json.loads(row.backups)
    if said and said["until"]:
        said["until"] = datetime.fromisoformat(said["until"])
    return Deletion(
        id=row.id, started_at=row.started_at, finished_at=row.finished_at, items=row.items,
        failed=row.failed, with_rest=row.with_rest, backups=BackupsHold(**said) if said else None,
        digest=row.digest,
    )  # fmt: skip


def _item(row: DeletedItemRow) -> DeletedItem:
    return DeletedItem(
        position=row.position, module=row.module, kind=row.kind, id=row.object_id, name=row.name,
        project_id=row.project_id, since=row.since, content_digest=row.content_digest, rule=row.rule,
        decided=row.decided, state=row.state, at=row.at, left=json.loads(row.left),
        problem=row.problem,
    )  # fmt: skip


__all__: Sequence[str] = ["TITLES", "RetentionService"]
