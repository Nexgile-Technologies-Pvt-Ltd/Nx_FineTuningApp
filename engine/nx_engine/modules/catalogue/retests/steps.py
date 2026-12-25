"""Takes one new model one step further. What is going on elsewhere, such as a download, a test run
or a training, is remembered by its ID, so a restart of the app starts nothing twice."""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime, timedelta

from nx_engine.contracts.catalogue import ModelNotOnThisComputerError, Purpose
from nx_engine.contracts.evaluation import (
    Assessment,
    BlindLimitReachedError,
    EvaluationRun,
    GateResult,
    Subject,
)
from nx_engine.contracts.evaluation import RunState as TestState
from nx_engine.contracts.training import RunSpec, RunState
from nx_engine.core.jobs import JobState
from nx_engine.core.types import Money

from .decide import is_worth_a_look, numbers
from .plan import Models, Neighbours, Planner
from .plan import Subject as LineNow
from .records import Retest, RetestModel, RetestStep
from .same_training import NotRepeatableError

log = logging.getLogger(__name__)

REGISTERED_WITHIN = timedelta(minutes=10)
"""So long a version may take to appear after its training."""

MORE_THAN_SEEN = 1.10
"""A training may cost a little more than the estimate that a person saw (proposed)."""


@dataclass(frozen=True, slots=True)
class Taken:
    """The model after a step."""

    model: RetestModel
    says: str = ""
    """What goes on now. Empty: the next step can follow at once."""

    waits: bool = False
    """A person has to do something first."""


class Steps:
    def __init__(
        self,
        planner: Planner,
        models: Models,
        others: Neighbours,
        clock: Callable[[], datetime],
        trained_before: Callable[[Retest], Collection[str]],
    ) -> None:
        """`trained_before` names the trainings of the other tests of the same line."""
        self._planner = planner
        self._models = models
        self._others = others
        self._now = clock
        self._trained_before = trained_before

    def take(self, test: Retest, line: LineNow, model: RetestModel) -> Taken:
        try:
            match model.step:
                case RetestStep.LOADING:
                    return self._loading(test, line, model)
                case RetestStep.UNTUNED:
                    return self._untuned(test, model)
                case RetestStep.TRAINING:
                    return self._training(test, line, model)
                case RetestStep.TUNED:
                    return self._tuned(test, model)
                case RetestStep.DONE:
                    return Taken(model)
        except Exception as error:
            return self._stopped(model, reason_of(error))

    # --- the files ---------------------------------------------------------------

    def _loading(self, test: Retest, line: LineNow, model: RetestModel) -> Taken:
        allowed = self._models.preview_check(
            model.model_id, Purpose.BASE, project_id=test.project_id, line_id=test.line_id
        )
        if not allowed.allowed:  # The terms or a rule changed after the start.
            return self._stopped(model, allowed.reason)
        try:
            self._models.local_files(model.model_id)
        except ModelNotOnThisComputerError:
            return self._download(model)
        if test.tune and model.not_tuned is None:
            model = self._within_limits(model, self._planner.with_training(line, model))
        return Taken(_at(model, RetestStep.UNTUNED))

    def _download(self, model: RetestModel) -> Taken:
        if model.load_id is None:
            load = self._models.start_download(model.model_id)
            model = model.model_copy(update={"load_id": load.id})
        else:
            load = self._models.download(model.load_id)
        match load.state:
            case JobState.QUEUED | JobState.RUNNING:
                return Taken(model, f"{model.model_name} is being loaded.")
            case JobState.PAUSED:
                return Taken(model, f"The download of {model.model_name} is paused.", waits=True)
            case JobState.CANCELLED:
                return self._stopped(model, "Somebody cancelled its download.")
            case JobState.FAILED:
                problem = load.problem
                return self._stopped(model, problem.detail if problem else "Its download failed.")
        return Taken(model, f"The files of {model.model_name} are checked.")

    def _within_limits(self, before: RetestModel, after: RetestModel) -> RetestModel:
        """A person said yes to a cost. With the real tokenizer it can be higher."""
        seen = before.training.high if before.training else None
        now = after.training.high if after.training else None
        if after.not_tuned or seen is None or now is None or seen.currency != now.currency:
            return after
        if now.amount_micros <= seen.amount_micros * MORE_THAN_SEEN:
            return after
        reason = (
            f"Its training would cost up to {_words(now)}, and the estimate at the start was "
            f"{_words(seen)}. Start a new test to say yes to this."
        )
        return after.model_copy(update={"not_tuned": reason})

    # --- without tuning ------------------------------------------------------------

    def _untuned(self, test: Retest, model: RetestModel) -> Taken:
        if model.not_tested is not None:
            return Taken(_at(model, RetestStep.TRAINING))
        subject = Subject.stock_model(model.model_id, label=model.model_name)
        run, model = self._run(test, model, subject, "untuned", blind=False)
        if not run.is_finished:
            return _busy(run, model, model.model_name)
        model = model.model_copy(update={"open_run_id": None})
        if run.state is not TestState.SUCCEEDED:
            reason = run.failure_reason or "Its test was stopped."
            return Taken(_at(model.model_copy(update={"not_tested": reason}), RetestStep.TRAINING))
        found = numbers(run, self._others.evaluation().assess(run.id))
        model = model.model_copy(
            update={"untuned": found, "live_cost": _cost_of_live(run) or model.live_cost}
        )
        return Taken(_at(model, RetestStep.TRAINING))

    def _run(
        self, test: Retest, model: RetestModel, subject: Subject, what: str, *, blind: bool
    ) -> tuple[EvaluationRun, RetestModel]:
        evaluation = self._others.evaluation()
        if model.open_run_id is not None:
            return evaluation.get_run(model.open_run_id), model
        run = evaluation.run(
            test.test_set_id,
            subject,
            test_set_version=test.test_set_version,
            include_blind=blind,
            trigger="Test of new base models",
            idempotency_key=f"retest:{test.id}:{model.model_id}:{what}:"
            + ("blind" if blind else "open"),
        )
        return run, model.model_copy(update={"open_run_id": run.id})

    # --- the training ----------------------------------------------------------------

    def _training(self, test: Retest, line: LineNow, model: RetestModel) -> Taken:
        if not test.tune or model.not_tuned is not None:
            return Taken(_at(model, RetestStep.DONE))
        training = self._others.training()
        if model.training_run_id is None:
            _, spec = self._planner.spec(line, model.model_id)
            run_id = self._launched(test, spec)
            if run_id is None:
                run_id = training.launch(spec, project_id=test.project_id, line_id=test.line_id).id
            model = model.model_copy(update={"training_run_id": run_id})
        run = training.get_run(model.training_run_id or "")
        match run.state:
            case RunState.QUEUED:
                return Taken(model, f"The training on {model.model_name} waits for its turn.")
            case RunState.RUNNING:
                return Taken(model, f"A candidate is trained on {model.model_name}.")
            case RunState.PAUSED:
                reason = run.reason or f"The training on {model.model_name} is paused."
                return Taken(model, reason, waits=True)
            case RunState.CANCELLED:
                return self._stopped(model, "Somebody stopped its training.")
            case RunState.FAILED:
                return self._stopped(model, run.reason or "Its training failed.")
        version = self._others.registry().find_by_run(run.id)
        if version is None:
            if run.ended_at is None or self._now() - run.ended_at < REGISTERED_WITHIN:
                return Taken(model, "The result of the training is signed.")
            return self._stopped(model, "The training ended well, and no version was made from it.")
        name = {"version_id": version.id, "version_name": version.name}
        return Taken(_at(model.model_copy(update=name), RetestStep.TUNED))

    def _launched(self, test: Retest, spec: RunSpec) -> str | None:
        """The app stopped between the start of the training and the note about it."""
        others = self._trained_before(test)
        for run in self._others.training().list_runs(test.line_id):
            is_new = run.created_at >= test.created_at and run.id not in others
            if is_new and run.spec.digest == spec.digest:
                return run.id
        return None

    # --- the candidate -----------------------------------------------------------------

    def _tuned(self, test: Retest, model: RetestModel) -> Taken:
        subject = Subject.version(model.version_id or "", label=model.version_name or "")
        name = f"{model.version_name}, tuned on {model.model_name},"
        blind = model.tuned is not None
        try:
            run, model = self._run(test, model, subject, "tuned", blind=blind)
        except BlindLimitReachedError as error:
            if model.tuned is None:
                raise
            seen = model.tuned.model_copy(update={"why": f"{error.detail} {error.next_step}"})
            return Taken(_at(model.model_copy(update={"tuned": seen}), RetestStep.DONE))
        if not run.is_finished:
            return _busy(run, model, name)
        model = model.model_copy(update={"open_run_id": None})
        if run.state is not TestState.SUCCEEDED:
            if model.tuned is not None:
                return Taken(_at(model, RetestStep.DONE))
            return self._stopped(model, run.failure_reason or "The test of its candidate stopped.")
        found = numbers(run, self._gate_of(model.version_id or "", run))
        model = model.model_copy(
            update={"tuned": found, "live_cost": _cost_of_live(run) or model.live_cost}
        )
        if not found.saw_blind and is_worth_a_look(found):
            return Taken(model)
        return Taken(_at(model, RetestStep.DONE))

    def _gate_of(self, version_id: str, run: EvaluationRun) -> GateResult | Assessment:
        """`assess` judges every run as one of a model that nobody tuned, and so leaves out the
        hidden cases. The gate has them. It looks at another run when the test set has changed."""
        evaluation = self._others.evaluation()
        gate = evaluation.gate(version_id)
        return gate if gate.run_id == run.id else evaluation.assess(run.id)

    # --- the end ------------------------------------------------------------------------

    def _stopped(self, model: RetestModel, reason: str) -> Taken:
        """The step cannot be done. The other models go on."""
        model = model.model_copy(update={"open_run_id": None})
        no_test = {"not_tested": model.not_tested or reason}
        no_candidate = {"not_tuned": model.not_tuned or reason}
        match model.step:
            case RetestStep.LOADING:
                return Taken(_at(model.model_copy(update=no_test | no_candidate), RetestStep.DONE))
            case RetestStep.UNTUNED:
                return Taken(_at(model.model_copy(update=no_test), RetestStep.TRAINING))
        return Taken(_at(model.model_copy(update=no_candidate), RetestStep.DONE))

    def cancel(self, model: RetestModel) -> None:
        """Stop what this test started. What has ended by itself stays as it is."""
        for stop in (
            lambda: model.load_id and self._models.cancel_download(model.load_id),
            lambda: model.open_run_id and self._others.evaluation().cancel_run(model.open_run_id),
            lambda: model.training_run_id and self._others.training().cancel(model.training_run_id),
        ):
            try:
                stop()
            except Exception as error:
                log.info("A part of a cancelled test had already ended: %s", type(error).__name__)


def reason_of(error: Exception) -> str:
    if isinstance(error, NotRepeatableError):
        return str(error)
    detail = getattr(error, "detail", None)
    if isinstance(detail, str) and detail:
        return f"{detail} {getattr(error, 'next_step', '') or ''}".strip()
    log.exception("A step in the test of a new model failed", exc_info=error)
    return "The app had an error here. The log of the engine has more."


def _at(model: RetestModel, step: RetestStep) -> RetestModel:
    return model.model_copy(update={"step": step})


def _busy(run: EvaluationRun, model: RetestModel, name: str) -> Taken:
    if run.state is TestState.PAUSED:
        return Taken(model, f"The test of {name} is paused.".replace(", is", " is"), waits=True)
    done = f" {run.cases_done:,} of {run.cases_total:,} cases are done." if run.cases_done else ""
    return Taken(model, f"{name} is tested.{done}")


def _cost_of_live(run: EvaluationRun) -> Money | None:
    live = run.against_live
    spent = live.performance if live and live.available else None
    if spent is None or spent.cost_per_1000_cases_micros is None or spent.currency is None:
        return None
    return Money(amount_micros=spent.cost_per_1000_cases_micros, currency=spent.currency)


def _words(money: Money) -> str:
    return f"{money.amount_micros / 1_000_000:,.2f} {money.currency}"
