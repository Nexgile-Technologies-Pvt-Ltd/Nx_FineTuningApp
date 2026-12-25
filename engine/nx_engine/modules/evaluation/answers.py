"""Keeps answers and grades, so that nothing is asked or graded twice.

An answer belongs to a key: a digest of the model, the prompt and the settings. While
these stay the same, a later run takes the stored answer. A technical error counts only in
the run that met it, and the next run asks again.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import ColumnElement, and_, func, or_, select

from nx_engine.core.ids import new_id
from nx_engine.modules.evaluation.cases import Case, Passage
from nx_engine.modules.evaluation.graders.base import Grade, GradeStatus
from nx_engine.modules.evaluation.models import AnswerRow, GradeRow
from nx_engine.modules.evaluation.sealing import Sealer
from nx_engine.modules.evaluation.testsets import SessionFactory, batches


class AnswerStatus(StrEnum):
    COMPLETE = "complete"
    CUT = "cut"
    """It reached the length limit. The part that arrived is graded."""
    EMPTY = "empty"
    ERROR = "error"
    """No answer, for a technical reason, after all tries."""


@dataclass(frozen=True, slots=True, kw_only=True)
class NewAnswer:
    status: AnswerStatus
    text: str = ""
    passages: Sequence[Passage] = ()
    """What a retrieval subject got to read."""
    problem: str | None = None
    model_version: str | None = None
    asked_at: datetime
    duration_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_micros: int | None = None
    currency: str | None = None
    sample_data: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredAnswer:
    id: str
    case_id: str
    sample: int
    run_id: str
    status: AnswerStatus
    text: str
    passages: Sequence[Passage]
    problem: str | None
    model_version: str | None
    asked_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerFacts:
    """An answer without its text."""

    id: str
    run_id: str
    status: AnswerStatus
    model_version: str | None
    asked_at: datetime
    duration_ms: int | None
    cost_micros: int | None
    currency: str | None
    sample_data: bool


class Answers:
    def __init__(self, session: SessionFactory, read: SessionFactory, sealer: Sealer) -> None:
        self._session = session
        self._read = read
        self._sealer = sealer

    # --- Answers ---

    def find(
        self,
        asked_key: str,
        case_ids: Sequence[str],
        *,
        run_id: str,
        version: str | None = None,
        not_before: datetime | None = None,
    ) -> dict[tuple[str, int], StoredAnswer]:
        """The newest usable answer for each case and repeat.

        With `version`, answers of other runs count only when this version gave them. With
        `not_before`, they must not be older than that.
        """
        found: dict[tuple[str, int], StoredAnswer] = {}
        with self._read() as db:
            for ids in batches(case_ids):
                usable = _usable(asked_key, ids, run_id, version, not_before)
                for row in db.scalars(select(AnswerRow).where(usable).order_by(AnswerRow.id)):
                    key = (row.case_id, row.sample)
                    # What this run asked itself always wins, so that it never asks twice.
                    if key in found and found[key].run_id == run_id != row.run_id:
                        continue
                    found[key] = self._answer(row)
        return found

    def present(
        self,
        asked_key: str,
        case_ids: Sequence[str],
        *,
        run_id: str,
        version: str | None = None,
        not_before: datetime | None = None,
    ) -> set[tuple[str, int]]:
        """The keys that `find` would return, without reading a text."""
        found: set[tuple[str, int]] = set()
        with self._read() as db:
            for ids in batches(case_ids):
                usable = _usable(asked_key, ids, run_id, version, not_before)
                rows = db.execute(select(AnswerRow.case_id, AnswerRow.sample).where(usable))
                found.update((row.case_id, row.sample) for row in rows)
        return found

    def newest_version(self, asked_key: str, not_before: datetime | None) -> str | None:
        """The model version behind the newest stored answers of any run."""
        query = select(AnswerRow.model_version).where(
            AnswerRow.asked_key == asked_key, AnswerRow.model_version.is_not(None)
        )
        if not_before is not None:
            query = query.where(AnswerRow.asked_at >= not_before)
        with self._read() as db:
            return db.scalar(query.order_by(AnswerRow.id.desc()).limit(1))

    def version_seen(self, asked_key: str, run_id: str) -> str | None:
        """The model version that answered last in this run."""
        with self._read() as db:
            return db.scalar(
                select(AnswerRow.model_version)
                .where(
                    AnswerRow.asked_key == asked_key,
                    AnswerRow.run_id == run_id,
                    AnswerRow.model_version.is_not(None),
                )
                .order_by(AnswerRow.id.desc())
                .limit(1)
            )

    def save(
        self, asked_key: str, case: Case, sample: int, run_id: str, new: NewAnswer
    ) -> StoredAnswer:
        answer_id = new_id()
        body = json.dumps(
            {"text": new.text, "passages": [asdict(p) for p in new.passages]}, ensure_ascii=False
        )
        row = AnswerRow(
            id=answer_id,
            asked_key=asked_key,
            case_id=case.id,
            sample=sample,
            run_id=run_id,
            status=new.status.value,
            body=None if case.blind else body,
            sealed=self._sealer.seal(body, about=answer_id) if case.blind else None,
            problem=new.problem,
            model_version=new.model_version,
            asked_at=new.asked_at,
            duration_ms=new.duration_ms,
            input_tokens=new.input_tokens,
            output_tokens=new.output_tokens,
            cost_micros=new.cost_micros,
            currency=new.currency,
            sample_data=new.sample_data,
        )
        with self._session() as db:
            db.add(row)
        return self._answer(row)

    def by_id(self, answer_ids: Sequence[str]) -> dict[str, StoredAnswer]:
        """With their text. Callers must not ask for answers to blind cases for a screen."""
        found: dict[str, StoredAnswer] = {}
        with self._read() as db:
            for ids in batches(answer_ids):
                for row in db.scalars(select(AnswerRow).where(AnswerRow.id.in_(ids))):
                    found[row.id] = self._answer(row)
        return found

    def facts(self, answer_ids: Iterable[str]) -> Iterator[AnswerFacts]:
        with self._read() as db:
            for ids in batches(list(answer_ids)):
                rows = db.execute(
                    select(
                        AnswerRow.id,
                        AnswerRow.run_id,
                        AnswerRow.status,
                        AnswerRow.model_version,
                        AnswerRow.asked_at,
                        AnswerRow.duration_ms,
                        AnswerRow.cost_micros,
                        AnswerRow.currency,
                        AnswerRow.sample_data,
                    ).where(AnswerRow.id.in_(ids))
                ).all()
                for row in rows:
                    yield AnswerFacts(
                        id=row.id,
                        run_id=row.run_id,
                        status=AnswerStatus(row.status),
                        model_version=row.model_version,
                        asked_at=row.asked_at,
                        duration_ms=row.duration_ms,
                        cost_micros=row.cost_micros,
                        currency=row.currency,
                        sample_data=row.sample_data,
                    )

    def _answer(self, row: AnswerRow) -> StoredAnswer:
        text = row.body if row.sealed is None else self._sealer.open(row.sealed, about=row.id)
        body = json.loads(text or "{}")
        return StoredAnswer(
            id=row.id,
            case_id=row.case_id,
            sample=row.sample,
            run_id=row.run_id,
            status=AnswerStatus(row.status),
            text=body.get("text", ""),
            passages=tuple(Passage(**p) for p in body.get("passages", ())),
            problem=row.problem,
            model_version=row.model_version,
            asked_at=row.asked_at,
        )

    # --- Grades ---

    def grades(
        self,
        answer_ids: Sequence[str],
        *,
        run_id: str | None = None,
        until: datetime | None = None,
    ) -> dict[tuple[str, str], Grade]:
        """The newest grade by answer and grader. An error, or the wait for a person, counts
        only in its own run. `until` leaves out what other runs said about it later."""
        found: dict[tuple[str, str], Grade] = {}
        with self._read() as db:
            for ids in batches(answer_ids):
                query = select(GradeRow).where(GradeRow.answer_id.in_(ids)).order_by(GradeRow.id)
                if run_id is not None:
                    query = query.where(
                        or_(GradeRow.status.not_in(_NOT_FINAL), GradeRow.run_id == run_id)
                    )
                if until is not None:
                    query = query.where(or_(GradeRow.graded_at <= until, GradeRow.run_id == run_id))
                for row in db.scalars(query):
                    found[row.answer_id, row.grader_key] = self._grade(row)
        return found

    def judge_versions(self, run_id: str) -> dict[str, str]:
        """By grader: the version of the judge that graded last in this run."""
        query = (
            select(GradeRow.grader_key, GradeRow.judge_version)
            .where(GradeRow.run_id == run_id, GradeRow.judge_version.is_not(None))
            .order_by(GradeRow.id)
        )
        with self._read() as db:
            return {row.grader_key: str(row.judge_version) for row in db.execute(query)}

    def judges_used(
        self, answer_ids: Sequence[str], *, run_id: str, until: datetime
    ) -> dict[str, set[str]]:
        """By judge: the versions whose grades count in a run. Many of those can be from an
        earlier run."""
        newest: dict[tuple[str, str], tuple[str, str]] = {}
        with self._read() as db:
            for ids in batches(answer_ids):
                query = (
                    select(
                        GradeRow.answer_id,
                        GradeRow.grader_key,
                        GradeRow.judge_key,
                        GradeRow.judge_version,
                    )
                    .where(
                        GradeRow.answer_id.in_(ids),
                        GradeRow.judge_key.is_not(None),
                        or_(GradeRow.status.not_in(_NOT_FINAL), GradeRow.run_id == run_id),
                        or_(GradeRow.graded_at <= until, GradeRow.run_id == run_id),
                    )
                    .order_by(GradeRow.id)
                )
                for row in db.execute(query):
                    newest[row.answer_id, row.grader_key] = (
                        str(row.judge_key),
                        row.judge_version or "",
                    )
        found: dict[str, set[str]] = {}
        for judge, version in newest.values():
            found.setdefault(judge, set()).add(version)
        return found

    def judge_changed(self, run_id: str) -> bool:
        """True when one judge of this run answered with more than one version."""
        versions = func.count(GradeRow.judge_version.distinct())
        query = (
            select(GradeRow.grader_key)
            .where(GradeRow.run_id == run_id)
            .group_by(GradeRow.grader_key)
            .having(versions > 1)
        )
        with self._read() as db:
            return db.scalar(query.limit(1)) is not None

    def save_grade(
        self,
        answer_id: str,
        grader_key: str,
        run_id: str,
        grade: Grade,
        *,
        blind: bool,
        at: datetime,
    ) -> None:
        grade_id = new_id()
        body = json.dumps(
            {
                "reason": grade.reason,
                "suggestion": grade.suggestion,
                "details": dict(grade.details),
            },
            ensure_ascii=False,
        )
        with self._session() as db:
            db.add(
                GradeRow(
                    id=grade_id,
                    answer_id=answer_id,
                    grader_key=grader_key,
                    run_id=run_id,
                    status=grade.status.value,
                    score=grade.score,
                    body=None if blind else body,
                    sealed=self._sealer.seal(body, about=grade_id) if blind else None,
                    judge_key=_text(grade.details, "judge_key"),
                    judge_version=_text(grade.details, "judge_model_version"),
                    graded_at=at,
                )
            )

    def _grade(self, row: GradeRow) -> Grade:
        text = row.body if row.sealed is None else self._sealer.open(row.sealed, about=row.id)
        body = json.loads(text or "{}")
        return Grade(
            status=GradeStatus(row.status),
            score=row.score,
            reason=body.get("reason", ""),
            suggestion=body.get("suggestion"),
            details=body.get("details", {}),
        )


def _usable(
    asked_key: str,
    case_ids: Sequence[str],
    run_id: str,
    version: str | None,
    not_before: datetime | None,
) -> ColumnElement[bool]:
    others = [AnswerRow.status != AnswerStatus.ERROR.value]
    if version is not None:
        others.append(AnswerRow.model_version == version)
    if not_before is not None:
        others.append(AnswerRow.asked_at >= not_before)
    return and_(
        AnswerRow.asked_key == asked_key,
        AnswerRow.case_id.in_(case_ids),
        or_(AnswerRow.run_id == run_id, and_(*others)),
    )


_NOT_FINAL = (GradeStatus.ERROR.value, GradeStatus.WAITING.value)


def _text(details: Mapping[str, object], name: str) -> str | None:
    value = details.get(name)
    return None if value is None else str(value)
