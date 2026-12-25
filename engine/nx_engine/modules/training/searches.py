"""Runs a search for good settings (TRN-12): one trial after the other, inside its budget.

A trial is a run like any other. It holds money, writes events and can be opened. What is
special is written down here: who starts it, when it is over, and which files stay.

The budget is working time. Each trial gets what is left of it as `max_seconds`, and the worker
ends by itself before that. So the search stays inside its budget even when the engine stops.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

import sqlalchemy as sa

from nx_engine.contracts.cost import BudgetDecision, BudgetRefusedError, Cost
from nx_engine.contracts.datasets import Datasets, Split
from nx_engine.contracts.projects import LineEvent, Outcome, Projects, Trigger, TriggerKind
from nx_engine.contracts.projects import Stage as LineStage
from nx_engine.contracts.security import AuditCategory, AuditResult, Security
from nx_engine.contracts.training import (
    RunFileError,
    RunNotFoundError,
    RunSpec,
    RunState,
    RunStateError,
    TrainingError,
    load_run_file,
)
from nx_engine.core import db, licence, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import BigInt, utc_now

from .choices import LaunchChoices
from .compare import common_cause, kept_check
from .forks import with_changes
from .models import RunRow, SearchRow, TrialRow
from .plan import Answer, CandidatePlan, PlanProblem, problem_of, scope_of, upper_amount
from .rules import UnusualSetting, unusual
from .search import (
    FAILURES,
    KEPT,
    Course,
    Measured,
    SearchChoices,
    SearchRange,
    Spread,
    Tried,
    Values,
    changes_for,
    course_of,
    epochs_of,
    expected_seconds,
    highest,
    is_weak,
    next_values,
    ranked,
    searchable,
    seconds_for,
    spread_of,
    steps_of,
)

if TYPE_CHECKING:
    from .service import TrainingService

log = logging.getLogger(__name__)

LOOK_EVERY_S = 2.0
"""While a search is open. A weak trial costs money until somebody looks at it."""
RESTING_S = 30.0

ENDED = frozenset({RunState.SUCCEEDED, RunState.FAILED, RunState.CANCELLED})

type Trials = list[tuple[TrialRow, RunRow]]
"""In the order in which they were started."""


class SearchEnd(StrEnum):
    """Why a search is over, or waits. These are the codes in its row."""

    ALL_TRIALS = "all_trials"
    BUDGET = "budget"
    NOTHING_NEW = "nothing_new"
    ONLY_FAILURES = "only_failures"
    CANCELLED = "cancelled"
    TRIAL_PAUSED = "trial_paused"
    NO_MONEY = "no_money"
    NOT_READY = "not_ready"
    """The model line or the computer stands in the way."""


class SearchPlan(Answer):
    """What a search would do. Nothing is started yet."""

    can_start: bool
    problems: list[PlanProblem]
    warnings: list[str]
    digest: str | None
    """Send it back to start exactly this."""
    trial: CandidatePlan
    """The estimate for the trial that needs the most time and memory."""
    target_name: str
    train_rows: int
    validation_rows: int
    limit_seconds: int
    limited_by: str
    """`time` or `money`: which of the two limits is reached first."""
    limit_micros: BigInt | None
    """The most that the search can cost. None when the price is not known."""
    currency: str | None
    trials_at_least: int | None
    """How many trials fit into the limits if each one takes as long as the estimate says at
    most. None when the time is not known."""
    most_trials: int


@dataclass(frozen=True, slots=True)
class TrialNow:
    """How far a trial is, also while it runs."""

    trial: TrialRow
    run: RunRow
    loss: float | None
    best_step: int | None
    steps: int
    total_steps: int | None
    used_seconds: int


@dataclass(frozen=True, slots=True)
class SearchState:
    """A search with its trials, as the screen needs it."""

    row: SearchRow
    trials: list[TrialNow]
    used_seconds: int
    used_micros: int | None
    """At the price of the plan. None when the price is not known."""
    spread: Spread | None
    best_run_id: str | None
    room_for_second_seed: bool


class Searches:
    def __init__(self, training: TrainingService) -> None:
        self._training = training
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._closing = threading.Event()
        self._thread: threading.Thread | None = None
        self._ended_courses: dict[str, Course] = {}
        """Of trials that are over, because every look at a search needs them."""

    # --- before the start ---------------------------------------------------------------

    def plan(self, choices: SearchChoices) -> SearchPlan:
        """The estimate is for the largest trial, so every other one is smaller."""
        planner = self._training.planner
        problems: list[PlanProblem] = []
        base = planner.plan(choices.launch)
        [first] = base.candidates
        problems += first.problems or ([base.blocked] if base.blocked else [])
        trial = first
        spec: RunSpec | None = None
        if first.run_file:
            spec = load_run_file(first.run_file)
            problems += _outside(first.unusual)
            problems += _wrong_ranges(spec, choices.ranges)
        if spec is not None and not problems:
            largest = with_changes(spec, changes_for(highest(choices.ranges, spec), spec))
            [trial] = planner.plan(_with_values(choices, largest)).candidates
            problems += trial.problems
        if not self._has_validation(choices.launch):
            problems.append(
                PlanProblem(
                    code="training.search_needs_validation",
                    detail="The dataset of the last part has no validation rows, so trials "
                    "cannot be compared. The rows of a test set are never used for that.",
                    next_step="Choose a dataset version with a validation part.",
                )
            )
        seconds, by_money = round(choices.hours * 3600), None
        if choices.most_micros is not None:
            by_money = seconds_for(choices.most_micros, trial.model_dump())
            if by_money is None:
                problems.append(
                    PlanProblem(
                        code="training.search_price_unknown",
                        detail="Nobody knows what an hour on this computer costs, so the search "
                        "cannot keep a limit of money.",
                        next_step="Enter a price for this computer in its settings, or leave the "
                        "limit of money empty. The limit of time still holds.",
                    )
                )
        limit = seconds if by_money is None else min(seconds, by_money)
        fits = limit // trial.high_seconds if trial.high_seconds else None
        if fits is not None and fits < 2 and not problems:
            problems.append(_too_small(limit, trial.high_seconds or 0))
        cost = None
        if trial.cost_high_micros is not None and trial.high_seconds:
            cost = -(-trial.cost_high_micros * limit // trial.high_seconds)
        warnings = list(base.warnings)
        if not problems and (refused := self._refused(choices.launch, trial, cost)):
            decision, for_one = refused
            if for_one:
                problems.append(
                    PlanProblem(
                        code=decision.code, detail=decision.reason, next_step=decision.next_step
                    )
                )
            else:
                warnings.append(
                    f"The budget of the project is smaller than this search. {decision.reason} "
                    "The search is paused when that budget has no more room."
                )
        if fits is None:
            warnings.append(
                "Nobody knows yet how long a trial takes. The first one shows it, and the search "
                "ends when the rest of the budget is not enough for another one."
            )
        elif fits < choices.most_trials:
            warnings.append(
                f"The budget is enough for {fits} trials if each one takes as long as the "
                "estimate says at most. Weak trials end early, so there can be more."
            )
        return SearchPlan(
            can_start=not problems,
            problems=problems,
            warnings=warnings,
            digest=_digest(spec, choices) if spec else None,
            trial=trial,
            target_name=base.target_name,
            train_rows=base.train_rows,
            validation_rows=base.validation_rows,
            limit_seconds=limit,
            limited_by="time" if by_money is None or seconds <= by_money else "money",
            limit_micros=cost,
            currency=trial.currency,
            trials_at_least=fits,
            most_trials=choices.most_trials,
        )

    def _has_validation(self, launch: LaunchChoices) -> bool:
        version = registry.get(Datasets).get_version(launch.stages[-1].dataset_version_id)
        return version.rows_by_split.get(Split.VALIDATION, 0) > 0

    def _refused(
        self, launch: LaunchChoices, trial: CandidatePlan, all_micros: int | None
    ) -> tuple[BudgetDecision, bool] | None:
        """What the budgets of the project say. The second value is True when there is not even
        room for one trial."""
        scope = scope_of(launch.project_id, launch.line_id)
        target = self._training.planner.target(launch.target_id)
        for micros, for_one in ((trial.cost_high_micros, True), (all_micros, False)):
            amount = upper_amount(micros, trial.currency, target)
            decision = registry.get(Cost).check_budget(scope, amount, model=trial.model_id)
            if not decision.allowed:
                return decision, for_one
        return None

    def start(self, choices: SearchChoices, confirmed: str) -> str:
        """Starts the search that the plan showed. The first trial begins at once."""
        self._training.check_line(choices.launch.project_id, choices.launch.line_id)
        licence.need()  # no new search after the licence of a team server ended (NFR-2)
        plan = self.plan(choices)
        if plan.problems:
            [first, *_] = plan.problems
            raise TrainingError(first.detail, code=first.code, next_step=first.next_step)
        if plan.digest != confirmed:
            raise TrainingError(
                "The plan has changed since you confirmed it. Nothing was started.",
                code="training.plan_conflict",
                status=409,
                next_step="Look at the new plan, then confirm it again.",
            )
        [base] = self._training.planner.plan(choices.launch).candidates
        search_id = new_id()
        row = SearchRow(
            id=search_id,
            project_id=choices.launch.project_id,
            line_id=choices.launch.line_id,
            name=choices.launch.name,
            model_id=base.model_id,
            model_name=base.model_name,
            target_id=choices.launch.target_id,
            run_file=base.run_file,
            ranges=[one.model_dump() for one in choices.ranges],
            seed=choices.seed,
            most_trials=choices.most_trials,
            limit_seconds=plan.limit_seconds,
            limit_micros=choices.most_micros,
            planned_seconds=plan.trial.high_seconds,
            planned_micros=plan.trial.cost_high_micros,
            currency=plan.trial.currency,
            state=RunState.RUNNING.value,
            created_at=utc_now(),
        )
        with db.session() as session:
            session.add(row)
            self._security.audit.record(
                "training.search_started",
                "search",
                search_id,
                {
                    "model": base.model_id,
                    "most_trials": choices.most_trials,
                    "limit_seconds": plan.limit_seconds,
                    "settings": len(choices.ranges),
                },
                category=AuditCategory.JOB,
                result=AuditResult.STARTED,
                project_id=choices.launch.project_id,
                session=session,
            )
        self._log_line(
            search_id, Outcome.STARTED, f"Search for good settings of {base.model_name} started."
        )
        self.go_on(search_id)
        self._wake.set()
        return search_id

    # --- look at it ---------------------------------------------------------------------

    def row(self, search_id: str) -> SearchRow:
        with db.read_session() as session:
            row = session.get(SearchRow, search_id)
        if row is None:
            raise RunNotFoundError(
                "This search does not exist.",
                code="training.search_not_found",
                next_step="Go back to the list of runs.",
            )
        return row

    def of_line(self, line_id: str) -> list[SearchState]:
        query = sa.select(SearchRow.id).where(SearchRow.line_id == line_id)
        with db.read_session() as session:
            ids = list(session.scalars(query.order_by(SearchRow.id.desc())))
        return [self.state(search_id) for search_id in ids]

    def state(self, search_id: str) -> SearchState:
        row, trials = self.row(search_id), self._trials(search_id)
        if row.state == RunState.RUNNING:
            self._wake.set()  # Somebody is watching, so look at the trial now.
        groups = ranked(_tried(trials))
        best = groups[0][0] if groups else None
        by_id = {trial.run_id: trial for trial, _ in trials}
        return SearchState(
            row=row,
            trials=[self._now(trial, run) for trial, run in trials],
            used_seconds=self._all_used(trials),
            used_micros=self._all_paid(row, trials),
            spread=spread_of(_tried(trials), self._course(by_id[best.run_id])) if best else None,
            best_run_id=best.run_id if best else None,
            room_for_second_seed=best is not None
            and row.state == RunState.SUCCEEDED
            and self._has_room(row, trials, best.values),
        )

    def _trials(self, search_id: str) -> Trials:
        query = (
            sa.select(TrialRow, RunRow)
            .join(RunRow, RunRow.id == TrialRow.run_id)
            .where(TrialRow.search_id == search_id)
            .order_by(TrialRow.number)
        )
        with db.read_session() as session:
            return [(trial, run) for trial, run in session.execute(query)]

    def _now(self, trial: TrialRow, run: RunRow) -> TrialNow:
        if trial.ended:
            return TrialNow(
                trial,
                run,
                loss=trial.loss,
                best_step=trial.best_step,
                steps=trial.steps,
                total_steps=trial.total_steps,
                used_seconds=trial.used_seconds,
            )
        last = len(load_run_file(run.run_file).stages) - 1
        events = self._training.events(run.id)
        check = kept_check(events, last)
        steps, total = steps_of(events, last)
        return TrialNow(
            trial,
            run,
            loss=check.loss if check else None,
            best_step=check.step if check else None,
            steps=steps,
            total_steps=total,
            used_seconds=self._used(trial, run),
        )

    def _course(self, trial: TrialRow) -> Course:
        if trial.run_id in self._ended_courses:
            return self._ended_courses[trial.run_id]
        stages = load_run_file(self._training.run_file(trial.run_id)).stages
        found = course_of(self._training.events(trial.run_id), len(stages))
        if trial.ended:
            self._ended_courses[trial.run_id] = found
        return found

    def _all_used(self, trials: Trials) -> int:
        return sum(self._used(trial, run) for trial, run in trials)

    def _all_paid(self, row: SearchRow, trials: Trials) -> int | None:
        """Each trial at the price that it started with."""
        paid = 0
        for trial, run in trials:
            seconds, micros = run.planned_seconds, run.planned_micros
            if seconds is None or micros is None:  # It never came as far as a price.
                seconds, micros = row.planned_seconds, row.planned_micros
            used = self._used(trial, run)
            if not used or micros == 0:
                continue
            if not seconds or micros is None:
                return None
            paid += -(-micros * used // seconds)
        return paid

    def _used(self, trial: TrialRow, run: RunRow) -> int:
        """Working time. The worker counts it, and `compute` pays by the same clock."""
        if trial.ended:
            return trial.used_seconds
        seen = self._training.events(run.id)
        return max(run.settled_seconds, round(seen[-1].elapsed_s) if seen else 0)

    # --- one step further ---------------------------------------------------------------

    def go_on(self, search_id: str) -> None:
        """Looks at the trial that runs, and starts the next one when it is over. Calling it
        again changes nothing, so it also works after a restart of the engine."""
        with self._lock:
            row, trials = self.row(search_id), self._trials(search_id)
            if trials and not trials[-1][0].ended:
                if not self._look_at(row, trials):
                    return
                row, trials = self.row(search_id), self._trials(search_id)
            if row.state == RunState.RUNNING:
                self._next(row, trials)

    def _look_at(self, row: SearchRow, trials: Trials) -> bool:
        """True when the last trial is over."""
        trial, run = trials[-1]
        self._training.refresh(run.id)
        run = self._training.row(run.id)
        state = RunState(run.state)
        if state in ENDED:
            self._write_down(trial, run)
            self._delete_files(row.id)
            return True
        if row.state != RunState.RUNNING or trial.weak:
            return False
        if state is RunState.PAUSED:
            self._wait(
                row,
                SearchEnd.NO_MONEY if run.code == "budget" else SearchEnd.TRIAL_PAUSED,
                run.reason or f"Trial {trial.number} was paused.",
                run.next_step or "Resume the search. It goes on with this trial.",
            )
            return False
        others = [self._course(one) for one, _ in trials[:-1] if one.loss is not None]
        if state is RunState.RUNNING and is_weak(self._course(trial), others):
            self._training.cancel(run.id, by_search=True)
            with db.session() as session:
                session.execute(
                    sa.update(TrialRow).where(TrialRow.run_id == run.id).values(weak=True)
                )
        return False

    def _write_down(self, trial: TrialRow, run: RunRow) -> None:
        now = self._now(trial, run)
        # The settings of a run that failed are not good ones, unless only the time was up.
        in_time = run.code == "time_limit" and bool(run.result_files)
        loss = now.loss if run.state != RunState.FAILED or in_time else None
        with db.session() as session:
            session.execute(
                sa.update(TrialRow)
                .where(TrialRow.run_id == run.id)
                .values(
                    ended=True,
                    # It can have ended by itself before it saw that it should stop.
                    weak=trial.weak and run.state == RunState.CANCELLED,
                    loss=loss,
                    best_step=now.best_step if loss is not None else None,
                    steps=now.steps,
                    total_steps=now.total_steps,
                    used_seconds=now.used_seconds,
                )
            )

    def _delete_files(self, search_id: str) -> None:
        """Only the best trials keep their checkpoints. The events and the run file of the others
        stay, so that the table and the charts still work. Under a legal hold of the project every
        trial keeps its files, and the search goes on (ADM-10)."""
        if self.row(search_id).project_id in self._security.retention.held_projects():
            return
        trials = self._trials(search_id)
        order = [one.run_id for group in ranked(_tried(trials)) for one in group]
        keep = set(order[:KEPT])
        for trial, run in trials:
            if trial.ended and trial.has_files and run.id not in keep:
                self._training.delete_files(run.id)
                with db.session() as session:
                    session.execute(
                        sa.update(TrialRow).where(TrialRow.run_id == run.id).values(has_files=False)
                    )

    def _next(self, row: SearchRow, trials: Trials) -> None:
        failed = [run.state == RunState.FAILED for _, run in trials[-FAILURES:]]
        if len(failed) == FAILURES and all(failed) and not row.second_seed:
            self._end_with_failures(row, [run for _, run in trials[-FAILURES:]])
            return
        base = load_run_file(row.run_file)
        ranges = [SearchRange.model_validate(one) for one in row.ranges]
        done = len(trials)
        groups = ranked(_tried(trials))
        if row.second_seed and groups:
            values = groups[0][0].values
            seeds = {trial.seed for trial, _ in trials if trial.values == values}
            seed = max(seeds) + 1
        elif done >= row.most_trials:
            self._finish(row, SearchEnd.ALL_TRIALS, f"All {done} trials are done.")
            return
        else:
            found = next_values(done + 1, ranges, base, row.seed, [t.values for t, _ in trials])
            if found is None:
                text = "Every value in the chosen ranges was tried."
                self._finish(row, SearchEnd.NOTHING_NEW, text)
                return
            values, seed = found, base.seed
        if not self._has_room(row, trials, values):
            text = (
                "The rest of the budget is not enough for another trial."
                if done > 1
                else "The budget was enough for only one trial, so there is nothing to compare "
                "it with. A search needs a larger budget."
            )
            self._finish(row, SearchEnd.BUDGET, text)
            return
        self._begin(row, base, trials, values, seed)

    def _has_room(self, row: SearchRow, trials: Trials, values: Values) -> bool:
        """Whether one more trial with these settings fits into the rest of the budget."""
        measured = [
            Measured(
                epochs_of(load_run_file(run.run_file)),
                self._course(trial).share,
                trial.used_seconds,
            )
            for trial, run in trials
        ]
        spec = with_changes(load_run_file(row.run_file), values)
        needed = expected_seconds(epochs_of(spec), measured) or 1
        return row.limit_seconds - self._all_used(trials) >= needed

    def _begin(
        self,
        row: SearchRow,
        base: RunSpec,
        trials: Trials,
        values: Values,
        seed: int,
    ) -> None:
        number = len(trials) + 1
        name = f"{row.name[:80]}, trial {number}"
        spec = with_changes(base, changes_for(values, base) | {"name": name, "seed": seed})
        try:
            self._training.check_line(row.project_id, row.line_id)
            left = self._seconds_left(row, trials, spec)
        except Exception as error:
            problem = problem_of(error)
            if problem is None:
                raise
            is_money = isinstance(error, BudgetRefusedError)
            why = SearchEnd.NO_MONEY if is_money else SearchEnd.NOT_READY
            self._wait(row, why, problem.detail, problem.next_step)
            return
        if left <= 0:
            self._finish(row, SearchEnd.BUDGET, "The budget is used up.")
            return
        self._training.start_trial(
            spec,
            row,
            lambda run_id: TrialRow(
                run_id=run_id, search_id=row.id, number=number, values=values, seed=seed
            ),
            max_seconds=left,
        )
        if row.second_seed:
            self._change(row.id, second_seed=False)

    def _seconds_left(self, row: SearchRow, trials: Trials, spec: RunSpec) -> int:
        """For the next trial. The price is asked for again, because it can have changed since
        the plan, and because others spend from the budget of the project too."""
        estimate = self._training.planner.estimate(spec, row.target_id)
        cost, seconds = estimate.cost.high_micros, estimate.time.high_seconds
        amount = upper_amount(
            cost, estimate.cost.currency, self._training.planner.target(row.target_id)
        )
        decision = registry.get(Cost).check_budget(
            scope_of(row.project_id, row.line_id), amount, model=spec.base_model.id
        )
        if not decision.allowed:
            raise BudgetRefusedError(decision)
        left = row.limit_seconds - self._all_used(trials)
        if row.limit_micros is None:
            return left
        paid = self._all_paid(row, trials)
        if paid is None or cost is None or not seconds or estimate.cost.currency != row.currency:
            raise TrainingError(
                "Nobody knows any more what an hour on this computer costs, so the search cannot "
                "keep its limit of money.",
                code="training.search_price_unknown",
                next_step="Enter a price for this computer in its settings, then resume the "
                "search.",
            )
        if not cost:
            return left
        return min(left, (row.limit_micros - paid) * seconds // cost)

    # --- the end ------------------------------------------------------------------------

    def _change(self, search_id: str, **values: object) -> None:
        with db.session() as session:
            session.execute(sa.update(SearchRow).where(SearchRow.id == search_id).values(**values))

    def _wait(self, row: SearchRow, code: SearchEnd, reason: str, next_step: str) -> None:
        self._set(row, RunState.PAUSED, code, reason, next_step, "training.search_paused")

    def _end_with_failures(self, row: SearchRow, runs: Sequence[RunRow]) -> None:
        cause = common_cause(
            [(RunState(run.state), run.code, run.reason, run.next_step) for run in runs]
        )
        last = runs[-1]
        reason = last.reason or "The reason is not known."
        reason = (
            f"The last {FAILURES} trials failed for the same reason. {reason}"
            if cause
            else f"The last {FAILURES} trials failed. The last reason was: {reason}"
        )
        self._end(
            row,
            RunState.FAILED,
            SearchEnd.ONLY_FAILURES,
            reason,
            last.next_step or "Open a failed trial and look at its log.",
        )

    def _finish(self, row: SearchRow, code: SearchEnd, reason: str) -> None:
        self._end(row, RunState.SUCCEEDED, code, reason, None)

    def _end(
        self, row: SearchRow, state: RunState, code: SearchEnd, reason: str, next_step: str | None
    ) -> None:
        self._set(row, state, code, reason, next_step, "training.search_ended")
        groups = ranked(_tried(self._trials(row.id)))
        outcome = {
            RunState.SUCCEEDED: Outcome.SUCCEEDED,
            RunState.FAILED: Outcome.FAILED,
            RunState.CANCELLED: Outcome.CANCELLED,
        }[state]
        best = f" The lowest validation loss is {groups[0][0].loss:.4f}." if groups else ""
        self._log_line(
            row.id,
            outcome,
            f"Search for good settings of {row.model_name} ended.{best}",
            reason=None if state is RunState.SUCCEEDED else reason,
        )

    def _set(
        self,
        row: SearchRow,
        state: RunState,
        code: SearchEnd,
        reason: str,
        next_step: str | None,
        action: str,
    ) -> None:
        results = {
            RunState.FAILED: AuditResult.FAILED,
            RunState.CANCELLED: AuditResult.CANCELLED,
        }
        with db.session() as session:
            session.execute(
                sa.update(SearchRow)
                .where(SearchRow.id == row.id)
                .values(
                    state=state.value,
                    code=code.value,
                    reason=reason,
                    next_step=next_step,
                    second_seed=False,
                    ended_at=utc_now() if state in ENDED else None,
                )
            )
            self._security.audit.record(
                action,
                "search",
                row.id,
                {"code": code.value},
                category=AuditCategory.JOB,
                result=results.get(state, AuditResult.SUCCEEDED),
                project_id=row.project_id,
                session=session,
            )

    # --- steer --------------------------------------------------------------------------

    def pause(self, search_id: str) -> None:
        """The trial that runs is saved, and no other one starts."""
        with self._lock:
            row = self._need(search_id, "paused", {RunState.RUNNING})
            # First the search, so that a trial that ends now does not start the next one.
            self._set(
                row,
                RunState.PAUSED,
                SearchEnd.TRIAL_PAUSED,
                "You paused this search.",
                "Resume it to go on where it stopped.",
                "training.search_paused",
            )
            trials = self._trials(search_id)
            if not trials or trials[-1][0].ended:
                return
            run = self._training.get_run(trials[-1][1].id)
            if run.state is RunState.RUNNING:
                self._training.pause(run.id, by_search=True)
            elif run.state is RunState.QUEUED:
                # A run that waits would start by itself. It has done nothing yet, so the
                # search tries the same settings again later.
                self._training.cancel(run.id, by_search=True)
                if not self._training.events(run.id):
                    self._training.forget(run.id)

    def resume(self, search_id: str) -> None:
        with self._lock:
            row = self._need(search_id, "resumed", {RunState.PAUSED})
            self._training.check_line(row.project_id, row.line_id)
            trials = self._trials(search_id)
            if trials and not trials[-1][0].ended:
                run = self._training.get_run(trials[-1][1].id)
                if run.state is RunState.PAUSED:
                    self._training.resume(run.id, by_search=True)
            with db.session() as session:
                session.execute(
                    sa.update(SearchRow)
                    .where(SearchRow.id == search_id)
                    .values(state=RunState.RUNNING.value, code=None, reason=None, next_step=None)
                )
                self._security.audit.record(
                    "training.search_resumed",
                    "search",
                    search_id,
                    {},
                    category=AuditCategory.JOB,
                    project_id=row.project_id,
                    session=session,
                )
        self._wake.set()

    def cancel(self, search_id: str) -> None:
        """Stops for good. The best trials so far keep their files."""
        with self._lock:
            row = self._need(search_id, "cancelled", {RunState.RUNNING, RunState.PAUSED})
            self._end(row, RunState.CANCELLED, SearchEnd.CANCELLED, "You ended this search.", None)
            trials = self._trials(search_id)
            if trials and not trials[-1][0].ended:
                run = self._training.get_run(trials[-1][1].id)
                if run.state not in ENDED:
                    self._training.cancel(run.id, by_search=True)
        self._wake.set()

    def try_second_seed(self, search_id: str) -> None:
        """One more trial with the best settings, inside the same budget."""
        with self._lock:
            row = self._need(search_id, "extended", {RunState.SUCCEEDED})
            now = self.state(search_id)
            if now.best_run_id is None:
                raise RunStateError("No trial of this search has a result.")
            if not now.room_for_second_seed:
                raise TrainingError(
                    "The rest of the budget of this search is not enough for another trial.",
                    code="training.search_budget_used",
                    status=409,
                    next_step="Open the launch screen with the best settings, change the seed, "
                    "and start a run of its own.",
                )
            with db.session() as session:
                session.execute(
                    sa.update(SearchRow)
                    .where(SearchRow.id == search_id)
                    .values(
                        state=RunState.RUNNING.value,
                        second_seed=True,
                        most_trials=len(now.trials) + 1,
                        code=None,
                        reason=None,
                        ended_at=None,
                    )
                )
                self._security.audit.record(
                    "training.search_second_seed",
                    "search",
                    search_id,
                    {},
                    category=AuditCategory.JOB,
                    result=AuditResult.STARTED,
                    project_id=row.project_id,
                    session=session,
                )
            self.go_on(search_id)
        self._wake.set()

    def _need(self, search_id: str, verb: str, states: set[RunState]) -> SearchRow:
        row = self.row(search_id)
        if RunState(row.state) not in states:
            raise RunStateError(f"This search is {row.state}, so it cannot be {verb}.")
        return row

    # --- look after them ----------------------------------------------------------------

    def watch(self) -> None:
        self._closing.clear()
        self._thread = threading.Thread(target=self._watch, name="training-search", daemon=True)
        self._thread.start()

    def stop_watching(self) -> None:
        self._closing.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join()

    def _watch(self) -> None:
        while not self._closing.is_set():
            self._wake.clear()
            try:
                is_open = self.look_after()
            except Exception:
                log.exception("the searches could not be looked at")
                is_open = True
            # Not more often than this, however many screens are open.
            self._closing.wait(LOOK_EVERY_S)
            if not is_open and not self._closing.is_set():
                self._wake.wait(RESTING_S)

    def look_after(self) -> bool:
        """Goes on with every open search. True when there is one."""
        unfinished = (
            sa.select(TrialRow.search_id)
            .join(RunRow, RunRow.id == TrialRow.run_id)
            .where(TrialRow.ended.is_(False), RunRow.state != RunState.PAUSED.value)
        )
        query = sa.select(SearchRow.id).where(
            sa.or_(SearchRow.state == RunState.RUNNING.value, SearchRow.id.in_(unfinished))
        )
        with db.read_session() as session:
            ids = list(session.scalars(query))
        for search_id in ids:
            try:
                self.go_on(search_id)
            except Exception:
                log.exception("the search %s could not go on", search_id)
        return bool(ids)

    # --- small helpers ------------------------------------------------------------------

    @property
    def _security(self) -> Security:
        return registry.get(Security)

    def _log_line(
        self, search_id: str, outcome: Outcome, summary: str, *, reason: str | None = None
    ) -> None:
        row = self.row(search_id)
        registry.get(Projects).log(
            row.line_id,
            LineEvent(
                stage=LineStage.TRAIN,
                summary=summary,
                trigger=Trigger(kind=TriggerKind.USER, name="Local user"),
                outcome=outcome,
                run_id=search_id,
                result_path=f"/training/searches/{search_id}",
                reason=reason,
            ),
        )


def _tried(trials: Trials) -> list[Tried]:
    return [
        Tried(trial.run_id, trial.values, trial.loss)
        for trial, _ in trials
        if trial.loss is not None
    ]


def _digest(spec: RunSpec, choices: SearchChoices) -> str:
    about = choices.model_dump(mode="json", exclude={"launch"}) | {"run_file": spec.digest}
    text = json.dumps(about, sort_keys=True)
    return f"sha256:{hashlib.sha256(text.encode()).hexdigest()}"


def _wrong_ranges(spec: RunSpec, ranges: Sequence[SearchRange]) -> list[PlanProblem]:
    """Nobody confirms each trial, so the ranges stay where a value needs no confirmation."""
    problems = []
    known = searchable(spec)
    for one in ranges:
        if one.field not in known:
            problems.append(
                PlanProblem(
                    code="training.search_unknown_setting",
                    detail=f"A search cannot change `{one.field}`.",
                    next_step=f"Choose from: {', '.join(known)}.",
                )
            )
            continue
        if one.field == "adapter.rank" and spec.start_from is not None:
            problems.append(
                PlanProblem(
                    code="training.adapter_keeps_its_shape",
                    detail="These runs go on from an adapter, so its rank cannot change.",
                    next_step="Leave the rank out of the search.",
                )
            )
            continue
        for value in (one.low, one.high):
            whole = round(value) if one.field == "adapter.rank" else value
            try:
                found = unusual(with_changes(spec, {one.field: whole}), only=[one.field])
            except RunFileError as error:
                problems.append(
                    PlanProblem(
                        code="training.search_impossible_value",
                        detail=error.detail,
                        next_step="Choose another range.",
                    )
                )
                continue
            problems += _outside(found)
    return problems


def _outside(values: Sequence[UnusualSetting]) -> list[PlanProblem]:
    return [
        PlanProblem(
            code="training.search_outside_the_safe_range",
            detail=f"{one.value:g} is outside the safe range of `{one.field}`, which is "
            f"{one.safe_low:g} to {one.safe_high:g}. {one.why}",
            next_step="Choose a value inside the safe range.",
        )
        for one in values
    ]


def _with_values(choices: SearchChoices, spec: RunSpec) -> LaunchChoices:
    """The launch choices with the settings of this run file, for the estimate."""
    launch = choices.launch
    return launch.model_copy(
        update={
            "stages": tuple(
                stage.model_copy(update={"settings": made.settings})
                for stage, made in zip(launch.stages, spec.stages, strict=True)
            ),
            "adapter": spec.adapter,
        }
    )


def _too_small(limit: int, seconds: int) -> PlanProblem:
    def text(value: int) -> str:
        if value < 3600:
            return f"{max(1, round(value / 60))} minutes"
        return f"{value / 3600:.1f} hours"

    return PlanProblem(
        code="training.search_too_small",
        detail=f"One trial can take {text(seconds)}, and the limit is {text(limit)}. That is "
        "enough for only one trial, and a search with one trial makes no sense.",
        next_step=f"Raise the limit to at least {text(2 * seconds)}, or start a single run.",
    )
