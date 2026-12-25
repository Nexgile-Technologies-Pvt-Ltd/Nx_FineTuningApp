"""Ask the base model questions from the training data, and keep what came out (FIT-13)."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from itertools import batched

import sqlalchemy as sa

from nx_engine.contracts.catalogue import (
    Catalogue,
    CatalogueError,
    LicenceDecision,
    ModelEntry,
    ModelKind,
    ModelUse,
    Purpose,
)
from nx_engine.contracts.cost import Activity, BudgetDecision, Cost, CostScope
from nx_engine.contracts.datasets import Datasets, DatasetsError, DatasetVersion, Split
from nx_engine.contracts.evaluation import (
    AnswersNotGradedError,
    Evaluation,
    EvaluationError,
    TestSet,
)
from nx_engine.contracts.fit import FitError
from nx_engine.contracts.llm import (
    CallContext,
    CallRefusedError,
    CancelToken,
    Llm,
    ModelRoute,
    Place,
)
from nx_engine.contracts.pricing import Money, Pricing, TokenUsage, token_cost
from nx_engine.contracts.projects import ModelLine, Projects
from nx_engine.contracts.security import THE_APP, Audit, Security
from nx_engine.core import db

from ..models import ProbeMarkRow, ProbeRow, ProbeRowRow
from .asking import MOST_ROOM, NothingWorksError, ProbeAnswer, StoppedError, Subject, ask, room_for
from .grading import Graders, graders_of
from .groups import FitFactFinding, FitFactGroup, FitFactResult, FitProbeAnswer, group_of, result_of
from .questions import Drawn, Question, draw, find_again

USUAL_ROWS, MOST_ROWS = 100, 500
USUAL_ANSWERS, MOST_ANSWERS = 5, 9
#: The room for reasoning steps of a model at a provider (contracts/llm.py).
REASONING = 4_096
#: What a judge reads besides the question and the two answers (proposed, for the estimate only).
JUDGE_PROMPT = 2_000
_LONGEST_KEPT = 2_000
_AT_ONCE = 5


class FitProbeState(StrEnum):
    RUNNING = "running"
    FINISHED = "finished"
    STOPPED = "stopped"
    FAILED = "failed"


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeModel:
    """A base model that could be tuned, and whether it can answer now."""

    id: str
    name: str
    can_answer: bool
    detail: str
    stays_here: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeSetup:
    datasets: tuple[DatasetVersion, ...]
    models: tuple[ProbeModel, ...]
    test_sets: tuple[TestSet, ...]
    can_grade: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeRequest:
    line_id: str
    dataset_version_id: str
    model_id: str
    test_set_id: str
    rows: int = USUAL_ROWS
    answers: int = USUAL_ANSWERS


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbePlan:
    line: ModelLine
    dataset: DatasetVersion
    test_set: TestSet
    model_name: str
    route: ModelRoute
    drawn: Drawn
    judges: tuple[str, ...]
    questions: int
    """How often the base model is asked."""
    most_cost: Money | None
    cost_note: str
    budget: BudgetDecision


@dataclass(frozen=True, slots=True, kw_only=True)
class AskedRow:
    row_id: str
    group: FitFactGroup
    answers: tuple[ProbeAnswer, ...]
    question: Question | None
    """None when the row has left the version."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Probe:
    id: str
    line_id: str
    project_id: str
    dataset_version_id: str
    dataset_name: str
    model_id: str
    model_name: str
    test_set_id: str
    test_set_name: str
    test_set_version: int
    answers: int
    state: FitProbeState
    started_at: datetime
    started_by: str
    ended_at: datetime | None
    problem: str | None
    next_step: str | None
    rows_in_version: int
    can_ask: int
    left_out: dict[str, int]
    drawn: int
    asked: int
    result: FitFactResult


@dataclass(frozen=True, slots=True, kw_only=True)
class ProbeMark:
    """Somebody said that the probe does not matter for this line, for example because the task is about style."""

    reason: str
    by: str
    at: datetime


class ProbeService:
    def __init__(
        self,
        *,
        projects: Projects,
        datasets: Datasets,
        evaluation: Evaluation,
        catalogue: Catalogue,
        pricing: Pricing,
        llm: Llm,
        cost: Cost,
        security: Security,
        now: Callable[[], datetime],
        new_id: Callable[[], str],
        in_background: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        self._projects = projects
        self._datasets = datasets
        self._evaluation = evaluation
        self._catalogue = catalogue
        self._pricing = pricing
        self._llm = llm
        self._cost = cost
        self._security = security
        self._audit: Audit = security.audit
        self._now = now
        self._new_id = new_id
        self._in_background = in_background or _one_after_the_other()
        self._running: dict[str, CancelToken] = {}
        self._lock = threading.Lock()

    # --- before the start

    def setup(self, line_id: str) -> ProbeSetup:
        line = self._projects.get_line(line_id)
        return ProbeSetup(
            datasets=tuple(
                version
                for version in self._datasets.list_versions(line_id=line_id)
                if version.rows_by_split.get(Split.TRAIN)
            ),
            models=tuple(self._models(line)),
            test_sets=tuple(self._evaluation.list_test_sets(line_id)),
            can_grade=graders_of(self._evaluation) is not None,
        )

    def _models(self, line: ModelLine) -> Iterator[ProbeModel]:
        """The ones that could be tuned. What another model knows says nothing about the training."""
        for entry in self._catalogue.list_models(project_id=line.project_id):
            if entry.use is not ModelUse.CHAT or entry.kind not in _CAN_BE_TUNED:
                continue
            if not self._may_be_tuned(entry, line).allowed:
                continue
            route = self._llm.find_route(entry.id)
            yield ProbeModel(
                id=entry.id,
                name=entry.name,
                can_answer=route.place is not Place.NOWHERE,
                detail=f"{route.detail} {route.next_step}".strip(),
                stays_here=route.stays_here,
            )

    def _may_be_tuned(self, entry: ModelEntry, line: ModelLine) -> LicenceDecision:
        return self._catalogue.licence_check(
            entry.id, Purpose.BASE, project_id=line.project_id, line_id=line.id, only_look=True
        )

    def plan(self, wanted: ProbeRequest) -> ProbePlan:
        """Which rows are asked, and what it costs at most. Nothing is sent."""
        line = self._projects.get_line(wanted.line_id)
        dataset = self._datasets.get_version(wanted.dataset_version_id)
        test_set = self._evaluation.get_test_set(wanted.test_set_id)
        if dataset.line_id != line.id or test_set.line_id != line.id:
            raise FitError(
                "probe_of_another_line",
                "The dataset or the test set belongs to another model line.",
                "Choose a dataset and a test set of this model line.",
            )
        graders = self._graders()
        entry = self._catalogue.get_model(wanted.model_id)
        if entry.kind not in _CAN_BE_TUNED:
            raise FitError(
                "model_cannot_be_tuned",
                f"{entry.name} cannot be tuned here, so what it knows says nothing about the training.",
                "Choose the open model that you want to tune.",
            )
        if not (licence := self._may_be_tuned(entry, line)).allowed:
            raise FitError("licence", licence.reason, licence.next_step, status=409)
        route = self._llm.find_route(entry.id)
        if route.place is Place.NOWHERE:
            raise FitError("model_cannot_answer", route.detail, route.next_step, status=409)
        hidden = self._evaluation.hidden_dataset_rows()
        drawn = draw(self._datasets, dataset.id, wanted.rows, hidden)
        if not drawn.questions:
            raise FitError(
                "no_rows_to_ask",
                f"No training row of {_name(dataset)} is a question with an answer.",
                "Choose another version of the dataset.",
            )
        try:
            judges = tuple(graders.judge_models(test_set.id, version=test_set.version))
        except AnswersNotGradedError as error:  # for example, nobody compared the judge with people
            raise FitError(
                "graders_cannot_decide", error.detail, error.next_step, status=409
            ) from None
        most, note = self._most_cost(entry.id, route, drawn, wanted.answers, judges)
        return ProbePlan(
            line=line,
            dataset=dataset,
            test_set=test_set,
            model_name=entry.name,
            route=route,
            drawn=drawn,
            judges=tuple(self._catalogue.get_model(one).name for one in judges),
            questions=len(drawn.questions) * wanted.answers,
            most_cost=most,
            cost_note=note,
            budget=self._cost.check_budget(
                CostScope(
                    activity=Activity.EVALUATION, project_id=line.project_id, line_id=line.id
                ),
                most,
            ),
        )

    def _graders(self) -> Graders:
        found = graders_of(self._evaluation)
        if found is None:
            raise FitError(
                "graders_not_ready",
                "The app cannot use the graders of a test set for single answers yet.",
                "Update the app when a newer version is there. The other parts of the fit check work.",
                status=409,
            )
        return found

    def _most_cost(
        self, model_id: str, route: ModelRoute, drawn: Drawn, answers: int, judges: Sequence[str]
    ) -> tuple[Money | None, str]:
        """An upper limit: a token has at least one character, and every answer has its full length."""
        asked = drawn.questions
        questions = len(asked) * answers
        rooms = sum(room_for(one) for one in asked) * answers
        texts = sum(one.length for one in asked) * answers
        references = sum(len(one.reference) for one in asked) * answers
        amounts: list[Money] = []
        for one, where, tokens_in, tokens_out in (
            (model_id, route, texts, rooms + REASONING * questions),
            *(
                (
                    judge,
                    self._llm.find_route(judge),
                    texts + references + rooms + JUDGE_PROMPT * questions,
                    (MOST_ROOM + REASONING) * questions,
                )
                for judge in judges
            ),
        ):
            if where.stays_here:
                continue
            entry = self._catalogue.get_model(one)
            found = (
                self._pricing.price(entry.id, where.price_path, self._now())
                if where.price_path
                else None
            )
            if found is None or found.price is None:
                return None, f"The price book has no price for {entry.name}."
            usage = TokenUsage(tokens_in, tokens_out, 0, 0, questions)
            amounts.append(token_cost(found.price, usage).amount.rounded())
        if len({amount.currency for amount in amounts}) > 1:
            return None, "The models are priced in different currencies, so there is no sum."
        if not amounts:
            return Money.zero("USD"), "Nothing is sent to a provider."
        total = amounts[0]
        for amount in amounts[1:]:
            total += amount
        return total, "This is the most it can cost, if every answer has its full length."

    # --- a probe

    def start(self, wanted: ProbeRequest, *, seen_cost: Money | None) -> Probe:
        line = self._projects.require_writable(wanted.line_id)
        plan = self.plan(wanted)
        self._check_seen(plan, seen_cost)
        if not plan.budget.allowed:
            raise FitError(
                "budget", plan.budget.reason, plan.budget.next_step or "Ask for a higher budget."
            )
        with db.read_session() as session:
            if session.scalars(
                sa.select(ProbeRow.id).where(
                    ProbeRow.line_id == line.id, ProbeRow.state == FitProbeState.RUNNING
                )
            ).first():
                raise FitError(
                    "probe_is_running",
                    "The app already asks the base model questions for this model line.",
                    "Wait until it has ended, or stop it.",
                    status=409,
                )
        probe_id = self._new_id()
        with db.session() as session:
            session.add(
                ProbeRow(
                    id=probe_id,
                    project_id=line.project_id,
                    line_id=line.id,
                    dataset_version_id=plan.dataset.id,
                    dataset_name=_name(plan.dataset),
                    model_id=wanted.model_id,
                    model_name=plan.model_name,
                    test_set_id=plan.test_set.id,
                    test_set_name=plan.test_set.name,
                    test_set_version=plan.test_set.version,
                    answers=wanted.answers,
                    state=FitProbeState.RUNNING,
                    started_at=self._now(),
                    started_by=self._security.identity.current().name,
                    ended_at=None,
                    problem=None,
                    next_step=None,
                    rows_in_version=plan.drawn.rows,
                    can_ask=plan.drawn.can_ask,
                    left_out=plan.drawn.left_out,
                )
            )
            session.flush()
            session.add_all(
                ProbeRowRow(
                    probe_id=probe_id,
                    place=place,
                    position=one.position,
                    row_id=one.row_id,
                    outcome=None,
                    answers=[],
                )
                for place, one in enumerate(plan.drawn.questions)
            )
            self._audit.record(
                "fit.probe_started",
                "fit_probe",
                probe_id,
                {
                    "line_id": line.id,
                    "dataset_version_id": plan.dataset.id,
                    "model_id": wanted.model_id,
                    "test_set_id": plan.test_set.id,
                    "test_set_version": plan.test_set.version,
                    "rows": len(plan.drawn.questions),
                    "times_each": wanted.answers,
                },
                project_id=line.project_id,
                session=session,
            )
        self._go(probe_id)
        return self.get(probe_id)

    @staticmethod
    def _check_seen(plan: ProbePlan, seen_cost: Money | None) -> None:
        if plan.most_cost is None or not plan.most_cost.total_picos:
            return
        if plan.most_cost != seen_cost:
            raise FitError(
                "cost_not_seen",
                f"This can cost {plan.most_cost.show()} at outside providers. {plan.cost_note}",
                "Look at the cost, then start again.",
                status=409,
            )

    def stop(self, probe_id: str) -> Probe:
        """Stop asking. The answers so far stay, and count."""
        found = self.get(probe_id)
        if found.state is not FitProbeState.RUNNING:
            return found
        with self._lock:
            token = self._running.get(probe_id)
        if token is not None:
            token.cancel()
        self._end(probe_id, FitProbeState.STOPPED, by_hand=True)
        return self.get(probe_id)

    def go_on_with(self, probe_id: str) -> Probe:
        """Ask the rows that have no result yet, for example after a problem."""
        found = self.get(probe_id)
        self._projects.require_writable(found.line_id)
        self._graders()
        if found.state in (FitProbeState.STOPPED, FitProbeState.FAILED):
            with db.session() as session:
                row = session.get_one(ProbeRow, probe_id)
                row.state, row.ended_at = FitProbeState.RUNNING, None
                row.problem = row.next_step = None
                self._audit.record(
                    "fit.probe_continued",
                    "fit_probe",
                    probe_id,
                    {"line_id": found.line_id, "rows_left": found.drawn - found.asked},
                    project_id=found.project_id,
                    session=session,
                )
            self._go(probe_id)
        return self.get(probe_id)

    def go_on(self) -> None:
        """After a restart: go on with what the end of the app interrupted."""
        query = sa.select(ProbeRow.id).where(ProbeRow.state == FitProbeState.RUNNING)
        with db.read_session() as session:
            interrupted = session.scalars(query).all()
        for probe_id in interrupted:
            self._go(probe_id)

    def close(self) -> None:
        """The app ends. What still runs goes on at the next start."""
        with self._lock:
            for token in self._running.values():
                token.cancel()

    def _go(self, probe_id: str) -> None:
        token = CancelToken()
        with self._lock:
            self._running[probe_id] = token
        self._in_background(lambda: self._work(probe_id, token))

    def _work(self, probe_id: str, cancel: CancelToken) -> None:
        try:
            self._ask_all(probe_id, cancel)
        except StoppedError:
            return  # `stop` has written it down, or the app ends
        except NothingWorksError as error:
            self._end(probe_id, FitProbeState.FAILED, problem=(str(error), error.next_step))
        except (
            CallRefusedError,
            CatalogueError,
            DatasetsError,
            EvaluationError,
            FitError,
        ) as error:
            self._end(probe_id, FitProbeState.FAILED, problem=(error.detail, error.next_step))
        except Exception:
            self._end(
                probe_id,
                FitProbeState.FAILED,
                problem=(
                    "The app could not go on because of an error of its own.",
                    "Go on with it. If it stops again, look into the log file.",
                ),
            )
            raise
        else:
            self._end(probe_id, FitProbeState.FINISHED)
        finally:
            with self._lock:
                if self._running.get(probe_id) is cancel:
                    del self._running[probe_id]

    def _end(
        self,
        probe_id: str,
        state: FitProbeState,
        *,
        problem: tuple[str, str] | None = None,
        by_hand: bool = False,
    ) -> None:
        with db.session() as session:
            row = session.get(ProbeRow, probe_id)
            if row is None or row.state != FitProbeState.RUNNING:
                return
            row.state, row.ended_at = state, self._now()
            if problem is not None:
                row.problem, row.next_step = problem
            self._audit.record(
                "fit.probe_stopped" if by_hand else "fit.probe_ended",
                "fit_probe",
                probe_id,
                {"line_id": row.line_id, "state": state.value},
                actor=None if by_hand else THE_APP,
                project_id=row.project_id,
                session=session,
            )

    # --- asking

    def _ask_all(self, probe_id: str, cancel: CancelToken) -> None:
        graders = self._graders()
        with db.read_session() as session:
            probe = session.get(ProbeRow, probe_id)
            if probe is None:
                return
            open_rows = session.execute(
                sa.select(ProbeRowRow.place, ProbeRowRow.position, ProbeRowRow.row_id)
                .where(ProbeRowRow.probe_id == probe_id, ProbeRowRow.outcome.is_(None))
                .order_by(ProbeRowRow.place)
            ).all()
        subject = Subject(
            model_id=probe.model_id,
            answers=probe.answers,
            test_set_id=probe.test_set_id,
            test_set_version=probe.test_set_version,
            context=CallContext(project_id=probe.project_id, line_id=probe.line_id),
        )
        wanted = {position: row_id for _, position, row_id in open_rows}
        questions = find_again(self._datasets, probe.dataset_version_id, wanted)
        for some in batched(open_rows, _AT_ONCE):
            asked = [
                (place, questions[row_id][0]) for place, _, row_id in some if row_id in questions
            ]
            gone = [place for place, _, row_id in some if row_id not in questions]
            answers = ask(self._llm, graders, subject, [one for _, one in asked], cancel)
            self._keep(
                probe_id,
                {place: found for (place, _), found in zip(asked, answers, strict=True)},
                gone,
            )

    def _keep(
        self, probe_id: str, found: dict[int, tuple[ProbeAnswer, ...]], gone: Sequence[int]
    ) -> None:
        with db.session() as session:
            if session.get(ProbeRow, probe_id) is None:  # its line was deleted
                raise StoppedError
            for place, answers in found.items():
                row = session.get_one(ProbeRowRow, (probe_id, place))
                row.outcome = group_of([one.outcome for one in answers])
                row.answers = [
                    {
                        "text": one.text[:_LONGEST_KEPT],
                        "outcome": one.outcome.value,
                        "reason": one.reason[:_LONGEST_KEPT],
                    }
                    for one in answers
                ]
            for place in gone:
                session.delete(session.get_one(ProbeRowRow, (probe_id, place)))

    # --- reading

    def get(self, probe_id: str) -> Probe:
        with db.read_session() as session:
            row = session.get(ProbeRow, probe_id)
        if row is None:
            raise FitError(
                "probe_not_found",
                "This probe does not exist.",
                "Open the fit check of the model line and choose one from the list.",
                status=404,
            )
        return self._read([row])[0]

    def of_line(self, line_id: str, limit: int = 20) -> list[Probe]:
        """The newest first."""
        query = sa.select(ProbeRow).where(ProbeRow.line_id == line_id)
        with db.read_session() as session:
            rows = session.scalars(query.order_by(ProbeRow.id.desc()).limit(limit)).all()
        return self._read(rows)

    def newest_that_counts(self, line_id: str) -> Probe | None:
        """The newest one that has ended and says something. None when somebody set the probe aside."""
        if self.mark(line_id) is not None:
            return None
        return next(
            (
                probe
                for probe in self.of_line(line_id)
                if probe.state is not FitProbeState.RUNNING
                and probe.result.finding is not FitFactFinding.TOO_FEW
            ),
            None,
        )

    @staticmethod
    def _read(rows: Sequence[ProbeRow]) -> list[Probe]:
        counts: dict[str, Counter[str | None]] = {row.id: Counter() for row in rows}
        with db.read_session() as session:
            for probe_id, group, count in session.execute(
                sa.select(ProbeRowRow.probe_id, ProbeRowRow.outcome, sa.func.count())
                .where(ProbeRowRow.probe_id.in_(list(counts)))
                .group_by(ProbeRowRow.probe_id, ProbeRowRow.outcome)
            ):
                counts[probe_id][group] = count
        found = []
        for row in rows:
            groups = {FitFactGroup(name): n for name, n in counts[row.id].items() if name}
            asked = sum(groups.values())
            found.append(
                Probe(
                    **{name: getattr(row, name) for name in _SAME},
                    state=FitProbeState(row.state),
                    drawn=asked + counts[row.id][None],
                    asked=asked,
                    result=result_of(groups, asked_all=asked >= row.can_ask),
                )
            )
        return found

    def rows(
        self, probe_id: str, group: FitFactGroup | None, *, after: int, limit: int
    ) -> tuple[list[AskedRow], int | None]:
        """Rows with their answers, and where the next page starts. The question comes from the dataset, so
        this module keeps no copy of it."""
        probe = self.get(probe_id)
        query = sa.select(ProbeRowRow).where(
            ProbeRowRow.probe_id == probe_id,
            ProbeRowRow.position > after,
            ProbeRowRow.outcome.is_not(None) if group is None else ProbeRowRow.outcome == group,
        )
        with db.read_session() as session:
            rows = session.scalars(query.order_by(ProbeRowRow.position).limit(limit + 1)).all()
        page = rows[:limit]
        try:
            questions = find_again(
                self._datasets,
                probe.dataset_version_id,
                {row.position: row.row_id for row in page},
            )
        except DatasetsError:  # the version was deleted
            questions = {}
        return [
            AskedRow(
                row_id=row.row_id,
                group=FitFactGroup(row.outcome or ""),
                answers=tuple(
                    ProbeAnswer(
                        text=one["text"],
                        outcome=FitProbeAnswer(one["outcome"]),
                        reason=one["reason"],
                    )
                    for one in row.answers
                ),
                question=questions[row.row_id][0] if row.row_id in questions else None,
            )
            for row in page
        ], (page[-1].position if len(rows) > limit else None)

    def row_ids(self, probe_id: str, group: FitFactGroup) -> list[str]:
        """The IDs of all rows of a group, to take them out of the dataset."""
        self.get(probe_id)
        with db.read_session() as session:
            return list(
                session.scalars(
                    sa.select(ProbeRowRow.row_id)
                    .where(ProbeRowRow.probe_id == probe_id, ProbeRowRow.outcome == group)
                    .order_by(ProbeRowRow.position)
                )
            )

    # --- "not relevant here"

    def mark(self, line_id: str) -> ProbeMark | None:
        self._projects.get_line(line_id)
        with db.read_session() as session:
            row = session.get(ProbeMarkRow, line_id)
        return ProbeMark(reason=row.reason, by=row.marked_by, at=row.marked_at) if row else None

    def set_mark(self, line_id: str, reason: str) -> ProbeMark:
        line = self._projects.require_writable(line_id)
        if not reason.strip():
            raise FitError(
                "probe_reason_needed",
                "The probe can only be set aside with a reason.",
                "Write why new facts do not matter for this task, for example that it is about style.",
            )
        by, at = self._security.identity.current().name, self._now()
        with db.session() as session:
            row = session.get(ProbeMarkRow, line_id) or ProbeMarkRow(
                line_id=line_id, project_id=line.project_id
            )
            row.reason, row.marked_by, row.marked_at = reason.strip(), by, at
            session.add(row)
            self._audit.record(
                "fit.probe_set_aside",
                "model_line",
                line_id,
                {"reason": reason.strip()},
                project_id=line.project_id,
                session=session,
            )
        return ProbeMark(reason=reason.strip(), by=by, at=at)

    def end_mark(self, line_id: str) -> None:
        line = self._projects.require_writable(line_id)
        with db.session() as session:
            row = session.get(ProbeMarkRow, line_id)
            if row is None:
                return
            session.delete(row)
            self._audit.record(
                "fit.probe_counts_again",
                "model_line",
                line_id,
                {"reason_before": row.reason},
                project_id=line.project_id,
                session=session,
            )


_CAN_BE_TUNED = (ModelKind.OPEN_WEIGHTS, ModelKind.IMPORTED)
_SAME = (
    "id",
    "line_id",
    "project_id",
    "dataset_version_id",
    "dataset_name",
    "model_id",
    "model_name",
    "test_set_id",
    "test_set_name",
    "test_set_version",
    "answers",
    "started_at",
    "started_by",
    "ended_at",
    "problem",
    "next_step",
    "rows_in_version",
    "can_ask",
    "left_out",
)


def _name(version: DatasetVersion) -> str:
    return f"{version.dataset_name}, version {version.number}"


def _one_after_the_other() -> Callable[[Callable[[], None]], None]:
    """One probe at a time in a thread, because the base model may fill the whole graphics card."""
    turn = threading.Lock()

    def start(work: Callable[[], None]) -> None:
        def run() -> None:
            with turn:
                work()

        threading.Thread(target=run, name="fit-probe", daemon=True).start()

    return start
