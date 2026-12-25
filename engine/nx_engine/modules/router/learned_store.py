"""Where the router models are kept, and which of them the gateway gets (RTR-15)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any, Literal, cast

from nx_gateway.decide import Book
from nx_gateway.settings import Budgets, Familiar, Learned, LearnedModel
from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import RouterNotFoundError
from nx_engine.modules.router.learned_cases import TestedModel
from nx_engine.modules.router.learned_exam import Compared, ExamCase, ExamResult, compare
from nx_engine.modules.router.learned_math import VOTES, Weights
from nx_engine.modules.router.models import LearnedRow
from nx_engine.modules.router.parts import Parts

type State = Literal["running", "done", "failed"]
RUNNING: State = "running"
DONE: State = "done"
FAILED: State = "failed"

#: When fewer of the votes agree, the rule decides (proposed).
LEAST_CONFIDENCE = 0.8

PICOS = 1_000_000
IS_ON = LearnedRow.turned_on_at.is_not(None) & LearnedRow.turned_off_at.is_(None)


@dataclass(frozen=True, slots=True, kw_only=True)
class LearnedTarget:
    """A model that the router model knows."""

    target_id: str
    name: str
    version_id: str | None
    run_id: str
    cost_factor: float
    passed_in_training: float = 0
    """The share of good answers in the cases of the training."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RouterModel:
    id: str
    task: str
    line_id: str
    test_set_id: str
    test_set_version: int
    wrong: Money
    job_id: str | None
    state: State
    started_at: datetime
    started_by: str
    finished_at: datetime | None
    models: tuple[LearnedTarget, ...]
    cases: int
    exam_cases: int
    turned_on_at: datetime | None
    turned_on_by: str | None
    turned_off_at: datetime | None
    problem: str | None
    next_step: str | None

    @property
    def is_on(self) -> bool:
        return self.turned_on_at is not None and self.turned_off_at is None


@dataclass(frozen=True, slots=True, kw_only=True)
class Trained:
    """What the training job gives back. It holds no text."""

    weights: Weights
    familiar: Mapping[str, Any]
    passed_in_training: tuple[float, ...]
    exam: tuple[ExamCase, ...]


class LearnedStore:
    def __init__(self, parts: Parts) -> None:
        self._parts = parts
        self._compared: dict[str, tuple[str, list[Compared]]] = {}

    # Reading

    def every(self) -> list[RouterModel]:
        """The newest first."""
        query = select(LearnedRow).order_by(LearnedRow.started_at.desc(), LearnedRow.id.desc())
        with self._parts.read_session() as session:
            return [as_router_model(row) for row in session.scalars(query)]

    def get(self, learned_id: str) -> RouterModel:
        with self._parts.read_session() as session:
            return as_router_model(row_of(session, learned_id))

    def for_gateway(self, book: Book) -> tuple[Learned, ...]:
        """The router models that are on, and only where they beat the rules of today with the
        prices of today."""
        found = []
        for row in self._rows(IS_ON):
            better = [c for c in self._compare(row, book) if c.result is ExamResult.BETTER]
            if better:
                learned = settings_of(row)
                found.append(
                    learned.model_copy(update={"better": tuple(c.as_better for c in better)})
                )
        return tuple(found)

    def compared(self, learned_id: str, book: Book) -> list[Compared]:
        """The exam against the policy in ``book``. Empty as long as nothing was trained."""
        rows = self._rows(LearnedRow.id == learned_id)
        if not rows:
            raise not_found()
        return self._compare(rows[0], book) if rows[0].weights is not None else []

    def _rows(self, where: ColumnElement[bool]) -> Sequence[LearnedRow]:
        with self._parts.read_session() as session:
            rows = session.scalars(select(LearnedRow).where(where)).all()
            session.expunge_all()
            return rows

    def _compare(self, row: LearnedRow, book: Book) -> list[Compared]:
        """Asked with each change of the settings, so the answer is kept until something
        changes that the exam depends on."""
        book = _only_rules(book)
        now = self._parts.clock()
        key = hashlib.sha256(
            f"{now:%Y-%m-%d}\n{book.settings.model_dump_json()}".encode()
        ).hexdigest()
        known = self._compared.get(row.id)
        if known is None or known[0] != key:
            learned = settings_of(row)
            passed = {one.target_id: one.passed_in_training for one in models_of(row)}
            exam = [
                ExamCase(
                    tokens=tokens,
                    is_familiar=is_familiar,
                    passed=tuple(good),
                    chances=tuple(tuple(vote / 1_000 for vote in votes) for votes in chances),
                )
                for tokens, is_familiar, good, chances in json.loads(row.exam or "[]")
            ]
            known = key, compare(book, learned, exam, passed, now)
            self._compared[row.id] = known
        return known[1]


def _only_rules(book: Book) -> Book:
    """Budgets, moves and shadows change all the time, and say nothing about the rules."""
    targets = [t.model_copy(update={"familiar": None}) for t in book.settings.targets]
    return Book(
        book.settings.model_copy(
            update={
                "targets": tuple(targets),
                "keys": (),
                "moves": (),
                "shadows": (),
                "learned": (),
                "budgets": Budgets(),
                "expected_passages": frozenset(),
            }
        )
    )


# The rows


def not_found() -> RouterNotFoundError:
    return RouterNotFoundError("This router model is not there any more.")


def row_of(session: Session, learned_id: str) -> LearnedRow:
    row = session.get(LearnedRow, learned_id)
    if row is None:
        raise not_found()
    return row


def models_of(row: LearnedRow) -> tuple[LearnedTarget, ...]:
    return tuple(LearnedTarget(**values) for values in json.loads(row.models))


def models_as_json(models: Sequence[TestedModel]) -> str:
    return json.dumps(
        [
            asdict(
                LearnedTarget(
                    target_id=model.target_id,
                    name=model.name,
                    version_id=model.version_id,
                    run_id=model.run_id or "",
                    cost_factor=model.cost_factor,
                )
            )
            for model in models
        ]
    )


def settings_of(row: LearnedRow) -> Learned:
    """Without the rules that it beats, because that depends on the policy of the moment."""
    weights = json.loads(row.weights or "{}")
    models = models_of(row)
    return Learned.model_construct(
        id=row.id,
        task=row.task,
        better=(),
        models=tuple(
            LearnedModel(
                target_id=model.target_id,
                version_id=model.version_id,
                cost_factor=model.cost_factor,
            )
            for model in models
        ),
        votes=VOTES,
        least_confidence=LEAST_CONFIDENCE,
        wrong_picos=row.wrong_micros * PICOS,
        currency=row.currency,
        familiar=Familiar.model_validate(weights["familiar"]),
        words=weights["words"],
        scales=tuple(weights["scales"]),
        starts=tuple(weights["starts"]),
        facts=tuple(tuple(column) for column in weights["facts"]),
    )


def store_trained(row: LearnedRow, trained: Trained) -> None:
    row.weights = json.dumps(asdict(trained.weights) | {"familiar": dict(trained.familiar)})
    row.models = json.dumps(
        [
            asdict(model) | {"passed_in_training": share}
            for model, share in zip(models_of(row), trained.passed_in_training, strict=True)
        ]
    )
    row.exam = json.dumps(
        [
            [
                case.tokens,
                case.is_familiar,
                case.passed,
                [[round(vote * 1_000) for vote in votes] for votes in case.chances],
            ]
            for case in trained.exam
        ]
    )
    row.exam_cases = len(trained.exam)


def as_router_model(row: LearnedRow) -> RouterModel:
    return RouterModel(
        id=row.id,
        task=row.task,
        line_id=row.line_id,
        test_set_id=row.test_set_id,
        test_set_version=row.test_set_version,
        wrong=Money(micros=row.wrong_micros, currency=row.currency),
        job_id=row.job_id,
        state=cast(State, row.state),
        started_at=row.started_at,
        started_by=row.started_by,
        finished_at=row.finished_at,
        models=models_of(row),
        cases=row.cases,
        exam_cases=row.exam_cases,
        turned_on_at=row.turned_on_at,
        turned_on_by=row.turned_on_by,
        turned_off_at=row.turned_off_at,
        problem=row.problem,
        next_step=row.next_step,
    )
