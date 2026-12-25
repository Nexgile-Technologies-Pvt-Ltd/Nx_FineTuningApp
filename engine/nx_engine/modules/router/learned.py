"""Trains a router model on the customer's own test results, and switches it on (RTR-15).

Which model does a question need? The test runs of a task say it for their own questions: each
one tells whether a model gave a good answer. A small model learns this from them, on the
processor, and without asking any model again. It may choose only where it did better than the
rules, on cases that were kept back. A person switches it on.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

import numpy as np
from nx_gateway.decide import Book, Decision, costs_to_choose, decide
from nx_gateway.familiar import LEAST_QUESTIONS, LEAST_WORDS, learn, words_of
from nx_gateway.learned import chances_for
from nx_gateway.settings import BetterThanRule, Learned, LearnedModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.contracts.pricing import Money
from nx_engine.contracts.router import RouterError, RouterNotFoundError
from nx_engine.contracts.security import THE_APP, Actor, Details
from nx_engine.core.ids import new_id
from nx_engine.core.jobs import Job, JobState
from nx_engine.modules.router.approval import Approval
from nx_engine.modules.router.learned_cases import (
    LearnedCases,
    Material,
    TrainingCases,
)
from nx_engine.modules.router.learned_exam import Compared, ExamCase, ExamResult, rule_of
from nx_engine.modules.router.learned_math import VOTES, Weights, train
from nx_engine.modules.router.learned_store import (
    DONE,
    FAILED,
    IS_ON,
    LEAST_CONFIDENCE,
    RUNNING,
    LearnedStore,
    RouterModel,
    Trained,
    models_as_json,
    row_of,
    settings_of,
    store_trained,
)
from nx_engine.modules.router.learned_use import Use, use_of
from nx_engine.modules.router.models import LearnedRow
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.policy_words import requests_for
from nx_engine.modules.router.routing import Routing
from nx_engine.modules.router.targets import Targets

log = logging.getLogger(__name__)

JOB = "router.train_router_model"
SCREEN = "/router/router-model"

#: One case in three is kept back for the exam (proposed).
EXAM_EACH = 3
MOST_WRONG_MICROS = 10**15
#: Any fixed number. The same cases always give the same router model.
SEED = 15


class TrainingNotPossibleError(RouterError):
    code = "router.training_not_possible"
    status = 409


class NotBetterError(RouterError):
    code = "router.router_model_not_better"
    status = 409


@dataclass(frozen=True, slots=True, kw_only=True)
class LearnedTask:
    """What the screen shows for one task."""

    task: str
    material: Material
    newest: RouterModel | None
    active: RouterModel | None
    currency: str | None
    """The one of the prices, when it is the same for all of these models."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TriedQuestion:
    """What a router model says about one question that a person has typed."""

    decision: Decision
    rule_target_id: str
    names: Mapping[str, str]
    answer_picos: Mapping[str, float]
    """What an answer of each model costs."""
    with_mistakes_picos: Mapping[str, float]


class LearnedModels:
    def __init__(
        self,
        parts: Parts,
        store: LearnedStore,
        routing: Routing,
        targets: Targets,
        approval: Approval,
        *,
        changed: Callable[[], None],
    ) -> None:
        self._parts = parts
        self._store = store
        self._routing = routing
        self._approval = approval
        self._cases = LearnedCases(parts, targets)
        self._changed = changed

    # Reading

    def tasks(self) -> list[LearnedTask]:
        book = self._routing.without_moves().book
        rows, found = self._store.every(), []
        for task in self._routing.policies.active().intact().tasks:
            material = self._cases.material(task, book)
            currencies = _currencies(material, book)
            found.append(
                LearnedTask(
                    task=task.name,
                    material=material,
                    newest=next((row for row in rows if row.task == task.name), None),
                    active=next((row for row in rows if row.task == task.name and row.is_on), None),
                    currency=currencies[0] if len(currencies) == 1 else None,
                )
            )
        return found

    def get(self, learned_id: str) -> RouterModel:
        return self._store.get(learned_id)

    def compared(self, learned_id: str) -> list[Compared]:
        """The exam against the rules and the prices of today."""
        return self._store.compared(learned_id, self._routing.without_moves().book)

    def use_of(self, model: RouterModel, exams: Sequence[Compared]) -> Use | None:
        """What it did with the newest requests. None: it is not on."""
        if model.turned_on_at is None or not model.is_on:
            return None
        with self._parts.read_session() as session:
            return use_of(session, model.id, model.task, model.turned_on_at, exams)

    # Training

    def start(self, task_name: str, wrong: Money) -> RouterModel:
        """Put the training into the list of jobs. It asks no model, so it costs nothing."""
        task = next(
            (t for t in self._routing.policies.active().intact().tasks if t.name == task_name), None
        )
        if task is None:
            raise RouterNotFoundError(f"The active policy has no task “{task_name}”.")
        if not 0 < wrong.micros <= MOST_WRONG_MICROS:
            raise TrainingNotPossibleError(
                "Nobody can weigh a price against mistakes that cost nothing.",
                next_step="Say what one wrong answer costs you. An estimate is enough.",
            )
        book = self._routing.without_moves().book
        material = self._cases.material(task, book)
        self._require_material(material)
        currencies = _currencies(material, book)
        if {*currencies} - {wrong.currency}:
            raise TrainingNotPossibleError(
                f"The models have prices in {' and '.join(currencies)}, and a wrong "
                f"answer in {wrong.currency}. Nobody can compare them.",
                next_step="Use one currency for all of them.",
            )
        assert task.line_id is not None and material.test_set_id is not None
        project_id = self._parts.projects.get_line(task.line_id).project_id
        actor = self._parts.security.identity.current()
        with self._parts.session() as session:
            running = select(LearnedRow.id).where(
                LearnedRow.task == task.name, LearnedRow.state == RUNNING
            )
            if session.scalars(running).first() is not None:
                raise TrainingNotPossibleError(
                    f"A router model for “{task.name}” is in training already.",
                    next_step="Wait until it has ended.",
                )
            row = LearnedRow(
                id=new_id(),
                task=task.name,
                line_id=task.line_id,
                test_set_id=material.test_set_id,
                test_set_version=material.test_set_version,
                wrong_micros=wrong.micros,
                currency=wrong.currency,
                state=RUNNING,
                started_at=self._parts.clock(),
                started_by=actor.name,
                models=models_as_json(material.known),
                cases=len(material.keys),
                exam_cases=0,
            )
            session.add(row)
            session.flush()
            row.job_id = self._parts.submit(
                JOB,
                {"learned_id": row.id},
                project_id,
                title=f"Train a router model for “{task.name}”",
                screen_path=SCREEN,
            )
            self._record(session, "router.router_model_training_started", row, actor)
        return self._store.get(row.id)

    def _require_material(self, material: Material) -> None:
        if material.missing:
            raise TrainingNotPossibleError(
                " ".join(material.missing),
                next_step="Add test cases, or test more models with the same test set.",
            )

    # The steps of the job

    def cases(self, learned_id: str) -> TrainingCases:
        """Read once more, because the job can wait in the list for a while."""
        row = self._store.get(learned_id)
        policy = self._routing.policies.active().intact()
        task = next((t for t in policy.tasks if t.name == row.task), None)
        if task is None:
            raise TrainingNotPossibleError(
                f"The active policy has no task “{row.task}” any more.",
                next_step="Choose another task.",
            )
        book = self._routing.without_moves().book
        material = self._cases.material(task, book)
        self._require_material(material)
        read, models = self._cases.read(material, book)
        with self._parts.session() as session:
            stored = row_of(session, learned_id)
            stored.models, stored.cases = models_as_json(models), len(read.questions)
            stored.test_set_id = material.test_set_id or ""
            stored.test_set_version = material.test_set_version or 0
        return read

    def finish(self, learned_id: str, trained: Trained) -> None:
        with self._parts.session() as session:
            row = row_of(session, learned_id)
            if row.state != RUNNING:
                return
            store_trained(row, trained)
            row.state, row.finished_at = DONE, self._parts.clock()
            self._record(session, "router.router_model_trained", row, THE_APP)

    def fail(self, learned_id: str, problem: str, next_step: str | None) -> None:
        with self._parts.session() as session:
            row = row_of(session, learned_id)
            if row.state != RUNNING:
                return
            row.state, row.finished_at = FAILED, self._parts.clock()
            row.problem, row.next_step = problem, next_step
            self._record(session, "router.router_model_training_failed", row, THE_APP)

    def job_ended(self, job: Job) -> None:
        """The job was cancelled, or it broke. After a good end there is nothing to do."""
        words = "Somebody stopped the training."
        if job.state is not JobState.CANCELLED:
            words = job.reason or "The training ended early."
        next_step = job.next_step or "Start the training again."
        self.fail(str(job.payload["learned_id"]), words, next_step)

    # On and off

    def turn_on(self, learned_id: str) -> RouterModel:
        """Only a router model that beats a rule on the cases of its exam. An older one of the
        same task goes off at the same moment. Raises GateOpenError while a decision is
        missing."""
        found = self._store.get(learned_id)
        if found.state != DONE:
            raise NotBetterError(
                "This router model was not trained to the end.", next_step="Train a new one."
            )
        won = [one for one in self.compared(learned_id) if one.result is ExamResult.BETTER]
        if not won:
            raise NotBetterError(
                "This router model does not beat the rules on cases that it has not seen, so the "
                "rules go on alone.",
                next_step="Add test cases on which the models differ, and train again.",
            )
        if not found.is_on:
            self._approval.of_router_model(found, won)
        actor, now = self._parts.security.identity.current(), self._parts.clock()
        with self._parts.session() as session:
            row = row_of(session, learned_id)
            others = select(LearnedRow).where(LearnedRow.task == row.task, IS_ON)
            for other in session.scalars(others):
                if other.id == row.id:
                    return found
                self._turn_off(session, other, actor)
            session.flush()
            row.turned_on_at, row.turned_on_by = now, actor.name
            row.turned_off_at = row.turned_off_by = None
            self._record(session, "router.router_model_turned_on", row, actor)
        self._changed()
        return self._store.get(learned_id)

    def turn_off(self, learned_id: str) -> RouterModel:
        with self._parts.session() as session:
            row = row_of(session, learned_id)
            if row.turned_on_at is not None and row.turned_off_at is None:
                self._turn_off(session, row, self._parts.security.identity.current())
        self._changed()
        return self._store.get(learned_id)

    def _turn_off(self, session: Session, row: LearnedRow, actor: Actor) -> None:
        row.turned_off_at, row.turned_off_by = self._parts.clock(), actor.name
        self._record(session, "router.router_model_turned_off", row, actor)

    # Trying a question

    def try_question(self, learned_id: str, question: str) -> TriedQuestion:
        """What would happen to this question. It is not stored, and no model gets it."""
        with self._parts.read_session() as session:
            row = row_of(session, learned_id)
            if row.weights is None:
                raise TrainingNotPossibleError(
                    "This router model was not trained to the end.", next_step="Train a new one."
                )
            learned = settings_of(row)
        book = self._routing.without_moves().book
        for request in requests_for(book, learned.task, self._parts.clock()):
            asked = replace(request, input_tokens=len(question.encode()) // 4)
            decision = decide(book, asked)
            if not decision.rule_ids:
                continue
            rule = rule_of(book, decision.rule_ids[0])
            costs = costs_to_choose(book, learned, rule, asked, decision.candidates)
            if len(costs) < 2:
                continue
            here = BetterThanRule(rule_id=rule.id, target_ids=tuple(costs))
            learned = learned.model_copy(update={"better": (here,)})
            with_it = Book(book.settings.model_copy(update={"learned": (learned,)}))
            tried = decide(with_it, asked, chances_for=lambda one: chances_for(one, question))
            assert tried.advice is not None
            chances = tried.advice.chances
            return TriedQuestion(
                decision=tried,
                rule_target_id=decide(with_it, asked).plan[0],
                names={name: book.targets[name].name for name in costs},
                answer_picos=costs,
                with_mistakes_picos={
                    name: cost + (1 - chances[name]) * learned.wrong_picos
                    for name, cost in costs.items()
                },
            )
        raise TrainingNotPossibleError(
            "No request of the active rules can choose between two models of this router model.",
            next_step="Look at the rules of this task, or train again.",
        )

    def _record(self, session: Session, action: str, row: LearnedRow, actor: Actor) -> None:
        details: Details = {
            "task": row.task,
            "test_set_id": row.test_set_id,
            "test_set_version": row.test_set_version,
            "cases": row.cases,
            "exam_cases": row.exam_cases,
            "wrong_micros": row.wrong_micros,
            "currency": row.currency,
        }
        self._parts.security.audit.record(
            action,
            "router_model",
            row.id,
            details,
            actor=actor,
            project_id=self._parts.projects.get_line(row.line_id).project_id,
            session=session,
        )


def _currencies(material: Material, book: Book) -> list[str]:
    models = (book.targets[model.target_id] for model in material.known)
    return sorted({price.currency for model in models for price in model.prices})


# What the job does in its own process


def is_for_the_exam(question: str) -> bool:
    """By its words alone, so that the same question is never on both sides. ``words_of``
    writes every number as 0, so a question with another number is the same one."""
    digest = hashlib.blake2b(" ".join(words_of(question)).encode(), digest_size=8).digest()
    return int.from_bytes(digest) % EXAM_EACH == 0


def learn_from(
    cases: TrainingCases, *, on_step: Callable[[float], bool] = lambda share: True
) -> Trained:
    """Train with two of three cases, and let the result answer the others."""
    kept_back = np.array([is_for_the_exam(question) for question in cases.questions])
    passed = np.array(cases.passed, dtype=np.bool_)
    seen = [q for q, back in zip(cases.questions, kept_back, strict=True) if not back]
    familiar = learn(seen)
    if familiar is None or not 0 < kept_back.sum() < len(kept_back):
        raise TrainingNotPossibleError(
            f"The questions of the test set are too short or too much alike. At least "
            f"{LEAST_QUESTIONS} different ones with {LEAST_WORDS} words or more are needed.",
            next_step="Add test cases with whole questions.",
        )
    weights = train(seen, passed[~kept_back], seed=SEED, on_step=on_step)
    # The gateway reads the questions of the exam, too. So both come to the same result.
    names = [str(at) for at in range(passed.shape[1])]
    learned = exam_model(weights, names, familiar.model_dump())
    exam = []
    for at in np.flatnonzero(kept_back):
        chances = chances_for(learned, cases.questions[at])
        exam.append(
            ExamCase(
                tokens=cases.tokens[at],
                is_familiar=chances.is_familiar,
                passed=tuple(cases.passed[at]),
                chances=tuple(chances.of[name] for name in names),
            )
        )
    return Trained(
        weights=weights,
        familiar=familiar.model_dump(),
        passed_in_training=tuple(float(share) for share in passed[~kept_back].mean(axis=0)),
        exam=tuple(exam),
    )


def exam_model(weights: Weights, names: Sequence[str], familiar: Mapping[str, object]) -> Learned:
    return Learned.model_validate(
        {
            "id": "exam",
            "task": "exam",
            "better": [{"rule_id": "exam", "target_ids": names}],
            "models": [LearnedModel(target_id=name) for name in names],
            "votes": VOTES,
            "least_confidence": LEAST_CONFIDENCE,
            "wrong_picos": 1,
            "currency": "XXX",
            "familiar": familiar,
            "words": weights.words,
            "scales": weights.scales,
            "starts": weights.starts,
            "facts": weights.facts,
        }
    )
