"""What `distill` does: check a distillation, start it, and take it from one step to the next."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from contextlib import suppress
from dataclasses import replace
from datetime import date
from typing import Any

import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.cost import Budget, BudgetPeriod, BudgetScope, Cost
from nx_engine.contracts.datasets import Datasets
from nx_engine.contracts.distill import (
    DISTIL_CHANGED,
    BudgetChoice,
    Distill,
    DistillError,
    DistilOverride,
    DistilRun,
    DistilRunNotFoundError,
    DistilSpec,
    DistilState,
    DistilStep,
    DistilTestOutcome,
    ForgottenTexts,
    load_distil_file,
)
from nx_engine.contracts.evaluation import Evaluation, EvaluationError
from nx_engine.contracts.fit import Fit, OverrideReason
from nx_engine.contracts.llm import Llm
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.projects import (
    LineEvent,
    Outcome,
    Projects,
    Stage,
    Trigger,
    TriggerKind,
)
from nx_engine.contracts.registry import Gates, Registry, RegistryError
from nx_engine.contracts.security import LOCAL_USER, Actor, AuditCategory, AuditResult, Security
from nx_engine.contracts.training import Training, TrainingError
from nx_engine.core import db, events, jobs, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from .answers import Answers
from .choices import DistilChoices, target_id_of
from .comparison import Comparison
from .dataset import Assembly
from .experts import Experts
from .flow import Flow, must_wait_for_a_decision
from .line import DistillationsOfALine
from .models import RunRow
from .money import DistilEstimate, DistilProblem, teacher_limit
from .ordinary import LabelledData
from .overrides import Overrides
from .own import OwnVersions
from .plan import DistilPlan, Planner, problem_of, those_who_teach
from .repair import first_run, values_of, why_not
from .sets import PromptSets
from .several import as_data, changed, key_for, listed, teachers_of
from .teacher import MANY_REJECTED, Teacher
from .withdrawn import PromptKeeper, forget_texts

ACTIVE = tuple(state.value for state in DistilState if not state.is_final)


def create() -> Distill:
    """Return the implementation of this module's contract. The registry calls this once."""
    return DistillService()


def start() -> None:
    """The engine calls this when the workspace is open."""
    found = service()
    registry.get(Projects).register(DistillationsOfALine(found.rows))
    registry.get(Security).retention.register(PromptKeeper())
    found.flow.start()


def stop() -> None:
    found = service()
    found.flow.stop()
    found.teacher.stop_all()


def service() -> DistillService:
    """The real service, for the routes of this module. They need more than the contract."""
    found = registry.get(Distill)
    if not isinstance(found, DistillService):
        raise TypeError("the routes of `distill` need the real module")
    return found


class DistillService:
    def __init__(self) -> None:
        self.prompts = PromptSets()
        self.decisions = Overrides()
        self.experts = Experts()
        self.answers = Answers()
        self.teacher = Teacher(self.prompts, self.answers, self.experts, self.row)
        self.assembly = Assembly(self.prompts, self.answers, self)
        self.labelled = LabelledData()
        self.comparison = Comparison(self)
        self.flow = Flow(self)

    @property
    def planner(self) -> Planner:
        """The other modules are asked for when they are needed, because they can start later."""
        return Planner(
            catalogue=registry.get(Catalogue),
            compute=registry.get(Compute),
            evaluation=registry.get(Evaluation),
            fit=registry.get(Fit),
            llm=registry.get(Llm),
            pricing=registry.get(Pricing),
            prompts=self.prompts,
            decisions=self.decisions,
            experts=self.experts,
            labelled=self.labelled,
            datasets=registry.get(Datasets),
            own=OwnVersions(
                catalogue=registry.get(Catalogue),
                datasets=registry.get(Datasets),
                projects=registry.get(Projects),
                training=registry.get(Training),
                versions=registry.get(Registry),
            ),
        )

    # --- start ----------------------------------------------------------------

    def start_choices(self, choices: DistilChoices, confirmed: str) -> DistilRun:
        """Start what the plan showed. `confirmed` is the digest of its run file."""
        self._check_line(choices.project_id, choices.line_id)
        plan = self.planner.plan(choices)
        if plan.digest != confirmed:
            raise DistillError(
                "The plan has changed since you confirmed it, for example because a model was "
                "updated. Nothing was started.",
                code="distill.plan_conflict",
                status=409,
                next_step="Look at the new plan, then confirm it again.",
            )
        return self._start(
            plan, choices.project_id, choices.line_id, override_reason=choices.override_reason
        )

    def launch(
        self,
        spec: DistilSpec,
        *,
        project_id: str,
        line_id: str,
        accept_part: bool = False,
        override_reason: str | None = None,
    ) -> DistilRun:
        """Start from a run file. The last two answer questions that the plan can ask, and are
        not part of the file, because they hold for this start only."""
        self._check_line(project_id, line_id)
        plan = self.planner.check(
            spec,
            project_id=project_id,
            line_id=line_id,
            accept_part=accept_part,
            override_reason=override_reason,
        )
        return self._start(plan, project_id, line_id, override_reason=override_reason)

    @staticmethod
    def _check_line(project_id: str, line_id: str) -> None:
        if registry.get(Projects).require_writable(line_id).project_id != project_id:
            raise DistillError(
                "This model line belongs to another project.",
                code="distill.line_of_another_project",
                next_step="Open the model line from its own project, and start there.",
            )

    def _start(
        self,
        plan: DistilPlan,
        project_id: str,
        line_id: str,
        *,
        override_reason: str | None = None,
    ) -> DistilRun:
        if plan.problems:
            first = plan.problems[0]
            raise DistillError(first.detail, code=first.code, status=409, next_step=first.next_step)
        spec = load_distil_file(plan.run_file)
        repairs = spec.distillation.repairs
        repaired = None
        if repairs is not None:
            repaired = first_run(repairs.run_id, self.planner.own, line_id)
        teachers = those_who_teach(plan)
        names = [one.name for one in teachers or () if one.works] or [plan.teacher.name]
        run_id = new_id()
        with db.session() as session:
            twin = session.scalar(
                sa.select(RunRow.id).where(
                    RunRow.line_id == line_id,
                    RunRow.digest == plan.digest,
                    RunRow.state.in_(ACTIVE),
                )
            )
            if twin is not None:
                raise DistillError(
                    "A distillation with exactly these choices is under way in this model line.",
                    code="distill.already_running",
                    status=409,
                    next_step="Open it from the list of distillations.",
                )
            session.add(
                RunRow(
                    id=run_id,
                    project_id=project_id,
                    line_id=line_id,
                    name=spec.run.name,
                    method=spec.distillation.method,
                    run_file=plan.run_file,
                    digest=plan.digest,
                    teacher_id=plan.teacher.id,
                    teacher_name=listed(names),
                    teachers=None if teachers is None else as_data(teachers),
                    student_id=plan.student.id,
                    student_name=plan.student.name,
                    prompt_set_id=plan.prompt_set_id,
                    test_set_id=plan.test_set_id,
                    target_id=target_id_of(spec),
                    state=DistilState.QUEUED.value,
                    # A repair begins with tests that were done in the first distillation.
                    step=(DistilStep.TEST if repaired is None else DistilStep.ANSWERS).value,
                    started_at=None if repaired is None else utc_now(),
                    **({} if repaired is None else values_of(repaired)),
                    estimate=plan.estimate.model_dump(mode="json"),
                    override_reason=override_reason,
                    sample=plan.sample,
                    created_at=utc_now(),
                )
            )
            registry.get(Security).audit.record(
                "distill.run_started",
                "distillation",
                run_id,
                {
                    "teacher": plan.teacher.id
                    if teachers is None
                    else key_for(one.id for one in teachers if one.works),
                    "student": plan.student.id,
                    "prompts": spec.distillation.prompts.use,
                    "run_file_digest": plan.digest,
                    "budget": spec.distillation.budget.money.show(),
                    "override": override_reason is not None,
                    **({} if repairs is None else {"repairs": repairs.run_id}),
                },
                category=AuditCategory.JOB,
                result=AuditResult.STARTED,
                project_id=project_id,
                session=session,
            )
            session.flush()
            self._tell(session, run_id)
        self._limit_the_teacher(run_id, spec, plan.estimate)
        self.log(
            line_id,
            run_id,
            Outcome.STARTED,
            f"Distillation of {plan.student.name} from {listed(names)} started."
            if repaired is None
            else f"Repair of the general skills of “{repaired.row.name}” started.",
        )
        self.flow.advance(run_id)
        return self.get_run(run_id)

    @staticmethod
    def _limit_the_teacher(
        run_id: str, spec: DistilSpec, estimate: DistilEstimate, *, reason: str = ""
    ) -> None:
        """The `llm` module asks this budget before every answer."""
        limit = teacher_limit(spec.distillation, estimate)
        if limit is None:
            return
        registry.get(Cost).set_budget(
            Budget(
                name=f"Teacher of “{spec.run.name}”"[:200],
                scope=BudgetScope.JOB,
                scope_id=run_id,
                limit=limit,
                period=BudgetPeriod.TOTAL,
            ),
            reason=reason,
        )

    # --- read -----------------------------------------------------------------

    def find(self, run_id: str) -> RunRow | None:
        with db.read_session() as session:
            return session.get(RunRow, run_id)

    def row(self, run_id: str) -> RunRow:
        row = self.find(run_id)
        if row is None:
            raise DistilRunNotFoundError("This distillation does not exist.")
        return row

    def rows(self, line_id: str) -> Sequence[RunRow]:
        """Newest first."""
        query = sa.select(RunRow).where(RunRow.line_id == line_id).order_by(RunRow.id.desc())
        with db.read_session() as session:
            return session.scalars(query).all()

    def repairs_of(self, run_id: str) -> Sequence[RunRow]:
        """Newest first."""
        query = sa.select(RunRow).where(RunRow.repairs_run_id == run_id).order_by(RunRow.id.desc())
        with db.read_session() as session:
            return session.scalars(query).all()

    def unfinished(self) -> Sequence[RunRow]:
        """The oldest first."""
        query = sa.select(RunRow).where(RunRow.state.in_(ACTIVE)).order_by(RunRow.id)
        with db.read_session() as session:
            return session.scalars(query).all()

    def get_run(self, run_id: str) -> DistilRun:
        return run_of(self.row(run_id))

    def list_runs(self, line_id: str) -> Sequence[DistilRun]:
        return [run_of(row) for row in self.rows(line_id)]

    def overrides(self, line_id: str) -> Sequence[DistilOverride]:
        return self.decisions.of_line(line_id)

    def forget_texts(
        self,
        project_id: str,
        document_ids: Collection[str],
        name: re.Pattern[str] | None = None,
        *,
        reason: str,
        actor: Actor | None = None,
    ) -> ForgottenTexts:
        return forget_texts(project_id, document_ids, name, reason=reason, actor=actor)

    # --- the repair of general skills -------------------------------------------

    def repair_offer_problem(self, row: RunRow) -> DistilProblem | None:
        """Why the student of this run cannot be repaired. None when it can."""
        planner = self.planner
        try:
            return why_not(first_run(row.id, planner.own, row.line_id), planner.own)
        except DistillError as error:
            return problem_of(error)

    # --- after the test ---------------------------------------------------------

    def test_again(self, run_id: str) -> DistilRun:
        """With the test set as it is now. Answers that did not change are used again."""
        row = self.row(run_id)
        must_wait_for_a_decision(row)
        test_set = self.planner.test_set(row.line_id)
        if test_set is None:
            raise DistillError(
                "This model line has no test set any more.",
                code="distill.no_test_set",
                status=409,
                next_step="Add a test set under Evaluation, then test again.",
            )
        self.change(
            run_id,
            action="distill.tested_again",
            state=DistilState.QUEUED,
            test_attempt=row.test_attempt + 1,
            test_set_id=test_set.id,
            teacher_test_id=None,
            student_test_id=None,
            **changed(row, {one.id: {"test_id": None} for one in teachers_of(row)}),
            test_result=None,
            code=None,
            reason=None,
            next_step=None,
        )
        self.flow.advance(run_id)
        return self.get_run(run_id)

    def overrule(
        self, run_id: str, *, approver: str, kind: OverrideReason, reason: str, ends_on: date
    ) -> DistilRun:
        """A named person goes on although the test says no."""
        row = self.row(run_id)
        result = must_wait_for_a_decision(row)
        if result is None or not result.outcome.can_be_overruled:
            raise DistillError(
                "The test has no result that somebody could overrule.",
                code="distill.nothing_to_overrule",
                status=409,
                next_step="Test again first.",
            )
        made = self.decisions.record(
            row, result.outcome, approver=approver, kind=kind, reason=reason, ends_on=ends_on
        )
        self.log(
            row.line_id,
            run_id,
            Outcome.INFO,
            f"{made.approver} overruled the test of teacher and student.",
            f"{result.headline} {made.approver} goes on until {made.ends_on}: {made.reason}",
        )
        self.flow.ask_the_teacher(row, "distill.test_overruled", override_id=made.id)
        return self.get_run(run_id)

    def only_in(self, run_id: str, categories: Sequence[str]) -> DistilRun:
        """Go on with the prompts of some categories, in which the teacher is clearly better."""
        row = self.row(run_id)
        result = must_wait_for_a_decision(row)
        if result is None or not categories or not set(categories) <= set(result.offer):
            raise DistillError(
                "The test does not show for all of these categories that the teacher is better.",
                code="distill.category_not_offered",
                status=409,
                next_step="Choose from the categories that the test offers.",
            )
        spec = load_distil_file(row.run_file)
        prompts = spec.distillation.prompts
        there = sum(one.prompts for one in result.categories if one.name in categories)
        prompts = prompts.model_copy(
            update={"categories": tuple(categories), "use": min(prompts.use, there)}
        )
        spec = replace(spec, distillation=spec.distillation.model_copy(update={"prompts": prompts}))
        plan = self.planner.check(
            spec,
            project_id=row.project_id,
            line_id=row.line_id,
            accept_part=True,  # It needs less than what somebody has agreed to.
            override_reason=row.override_reason,
        )
        if plan.problems:
            first = plan.problems[0]
            raise DistillError(first.detail, code=first.code, status=409, next_step=first.next_step)
        self._limit_the_teacher(run_id, spec, plan.estimate)
        now = {one.id: {"prompts": one.prompts} for one in those_who_teach(plan) or ()}
        self.flow.ask_the_teacher(
            row,
            "distill.run_narrowed",
            details={"categories": ", ".join(categories)[:300], "prompts": prompts.use},
            run_file=plan.run_file,
            digest=plan.digest,
            estimate=plan.estimate.model_dump(mode="json"),
            **changed(row, now),
        )
        return self.get_run(run_id)

    # --- while the teacher answers, and after it -----------------------------------

    def pause(self, run_id: str) -> DistilRun:
        row = self.row(run_id)
        if row.state != DistilState.RUNNING or row.step != DistilStep.ANSWERS or row.job_id is None:
            raise _wrong_state("Only the answers of the teacher can be paused here.")
        jobs.pause(row.job_id)
        return self.get_run(run_id)

    def go_on(self, run_id: str, *, budget: str | None = None) -> DistilRun:
        """Answer "yes" to what a paused run asks, or try its step again. `budget` is the new
        amount for the whole run, in the currency that it has."""
        row = self.row(run_id)
        if row.state != DistilState.PAUSED or row.step == DistilStep.TEST:
            raise _wrong_state("This distillation does not wait to go on.")
        if budget is not None:
            self._change_the_budget(row, budget)
        if row.code == MANY_REJECTED:
            counts = self.answers.counts(run_id)
            self.change(
                run_id,
                action="distill.rejected_answers_accepted",
                details={"asked": counts.asked, "kept": counts.kept},
                accept_rejected=True,
            )
        self.flow.go_on(run_id)
        return self.get_run(run_id)

    def _change_the_budget(self, row: RunRow, amount: str) -> None:
        spec = load_distil_file(row.run_file)
        old = spec.distillation.budget
        try:
            new = BudgetChoice(amount=amount, currency=old.currency)
        except ValidationError:
            raise DistillError(
                "The budget is not an amount of money.",
                code="distill.budget_not_valid",
                next_step="Write it with a point, such as 40.00.",
            ) from None
        spec = replace(spec, distillation=spec.distillation.model_copy(update={"budget": new}))
        estimate = DistilEstimate.model_validate(row.estimate)
        estimate = estimate.model_copy(
            update={
                "budget": estimate.budget.model_copy(update={"amount_micros": new.money.micros})
            }
        )
        self._limit_the_teacher(row.id, spec, estimate, reason="Somebody raised it to go on.")
        self.change(
            row.id,
            action="distill.budget_changed",
            details={"before": old.money.show(), "after": new.money.show()},
            run_file=spec.dump(),
            digest=spec.digest,
            estimate=estimate.model_dump(mode="json"),
        )

    def use_what_is_there(self, run_id: str) -> DistilRun:
        """Make the dataset from the answers so far, and ask for no more."""
        row = self.row(run_id)
        if row.state != DistilState.PAUSED or row.step != DistilStep.ANSWERS:
            raise _wrong_state("The teacher has to be paused in its answers for this.")
        counts = self.answers.counts(run_id)
        if counts.kept == 0:
            raise DistillError(
                "There is no answer yet that could be used.",
                code="distill.nothing_to_use",
                status=409,
                next_step="Go on, or cancel the distillation.",
            )
        if row.job_id is not None:
            jobs.cancel(row.job_id)
        self.flow.make_the_dataset(row, "distill.stopped_asking")
        return self.get_run(run_id)

    @staticmethod
    def waits_for_the_ordinary_one(row: RunRow) -> bool:
        return (
            row.step == DistilStep.REPORT
            and not DistilState(row.state).is_final
            and row.ordinary_end is None
            and load_distil_file(row.run_file).distillation.ordinary is not None
        )

    def without_the_ordinary_one(self, run_id: str) -> DistilRun:
        """Do not wait for the ordinary fine-tune, and make the report from the other three."""
        row = self.row(run_id)
        if not self.waits_for_the_ordinary_one(row):
            raise _wrong_state("This distillation does not wait for an ordinary fine-tune.")
        self.flow.without_the_ordinary_one(row, "Somebody did not want to wait for it.")
        return self.get_run(run_id)

    # --- change ---------------------------------------------------------------

    def cancel(self, run_id: str) -> DistilRun:
        row = self.row(run_id)
        if DistilState(row.state).is_final:
            raise DistillError(
                "This distillation has already ended.",
                code="distill.run_state",
                status=409,
                next_step="Start a new one.",
            )
        for test_id in (*(one.test_id for one in teachers_of(row)), row.student_test_id):
            if test_id is not None and row.step == DistilStep.TEST:
                with suppress(EvaluationError):  # It is gone, and that is as good.
                    registry.get(Evaluation).cancel_run(test_id)
        self.change(
            run_id,
            action="distill.run_cancelled",
            state=DistilState.CANCELLED,
            code="cancelled",
            reason="Somebody cancelled it.",
            next_step="Start a new one when you need it. Answers that were paid for are kept.",
            ended_at=utc_now(),
        )
        if row.job_id is not None:
            with suppress(jobs.JobStateError, jobs.JobNotFoundError):
                jobs.cancel(row.job_id)
        if row.gate_id is not None:
            with suppress(RegistryError):
                registry.get(Gates).withdraw_gate(
                    row.gate_id, reason="The distillation was cancelled."
                )
        if row.training_run_id is not None and row.step == DistilStep.TRAINING:
            with suppress(TrainingError):  # It has ended in the meantime.
                registry.get(Training).cancel(row.training_run_id)
        if row.step == DistilStep.REPORT:
            for test_id in (row.final_test_id, row.general_test_id):
                if test_id is not None:
                    with suppress(EvaluationError):
                        registry.get(Evaluation).cancel_run(test_id)
            self.comparison.stop_the_ordinary_one(row)
        self.log(row.line_id, run_id, Outcome.CANCELLED, "The distillation was cancelled.")
        return self.get_run(run_id)

    def change(
        self,
        run_id: str,
        *,
        action: str | None = None,
        details: Mapping[str, Any] | None = None,
        **values: Any,
    ) -> None:
        """Write new values, tell the screens, and note it in the activity log when `action`
        says what happened. A run that has ended stays as it is."""
        with db.session() as session:
            row = session.get(RunRow, run_id)
            # Somebody deleted its model line, or cancelled it, a moment ago.
            if row is None or DistilState(row.state).is_final:
                return
            for name, value in values.items():
                setattr(row, name, getattr(value, "value", value))
            if action is not None:
                registry.get(Security).audit.record(
                    action,
                    "distillation",
                    run_id,
                    {"state": row.state, "step": row.step, **(details or {})},
                    category=AuditCategory.JOB,
                    project_id=row.project_id,
                    session=session,
                )
            session.flush()
            self._tell(session, run_id)

    @staticmethod
    def _tell(session: Session, run_id: str) -> None:
        row = session.get_one(RunRow, run_id)
        events.publish(
            DISTIL_CHANGED,
            {
                "run_id": run_id,
                "line_id": row.line_id,
                "project_id": row.project_id,
                "state": row.state,
                "step": row.step,
            },
        )

    @staticmethod
    def log(
        line_id: str, run_id: str, outcome: Outcome, summary: str, reason: str | None = None
    ) -> None:
        """One entry in the run log of the model line."""
        registry.get(Projects).log(
            line_id,
            LineEvent(
                stage=Stage.TRAIN,
                summary=summary,
                trigger=Trigger(kind=TriggerKind.USER, name=LOCAL_USER.name),
                outcome=outcome,
                run_id=run_id,
                result_path=f"/distill/runs/{run_id}",
                reason=reason,
            ),
        )


def _wrong_state(detail: str) -> DistillError:
    return DistillError(
        detail,
        code="distill.run_state",
        status=409,
        next_step="Load the distillation again and look at its step.",
    )


def run_of(row: RunRow) -> DistilRun:
    return DistilRun(
        id=row.id,
        project_id=row.project_id,
        line_id=row.line_id,
        name=row.name,
        spec=load_distil_file(row.run_file),
        state=DistilState(row.state),
        step=DistilStep(row.step),
        code=row.code,
        reason=row.reason,
        next_step=row.next_step,
        dataset_version_id=row.dataset_version_id,
        training_run_id=row.training_run_id,
        teacher_test_id=row.teacher_test_id,
        student_test_id=row.student_test_id,
        version_id=row.version_id,
        final_test_id=row.final_test_id,
        general_test_id=row.general_test_id,
        ordinary_run_id=row.ordinary_run_id,
        test_outcome=DistilTestOutcome(row.test_result["outcome"]) if row.test_result else None,
        created_at=row.created_at,
        ended_at=row.ended_at,
        sample=row.sample,
    )
