"""What a person decides before something is deleted (ADM-10)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

import sqlalchemy as sa

from nx_engine.contracts.security import AuditCategory, DataKind, StoredItem
from nx_engine.core.errors import NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.models import DeletionQuestionRow, Sessions
from nx_engine.modules.security.retention.limits import TITLES, Plan

ASK_AGAIN: Final = timedelta(days=90)
"""(proposed) After "keep it", the app asks again when so much time has passed."""


class About(StrEnum):
    LAW = "law"
    IN_USE = "in_use"


class Choice(StrEnum):
    DELETE = "delete"
    KEEP = "keep"


class QuestionNotFoundError(NotFoundError):
    code = "security.deletion_question_not_found"

    def __init__(self) -> None:
        super().__init__("This question does not exist any more.", next_step="Load the page again.")


@dataclass(frozen=True, slots=True, kw_only=True)
class Question:
    id: str
    about: About
    kind: DataKind
    project_id: str | None
    object_id: str | None
    object_name: str
    reason: str
    rules: str
    asked_at: datetime
    choice: Choice | None
    why: str | None
    decided_by: str | None
    decided_at: datetime | None

    def is_open(self, now: datetime) -> bool:
        """Whether somebody has to decide, for the first time or again."""
        if self.about is About.IN_USE and self.choice is Choice.KEEP and self.decided_at:
            return now >= self.decided_at + ASK_AGAIN
        return self.choice is None

    def in_words(self) -> str:
        return f"{self.decided_by} decided to delete it. {self.why}"


class Questions:
    def __init__(
        self, sessions: Sessions, audit: AuditService, now: Callable[[], datetime] = utc_now
    ) -> None:
        self._sessions = sessions
        self._audit = audit
        self._now = now

    def all(self) -> list[Question]:
        """The open ones first, then the newest."""
        query = sa.select(DeletionQuestionRow).order_by(DeletionQuestionRow.asked_at.desc())
        with self._sessions.read_session() as session:
            found = [_question(row) for row in session.scalars(query)]
        return sorted(found, key=lambda it: not it.is_open(self._now()))

    def ask_about_law(self, plan: Plan) -> Question:
        """One question for all data of this kind in this project, as long as the two rules stay."""
        assert plan.law is not None
        title = TITLES[plan.kind]
        return self._ask(
            About.LAW, plan.kind, plan.project_id, None, title,
            f"One rule keeps {title} for {plan.limit.days:,} days ({plan.limit.why}). A law demands that "
            f"they are gone after {plan.law.days:,} days ({plan.law.why}).",
            f"{plan.limit.id} {plan.law.id}",
        )  # fmt: skip

    def ask_about_use(self, item: StoredItem, reason: str) -> Question:
        return self._ask(
            About.IN_USE, item.kind, item.project_id, item.id, item.name, reason, item.id
        )

    def about_item(self, item: StoredItem) -> Question | None:
        with self._sessions.read_session() as session:
            row = session.scalars(
                sa.select(DeletionQuestionRow).where(DeletionQuestionRow.object_id == item.id)
            ).first()
            return _question(row) if row else None

    def _ask(
        self, about: About, kind: DataKind, project_id: str | None, object_id: str | None,
        name: str, reason: str, rules: str,
    ) -> Question:  # fmt: skip
        with self._sessions.session() as session:
            row = session.scalars(
                sa.select(DeletionQuestionRow).where(
                    DeletionQuestionRow.about == about.value,
                    DeletionQuestionRow.kind == kind.value,
                    DeletionQuestionRow.project_id.is_not_distinct_from(project_id),
                    DeletionQuestionRow.rules == rules,
                )
            ).first()
            if row is None:
                row = DeletionQuestionRow(
                    id=new_id(), about=about.value, kind=kind.value, project_id=project_id,
                    object_id=object_id, object_name=name, reason=reason, rules=rules,
                    asked_at=self._now(), choice=None, why=None, decided_by=None, decided_at=None,
                )  # fmt: skip
                session.add(row)
            row.reason = reason
            session.flush()
            return _question(row)

    def decide(self, question_id: str, choice: Choice, why: str) -> Question:
        who.not_in_an_emergency()
        with self._sessions.session() as session:
            row = session.get(DeletionQuestionRow, question_id)
            if row is None:
                raise QuestionNotFoundError
            row.choice, row.why = choice.value, why
            row.decided_by, row.decided_at = who.current().name, self._now()
            self._audit.record(
                "security.deletion_decided", "deletion_question", row.id,
                {"kind": row.kind, "about": row.about, "of_id": row.object_id,
                 "name": row.object_name[:200], "choice": choice.value, "why": why[:200]},
                category=AuditCategory.SECURITY, project_id=row.project_id, session=session,
            )  # fmt: skip
            return _question(row)

    def forget(self, item: StoredItem) -> None:
        """The item is gone, or nothing needs it any more."""
        with self._sessions.session() as session:
            session.execute(
                sa.delete(DeletionQuestionRow).where(DeletionQuestionRow.object_id == item.id)
            )

    def forget_old_laws(self, plans: list[Plan]) -> None:
        """A question about rules that do not count any more asks nothing."""
        now = {f"{it.limit.id} {it.law.id}" for it in plans if it.law}
        with self._sessions.session() as session:
            session.execute(
                sa.delete(DeletionQuestionRow).where(
                    DeletionQuestionRow.about == About.LAW.value,
                    DeletionQuestionRow.rules.not_in(now),
                )
            )

    def forget_project(self, project_id: str) -> None:
        with self._sessions.session() as session:
            session.execute(
                sa.delete(DeletionQuestionRow).where(DeletionQuestionRow.project_id == project_id)
            )


def _question(row: DeletionQuestionRow) -> Question:
    fields = {name: getattr(row, name) for name in Question.__dataclass_fields__}
    fields["about"], fields["kind"] = About(row.about), DataKind(row.kind)
    fields["choice"] = Choice(row.choice) if row.choice else None
    return Question(**fields)
