"""Tests a model line against new base models: starts, follows, decides, and does it again on a
schedule. Nothing here switches or releases a version."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta

from nx_engine.contracts.catalogue import ModelEntry, RunsHere
from nx_engine.contracts.projects import (
    LineAction,
    LineBlocker,
    LineEvent,
    LineHolding,
    Outcome,
    Projects,
    ProjectsError,
    Stage,
    StageStatus,
    Trigger,
    TriggerKind,
)
from nx_engine.contracts.security import AuditCategory, AuditResult, Security
from nx_engine.core.ids import new_id
from nx_engine.core.types import Money
from nx_engine.modules.catalogue.store import OpenSession

from . import store
from .decide import decide, is_good
from .plan import Models, Neighbours, Planner, RetestNotFoundError, RetestNotPossibleError, Subject
from .records import (
    Retest,
    RetestCost,
    RetestEvery,
    RetestModel,
    RetestOutcome,
    RetestSchedule,
    RetestState,
    RetestStep,
    RetestTrigger,
)
from .steps import MORE_THAN_SEEN, Steps, reason_of

log = logging.getLogger(__name__)

TOPIC = "catalogue.retest"
"""A test of new base models changed. Data: `retest_id`, `line_id`, `project_id`, `state`."""

MOST_MODELS = 5
"""In one test (proposed)."""

FOUND_ALONE = 3
"""So many models a schedule takes at most (proposed)."""

PERIODS = {RetestEvery.MONTH: timedelta(days=30), RetestEvery.QUARTER: timedelta(days=91)}

BUSY_AGAIN = timedelta(days=1)
"""When a test of the line is still open on the day of the schedule (proposed)."""

_ENDS = {
    RetestState.SUCCEEDED: (AuditResult.SUCCEEDED, Outcome.SUCCEEDED),
    RetestState.FAILED: (AuditResult.FAILED, Outcome.FAILED),
    RetestState.CANCELLED: (AuditResult.CANCELLED, Outcome.CANCELLED),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class Plan:
    subject: Subject
    models: list[RetestModel]
    cost: RetestCost

    @property
    def can_say_something(self) -> bool:
        """At least one model can be tested, or a candidate of it can."""
        return any(one.step is not RetestStep.DONE for one in self.models)


class Retests:
    """Also the `LineParticipant` of the catalogue."""

    module = "catalogue"
    stages: Sequence[Stage] = ()

    def __init__(
        self,
        *,
        models: Models,
        others: Neighbours,
        session: OpenSession,
        read_session: OpenSession,
        security: Security,
        projects: Projects,
        publish: Callable[[str, Mapping[str, object]], None],
        clock: Callable[[], datetime],
        as_the_app: Callable[[], AbstractContextManager[object]] = nullcontext,
    ) -> None:
        self.planner = Planner(models, others)
        self._models = models
        self._others = others
        self._steps = Steps(self.planner, models, others, clock, self._trained_before)
        self._session = session
        self._read = read_session
        self._security = security
        self._projects = projects
        self._publish = publish
        self._now = clock
        self._as_the_app = as_the_app
        self._lock = threading.RLock()
        self.wake: Callable[[], None] = lambda: None
        """Look now, and not at the next tick."""

    # --- reading -------------------------------------------------------------------

    def get(self, test_id: str) -> Retest:
        with self._read() as session:
            found = store.one(session, test_id)
        if found is None:
            raise RetestNotFoundError
        return found

    def of_line(self, line_id: str) -> list[Retest]:
        with self._read() as session:
            return store.of_line(session, line_id)

    def schedule(self, line_id: str) -> RetestSchedule:
        with self._read() as session:
            return store.schedule(session, line_id)

    def open_of(self, line_id: str) -> Retest | None:
        return next((test for test in self.of_line(line_id) if test.state.is_open), None)

    # --- what a person asks for ------------------------------------------------------

    def plan(self, line_id: str, model_ids: Sequence[str], *, tune: bool) -> Plan:
        wanted = list(dict.fromkeys(model_ids))
        if not wanted:
            raise RetestNotPossibleError(
                "No model is chosen.", next_step="Choose at least one new model."
            )
        if len(wanted) > MOST_MODELS:
            raise RetestNotPossibleError(
                f"A test can have {MOST_MODELS} new models at most.",
                next_step="Choose fewer models. You can test the others afterwards.",
            )
        subject = self.planner.subject(line_id)
        models = [self.planner.prepare(subject, one, tune=tune) for one in wanted]
        return Plan(subject=subject, models=models, cost=self.planner.cost(subject, models))

    def start(
        self, line_id: str, model_ids: Sequence[str], *, tune: bool, seen: Money | None
    ) -> Retest:
        """`seen` is the highest cost that the person saw, or None when it was not known."""
        self._projects.require_writable(line_id)
        with self._lock:
            before = self.open_of(line_id)
            if before is not None:
                raise RetestNotPossibleError(
                    "A test of this model line is already open.",
                    next_step="Wait until it has ended, or cancel it.",
                )
            plan = self.plan(line_id, model_ids, tune=tune)
            _refuse_nothing(plan)
            _refuse_dearer(plan.cost, seen)
            test = self._new(plan, tune, RetestTrigger.PERSON, RetestState.RUNNING)
            self._begin(test)
        self.wake()
        return test

    def say_yes(self, test_id: str, *, seen: Money | None) -> Retest:
        """A person lets a test start that the schedule asked for."""
        with self._lock:
            asked = self.get(test_id)
            if asked.state is not RetestState.ASKS:
                raise RetestNotPossibleError(
                    "This test does not wait for an answer any more.",
                    next_step="Open the model line to see it.",
                )
            self._projects.require_writable(asked.line_id)
            chosen = [one.model_id for one in asked.models]
            plan = self.plan(asked.line_id, chosen, tune=asked.tune)
            _refuse_nothing(plan)
            _refuse_dearer(plan.cost, seen)
            new = self._new(plan, asked.tune, asked.trigger, RetestState.RUNNING)
            test = new.model_copy(update={"id": asked.id, "created_at": asked.created_at})
            self._begin(test)
        self.wake()
        return test

    def cancel(self, test_id: str) -> Retest:
        with self._lock:
            test = self.get(test_id)
            if not test.state.is_open:
                return test
            for model in test.models:
                if model.step is not RetestStep.DONE:
                    self._steps.cancel(model)
            headline = (
                "Somebody decided not to start this test."
                if test.state is RetestState.ASKS
                else "Somebody stopped this test."
            )
            return self._end(test, RetestState.CANCELLED, {"headline": headline})

    def set_schedule(self, line_id: str, wanted: RetestSchedule) -> RetestSchedule:
        line = self._projects.require_writable(line_id)
        if wanted.starts_alone and wanted.most_cost is None:
            raise RetestNotPossibleError(
                "A test that starts alone needs a limit for its cost.",
                next_step="Enter the most that one test may cost.",
            )
        next_at = None if wanted.every is None else self._now() + PERIODS[wanted.every]
        kept = wanted.model_copy(update={"next_at": next_at, "note": ""})
        with self._session() as session:
            store.save_schedule(session, line_id, line.project_id, kept)
            self._security.audit.record(
                "catalogue.retest_schedule_changed",
                "model_line",
                line_id,
                {
                    "every": wanted.every.value if wanted.every else "never",
                    "starts_alone": wanted.starts_alone,
                    "tune": wanted.tune,
                    "most_cost_micros": wanted.most_cost.amount_micros
                    if wanted.most_cost
                    else None,
                },
                category=AuditCategory.POLICY_CHANGE,
                project_id=line.project_id,
                session=session,
            )
        return kept

    # --- the clockwork -----------------------------------------------------------------

    def tick(self) -> None:
        """Does what can be done now. It never waits for a download, a test or a training."""
        with self._lock, self._as_the_app(), self._security.identity.whole_server():
            now = self._now()
            with self._read() as session:
                due = store.due(session, now)
                tests = store.in_states(session, (RetestState.RUNNING, RetestState.WAITING))
            for line_id, schedule in due:
                try:
                    self._look(line_id, schedule)
                except Exception:
                    log.exception("The schedule of a model line could not be followed")
            for test in tests:
                try:
                    self._go_on(test)
                except Exception as error:
                    self._end(test, RetestState.FAILED, {"headline": reason_of(error)})

    def _go_on(self, test: Retest) -> None:
        live = self._others.registry().live(test.line_id)
        if live is None or live.id != test.live_version_id:
            self._end(
                test,
                RetestState.FAILED,
                {
                    "headline": f"{test.live_version_name} is not live any more, so there is "
                    "nothing to compare.",
                    "next_step": "Start a new test against the version that is live now.",
                },
            )
            return
        chosen = self._others.evaluation().get_test_set(
            test.test_set_id, version=test.test_set_version
        )
        line = Subject(live=live, test_set=chosen)
        while (at := _next(test)) is not None:
            taken = self._steps.take(test, line, test.models[at])
            models = [*test.models[:at], taken.model, *test.models[at + 1 :]]
            state = RetestState.WAITING if taken.waits else RetestState.RUNNING
            changed = test.model_copy(
                update={"models": _spared(models), "state": state, "says": taken.says}
            )
            if changed != test:
                with self._session() as session:
                    store.save(session, changed)
                self._tell(changed)
            test = changed
            if taken.says:
                return
        self._decide(test)

    def _trained_before(self, test: Retest) -> set[str]:
        return {
            model.training_run_id
            for other in self.of_line(test.line_id)
            if other.id != test.id
            for model in other.models
            if model.training_run_id is not None
        }

    def _decide(self, test: Retest) -> None:
        verdict = decide(test.models, test.live_version_name)
        found: dict[str, object] = {
            "outcome": verdict.outcome,
            "headline": verdict.headline,
            "detail": verdict.detail,
            "next_step": verdict.next_step,
            "best_model_id": verdict.best.model_id if verdict.best else None,
        }
        if verdict.outcome is RetestOutcome.STOP_TUNING:
            found["fit_verdict_id"] = self._ask_fit(test.line_id, verdict.headline)
        state = RetestState.SUCCEEDED if verdict.outcome else RetestState.FAILED
        self._end(test, state, found)

    def _ask_fit(self, line_id: str, because: str) -> str | None:
        """Tuning is not needed any more, so the fit check has to say so too (FIT-8). Its contract
        has no such call yet: see docs/decisions/E12.6.md."""
        check_again = getattr(self._others.fit(), "check_again", None)
        if check_again is None:
            return None
        try:
            verdict = check_again(line_id, because=because)
        except Exception:
            log.exception("The fit check could not look at a model line again")
            return None
        found = getattr(verdict, "id", None)
        return found if isinstance(found, str) else None

    # --- the schedule --------------------------------------------------------------------

    def _look(self, line_id: str, schedule: RetestSchedule) -> None:
        """It is the day. Look for models that nobody tested yet."""
        if schedule.every is None:
            return
        note, wait = "", PERIODS[schedule.every]
        try:
            line = self._projects.require_writable(line_id)
        except ProjectsError:
            return  # An archived line keeps its schedule, for the day when it comes back.
        try:
            if self.open_of(line_id) is not None:
                note, wait = (
                    "A test was still open, so the app looks again a day later.",
                    BUSY_AGAIN,
                )
            else:
                note = self._found(line_id, schedule)
        except Exception as error:
            note = reason_of(error)
        kept = schedule.model_copy(update={"next_at": self._now() + wait, "note": note})
        with self._session() as session:
            store.save_schedule(session, line_id, line.project_id, kept)

    def _found(self, line_id: str, schedule: RetestSchedule) -> str:
        chosen = self._new_models(line_id)
        if not chosen:
            return "There was no new model that runs on this computer."
        plan = self.plan(line_id, chosen, tune=schedule.tune)
        alone = (
            schedule.starts_alone
            and plan.can_say_something
            and _is_within(plan.cost, schedule.most_cost)
        )
        state = RetestState.RUNNING if alone else RetestState.ASKS
        self._begin(self._new(plan, schedule.tune, RetestTrigger.SCHEDULE, state))
        if alone:
            return f"The app started a test with {len(chosen)} new models."
        return f"The app found {len(chosen)} new models and asks before it tests them."

    def _new_models(self, line_id: str) -> list[str]:
        """Not tested against this live version yet, able to run here, and close in size to the
        base model of today."""
        subject = self.planner.subject(line_id)
        seen = {
            model.model_id
            for test in self.of_line(line_id)
            if test.live_version_id == subject.live.id
            for model in test.models
            if model.untuned or model.tuned or test.state is RetestState.CANCELLED
        }
        offered, _ = self.planner.offered(subject)
        fresh = [
            entry
            for entry in offered
            if entry.id not in seen
            and self._models.runs_here(entry.id).result in (RunsHere.YES, RunsHere.PERHAPS)
        ]
        size = self.planner.size_of(subject.base_id)
        return [entry.id for entry in sorted(fresh, key=lambda one: _far(one, size))][:FOUND_ALONE]

    # --- keeping ---------------------------------------------------------------------------

    def _new(self, plan: Plan, tune: bool, trigger: RetestTrigger, state: RetestState) -> Retest:
        live, test_set = plan.subject.live, plan.subject.test_set
        by = self._security.identity.current().name
        return Retest(
            id=new_id(),
            project_id=live.project_id,
            line_id=live.line_id,
            trigger=trigger,
            started_by=by,
            state=state,
            tune=tune,
            live_version_id=live.id,
            live_version_name=live.name,
            live_model_name=self.planner.name_of(plan.subject.base_id),
            test_set_id=test_set.id,
            test_set_name=test_set.name,
            test_set_version=test_set.version,
            models=plan.models,
            cost=plan.cost,
            created_at=self._now(),
        )

    def _begin(self, test: Retest) -> None:
        asks = test.state is RetestState.ASKS
        with self._session() as session:
            store.save(session, test)
            self._security.audit.record(
                "catalogue.retest_proposed" if asks else "catalogue.retest_started",
                "model_line",
                test.line_id,
                {
                    "retest_id": test.id,
                    "live_version_id": test.live_version_id,
                    "test_set_id": test.test_set_id,
                    "test_set_version": test.test_set_version,
                    "models": len(test.models),
                    "tune": test.tune,
                    "most_cost_micros": test.cost.high.amount_micros if test.cost.high else None,
                },
                category=AuditCategory.TEST,
                result=AuditResult.SUCCEEDED if asks else AuditResult.STARTED,
                project_id=test.project_id,
                session=session,
            )
        if not asks:
            names = ", ".join(one.model_name for one in test.models)
            self._log(test, Outcome.STARTED, f"Test of new base models: {names}")
        self._tell(test)

    def _end(self, test: Retest, state: RetestState, found: Mapping[str, object]) -> Retest:
        result, outcome = _ENDS[state]
        was_asked = test.state is RetestState.ASKS
        ended = test.model_copy(
            update={**found, "state": state, "says": "", "ended_at": self._now()}
        )
        with self._session() as session:
            store.save(session, ended)
            self._security.audit.record(
                "catalogue.retest_ended",
                "model_line",
                test.line_id,
                {
                    "retest_id": test.id,
                    "outcome": ended.outcome.value if ended.outcome else None,
                    "best_model_id": ended.best_model_id,
                },
                category=AuditCategory.TEST,
                result=result,
                project_id=test.project_id,
                session=session,
            )
        if not was_asked:
            reason = None if state is RetestState.SUCCEEDED else ended.headline
            self._log(ended, outcome, f"Test of new base models: {ended.headline}", reason)
        self._tell(ended)
        return ended

    def _log(self, test: Retest, outcome: Outcome, summary: str, reason: str | None = None) -> None:
        kind = TriggerKind.SCHEDULE if test.trigger is RetestTrigger.SCHEDULE else TriggerKind.USER
        name = "Schedule" if kind is TriggerKind.SCHEDULE else test.started_by
        try:
            self._projects.log(
                test.line_id,
                LineEvent(
                    stage=Stage.EVALUATE,
                    summary=summary,
                    trigger=Trigger(kind=kind, name=name),
                    outcome=outcome,
                    run_id=test.id,
                    result_path=f"/catalogue/retests/{test.line_id}",
                    reason=reason,
                ),
            )
        except ProjectsError:
            log.warning("The run log of a model line did not take an entry", exc_info=True)

    def _tell(self, test: Retest) -> None:
        self._publish(
            TOPIC,
            {
                "retest_id": test.id,
                "line_id": test.line_id,
                "project_id": test.project_id,
                "state": test.state.value,
            },
        )

    # --- when a model line goes -----------------------------------------------------------

    def stage_status(self, line_id: str, stage: Stage) -> StageStatus:
        raise ValueError(f"The catalogue owns no stage, and so not {stage.value}")

    def blockers(self, line_id: str, action: LineAction) -> Sequence[LineBlocker]:
        test = self.open_of(line_id)
        if test is None or test.state is RetestState.ASKS:
            return ()
        return (
            LineBlocker(
                reason="A test of new base models is running.",
                next_step="Wait until it has ended, or cancel it in the catalogue.",
            ),
        )

    def holdings(self, line_id: str) -> Sequence[LineHolding]:
        count = len(self.of_line(line_id))
        return (LineHolding(kind="tests of new base models", count=count),) if count else ()

    def delete_line(self, line_id: str) -> None:
        with self._lock, self._session() as session:
            store.delete_line(session, line_id)


def _next(test: Retest) -> int | None:
    """All models are tested without tuning first. A training is dear, and is not needed when one
    of them is good enough as it is."""
    first = (RetestStep.LOADING, RetestStep.UNTUNED)
    for steps in (first, (RetestStep.TRAINING, RetestStep.TUNED)):
        for at, model in enumerate(test.models):
            if model.step in steps:
                return at
    return None


def _spared(models: list[RetestModel]) -> list[RetestModel]:
    good = next((one for one in models if one.untuned and is_good(one.untuned)), None)
    if good is None:
        return models
    reason = f"{good.model_name} is good enough without tuning, so nothing was trained."
    return [
        one.model_copy(update={"step": RetestStep.DONE, "not_tuned": one.not_tuned or reason})
        if one.step is RetestStep.TRAINING and one.training_run_id is None
        else one
        for one in models
    ]


def _refuse_nothing(plan: Plan) -> None:
    if plan.can_say_something:
        return
    reasons = dict.fromkeys(one.not_tested or "" for one in plan.models)
    raise RetestNotPossibleError(
        f"None of these models can be tested now. {' '.join(reasons)}".strip(),
        next_step="Change what stands in the way, or choose other models.",
    )


def _refuse_dearer(now: RetestCost, seen: Money | None) -> None:
    """The plan is made again at the start, and may differ from the one on the screen."""
    if seen is None or _is_within(now, seen, MORE_THAN_SEEN):
        return
    raise RetestNotPossibleError(
        "The cost of this test is not the one that you saw any more.",
        next_step="Look at the new estimate, then start the test.",
        code="catalogue.retest_cost_changed",
    )


def _is_within(cost: RetestCost, limit: Money | None, share: float = 1.0) -> bool:
    if limit is None or cost.high is None or not cost.is_complete:
        return False
    if cost.high.amount_micros == 0:
        return True
    return (
        cost.high.currency == limit.currency
        and cost.high.amount_micros <= limit.amount_micros * share
    )


def _far(entry: ModelEntry, size: int | None) -> tuple[float, str]:
    """How many times larger or smaller it is. Unknown sizes come last."""
    mine = entry.parameters.value
    if not mine or not size:
        return float("inf"), entry.id
    return max(mine / size, size / mine), entry.id
