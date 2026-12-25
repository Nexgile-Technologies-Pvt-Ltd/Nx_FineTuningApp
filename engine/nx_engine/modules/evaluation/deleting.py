"""Deletes the texts of test cases for good (MON-9), when a document or a person is withdrawn.

The row of a case stays, without anything that somebody wrote. So a finished run still has all
its cases, and its numbers can be counted again. A case without `text` and without `sealed` is a
deleted one.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import ColumnElement, delete, func, or_, select, text, update
from sqlalchemy.orm import Session

from nx_engine.contracts.evaluation import EvaluationError, RunState
from nx_engine.core.ids import new_id
from nx_engine.modules.evaluation.models import (
    AnswerRow,
    CaseNoteRow,
    CaseRow,
    GradeRow,
    JudgeCheckRow,
    LabelRow,
    RunCaseRow,
    RunRow,
    VerdictRow,
)

BATCH = 500
_AT_WORK = (RunState.QUEUED.value, RunState.RUNNING.value, RunState.PAUSED.value)
"""A check of a judge has the first two of these states as well."""


class CaseDeletedError(EvaluationError):
    code = "evaluation.case_deleted"
    status = 410
    next_step = "Go back to the list. The results of this case are still part of the totals."

    def __init__(self) -> None:
        super().__init__("The text of this case was deleted for good.")


class TestSetBusyError(EvaluationError):
    __test__ = False

    code = "evaluation.test_set_busy"
    status = 409
    next_step = "Wait until it has finished, or cancel it. Then try again."


def kept() -> ColumnElement[bool]:
    """Not a deleted case."""
    return or_(CaseRow.text.is_not(None), CaseRow.sealed.is_not(None))


def refuse_while_at_work(db: Session, test_set_id: str) -> None:
    """What works with the cases holds their texts, and would store new answers to them."""
    for row, what in ((RunRow, "test run"), (JudgeCheckRow, "check of an AI judge")):
        found = db.scalar(
            select(func.count())
            .select_from(row)
            .where(row.test_set_id == test_set_id, row.state.in_(_AT_WORK))
        )
        if found:
            raise TestSetBusyError(f"A {what} with this test set has not finished yet.")


def erase(db: Session, test_set_id: str, case_ids: Sequence[str]) -> int:
    """Take every text of these cases away, and return how many answers they had."""
    if db.get_bind().dialect.name == "sqlite":
        # The database then writes zeros over what it deletes. The default depends on the system.
        db.execute(text("PRAGMA secure_delete = ON"))
    answers = 0
    for start in range(0, len(case_ids), BATCH):
        answers += _erase_some(db, case_ids[start : start + BATCH])
    _erase_groups(db, test_set_id)
    return answers


def _erase_some(db: Session, ids: Sequence[str]) -> int:
    given = select(AnswerRow.id).where(AnswerRow.case_id.in_(ids))
    labels = select(LabelRow.id).where(LabelRow.case_id.in_(ids))
    keys = select(CaseRow.key).where(CaseRow.id.in_(ids))
    # What a person or a judge wrote about an answer often repeats it.
    db.execute(update(GradeRow).where(GradeRow.answer_id.in_(given)).values(body=None, sealed=None))
    db.execute(update(VerdictRow).where(VerdictRow.label_id.in_(labels)).values(reason=""))
    db.execute(delete(LabelRow).where(LabelRow.case_id.in_(ids), LabelRow.passed.is_(None)))
    db.execute(update(LabelRow).where(LabelRow.case_id.in_(ids)).values(reason=None))
    db.execute(delete(CaseNoteRow).where(CaseNoteRow.case_key.in_(keys)))
    db.execute(
        update(CaseRow)
        .where(CaseRow.id.in_(ids))
        .values(
            text=None,
            sealed=None,
            search_text=None,
            fingerprint="",
            source_name=None,
            ended_reason=None,
        )
    )
    mine = AnswerRow.case_id.in_(ids)
    count = db.scalar(select(func.count()).select_from(AnswerRow).where(mine)) or 0
    db.execute(update(AnswerRow).where(mine).values(body=None, sealed=None, problem=None))
    return count


def _erase_groups(db: Session, test_set_id: str) -> None:
    """The name of a group can be the name of a person. It gets another one when no other case
    needs it. The cases stay together, because the intervals depend on that."""
    mine = CaseRow.test_set_id == test_set_id
    needed = select(CaseRow.group).where(mine, kept(), CaseRow.group.is_not(None))
    names = db.scalars(
        select(CaseRow.group)
        .where(mine, ~kept(), CaseRow.group.is_not(None), CaseRow.group.not_in(needed))
        .distinct()
    ).all()
    for name in names:
        if name is None or name.startswith(_NAMELESS):
            continue
        ids = select(CaseRow.id).where(mine, CaseRow.group == name)
        nameless = _NAMELESS + new_id()
        db.execute(
            update(RunCaseRow)
            .where(RunCaseRow.case_id.in_(ids), RunCaseRow.group == name)
            .values(group=nameless)
        )
        db.execute(update(CaseRow).where(mine, CaseRow.group == name).values(group=nameless))


_NAMELESS = "deleted/"
