"""What `distill` does: check a distillation, start it, and take it from one step to the next."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.cost import Budget, BudgetPeriod, BudgetScope, Cost
from nx_engine.contracts.distill import (
    DISTIL_CHANGED,
    Distill,
    DistillError,
    DistilRun,
    DistilRunNotFoundError,
    DistilSpec,
    DistilState,
    DistilStep,
    load_distil_file,
)
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.fit import Fit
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
from nx_engine.contracts.security import LOCAL_USER, AuditCategory, AuditResult, Security
from nx_engine.core import db, events, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from .choices import DistilChoices, target_id_of
from .line import DistillationsOfALine
from .models import RunRow
from .money import teacher_limit
from .plan import DistilPlan, Planner
from .sets import PromptSets

ACTIVE = tuple(state.value for state in DistilState if not state.is_final)


def create() -> Distill:
    """Return the implementation of this module's contract. The registry calls this once."""
    return DistillService()


def start() -> None:
    """The engine calls this when the workspace is open."""
    registry.get(Projects).register(DistillationsOfALine(service().rows))


def service() -> DistillService:
    """The real service, for the routes of this module. They need more than the contract."""
    found = registry.get(Distill)
    if not isinstance(found, DistillService):
        raise TypeError("the routes of `distill` need the real module")
    return found


class DistillService:
    def __init__(self) -> None:
        self.prompts = PromptSets()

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
                    run_file=plan.run_file,
                    digest=plan.digest,
                    teacher_id=plan.teacher.id,
                    teacher_name=plan.teacher.name,
                    student_id=plan.student.id,
                    student_name=plan.student.name,
                    prompt_set_id=plan.prompt_set_id,
                    test_set_id=plan.test_set_id,
                    target_id=target_id_of(spec),
                    state=DistilState.QUEUED.value,
                    step=DistilStep.TEST.value,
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
                    "teacher": plan.teacher.id,
                    "student": plan.student.id,
                    "prompts": spec.distillation.prompts.use,
                    "run_file_digest": plan.digest,
                    "budget": spec.distillation.budget.money.show(),
                    "override": override_reason is not None,
                },
                category=AuditCategory.JOB,
                result=AuditResult.STARTED,
                project_id=project_id,
                session=session,
            )
            session.flush()
            self._tell(session, run_id)
        limit = teacher_limit(spec.distillation, plan.estimate)
        if limit is not None:
            # The `llm` module asks this budget before every answer.
            registry.get(Cost).set_budget(
                Budget(
                    name=f"Teacher of “{spec.run.name}”"[:200],
                    scope=BudgetScope.JOB,
                    scope_id=run_id,
                    limit=limit,
                    period=BudgetPeriod.TOTAL,
                )
            )
        self.log(
            line_id,
            run_id,
            Outcome.STARTED,
            f"Distillation of {plan.student.name} from {plan.teacher.name} started.",
        )
        return self.get_run(run_id)

    # --- read -----------------------------------------------------------------

    def row(self, run_id: str) -> RunRow:
        with db.read_session() as session:
            row = session.get(RunRow, run_id)
        if row is None:
            raise DistilRunNotFoundError("This distillation does not exist.")
        return row

    def rows(self, line_id: str) -> Sequence[RunRow]:
        """Newest first."""
        query = sa.select(RunRow).where(RunRow.line_id == line_id).order_by(RunRow.id.desc())
        with db.read_session() as session:
            return session.scalars(query).all()

    def get_run(self, run_id: str) -> DistilRun:
        return run_of(self.row(run_id))

    def list_runs(self, line_id: str) -> Sequence[DistilRun]:
        return [run_of(row) for row in self.rows(line_id)]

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
        self.change(
            run_id,
            action="distill.run_cancelled",
            state=DistilState.CANCELLED,
            code="cancelled",
            reason="Somebody cancelled it.",
            next_step="Start a new one when you need it. Answers that were paid for are kept.",
            ended_at=utc_now(),
        )
        self.log(row.line_id, run_id, Outcome.CANCELLED, "The distillation was cancelled.")
        return self.get_run(run_id)

    def change(self, run_id: str, *, action: str | None = None, **values: Any) -> None:
        """Write new values, tell the screens, and note it in the activity log when `action`
        says what happened."""
        with db.session() as session:
            row = session.get(RunRow, run_id)
            if row is None:  # Its model line was deleted a moment ago.
                return
            for name, value in values.items():
                setattr(row, name, getattr(value, "value", value))
            if action is not None:
                registry.get(Security).audit.record(
                    action,
                    "distillation",
                    run_id,
                    {"state": row.state, "step": row.step},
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
        created_at=row.created_at,
        ended_at=row.ended_at,
        sample=row.sample,
    )
