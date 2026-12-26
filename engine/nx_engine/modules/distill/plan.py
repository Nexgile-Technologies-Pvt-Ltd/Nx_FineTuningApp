"""What would happen, before anything starts.

The plan names everything that stands in the way, with a way out for each: the licence of the
teacher, a teacher that no computer here can run, a budget that is too small. It has one estimate
for the teacher and the training together. Nothing is saved and nothing is sent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from nx_engine.contracts.catalogue import (
    Catalogue,
    CatalogueError,
    LicenceDecision,
    ModelEntry,
    ModelKind,
    ModelUse,
    Purpose,
    RunsHere,
    UnknownModelError,
)
from nx_engine.contracts.compute import LOCAL_TARGET_ID, Compute, Estimate
from nx_engine.contracts.compute import Target as ComputeTarget
from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.contracts.distill import (
    Distillation,
    DistillError,
    DistilSpec,
    OrdinaryRun,
    OwnTeacher,
    TeacherChoice,
    on_policy_is_there,
    same_category,
)
from nx_engine.contracts.evaluation import (
    AnswersNotGradedError,
    Evaluation,
    EvaluationError,
    TestSet,
    TestSetKind,
)
from nx_engine.contracts.fit import Fit, RunKind
from nx_engine.contracts.llm import Llm, ModelRoute, Place
from nx_engine.contracts.pricing import Pricing
from nx_engine.contracts.training import TargetKind
from nx_engine.core.types import BigInt, Id, utc_now

from .choices import DistilChoices, best_gpu, build_spec, target_id_of
from .estimate import (
    TeacherEstimate,
    ordinary_estimate,
    teacher_estimate,
    teacher_test,
    tests_together,
    together,
    training_estimate,
)
from .experts import ENOUGH_FOR_A_LENGTH, Experts, ExpertsError, ExpertSummary
from .money import (
    Answer,
    CostRange,
    DistilEstimate,
    DistilProblem,
    budget_problem,
    estimate_of,
    left_for_the_teacher,
    prompts_in_words,
    range_of,
)
from .ordinary import Labelled, LabelledData, OrdinaryError
from .overrides import Overrides
from .own import OwnVersions
from .repair import FirstRun, first_run
from .repair import problems_of as repair_problems
from .repair import warnings_of as repair_warnings
from .sets import PromptSet, PromptSets, Sizes
from .several import TeacherOfRun, key_for, lines_of, listed, names_of
from .vocabulary import INSTEAD, shared_problem

FEW_PROMPTS = 100
"""Below this the student sees too little of the task (proposed)."""

SMALL_MODEL = 200_000_000
"""Parameters. Above this, training without a GPU would take days, so `training` refuses it."""

ALTERNATIVES = 3
"""So many other teachers are offered when the chosen one cannot answer."""

NO_TEST_SET = DistilProblem(
    code="distill.no_test_set",
    detail="This model line has no test set. A distillation begins with a test of the teacher and "
    "the untuned student, before anything is paid for.",
    next_step="Add a test set under Evaluation.",
)
TEST_SET_GONE = DistilProblem(
    code="distill.no_test_set",
    detail="The test set of the first distillation is gone, so nobody could say whether a repair "
    "harms the task.",
    next_step="Distil again with the test set that the model line has now.",
)


NO_TOKEN_SCORES = "distill.no_token_scores"
NO_ROOM_FOR_BOTH = "compute.does_not_fit"
ONLY_ON_POLICY = frozenset(
    {
        NO_TOKEN_SCORES,
        NO_ROOM_FOR_BOTH,
        "distill.other_vocabulary",
        "distill.vocabulary_unknown",
        "distill.on_policy_needs_gpu_server",
    }
)
"""Problems that go away, or may go away, when the student learns from written answers."""

NO_PROMPT_LEFT = DistilProblem(
    code="distill.no_prompt_in_categories",
    detail="No prompt of this set has one of the categories that the run file names.",
    next_step="Name other categories in the run file, or take them out.",
)


def _texts_are_gone(count: int) -> DistilProblem:
    some = (
        "1 prompt of this set has no text"
        if count == 1
        else f"{count} prompts of this set have no text"
    )
    return DistilProblem(
        code="distill.prompts_taken_out",
        detail=f"{some} any more, because a document or a person was removed.",
        next_step="Add the other prompts again, as a new set.",
    )


def about_the_judge(
    evaluation: Evaluation, test_set: TestSet, teachers: Iterable[tuple[str, str]]
) -> list[str]:
    """A model that grades answers tends to like its own. `teachers` has their IDs and names."""
    try:
        judges = evaluation.judge_models(test_set.id, version=test_set.version)
    except AnswersNotGradedError:  # A person decides, or `evaluation` does not count the judge.
        return []
    return [
        f"{name} is the teacher and also a judge in the test set “{test_set.name}”. A "
        "judge tends to like its own answers, so the score of the teacher may be too high. "
        "Choose another judge under Evaluation."
        for teacher_id, name in teachers
        if teacher_id in judges
    ]


class DistilModelOption(Answer):
    """A model that can be chosen as teacher or student, with what matters for the choice."""

    id: str
    name: str
    kind: ModelKind
    licence: str | None
    parameters: BigInt | None
    context_tokens: int | None
    blocked_reason: str | None
    """Why it cannot be chosen: its licence, a rule or a missing approval."""
    blocked_next_step: str | None
    place: Place
    place_detail: str
    stays_here: bool
    """The texts do not leave this computer."""
    runs_here: RunsHere
    runs_here_reason: str
    files_here: bool
    """False when its files have to be downloaded first. True for a model behind a connection."""
    sample_data: bool


class DistilExperts(Answer):
    """The rows of experts that the student learns from beside the answers."""

    version_id: Id
    name: str
    rows: int
    weight: int
    typical_characters: int
    """Half of them are shorter."""
    long_characters: int
    """90 % of them are shorter."""
    most_characters: int | None
    """An answer of the teacher may not be longer. None when there is no such limit."""


def experts_view(experts: ExpertSummary, choice: Distillation) -> DistilExperts:
    assert choice.experts is not None
    return DistilExperts(
        version_id=experts.version_id,
        name=experts.name,
        rows=experts.count,
        weight=choice.experts.weight,
        typical_characters=experts.typical_characters,
        long_characters=experts.long_characters,
        most_characters=experts.most_characters(choice.checks.longer_than_experts),
    )


class DistilOrdinary(Answer):
    """The dataset for the ordinary fine-tune, which the student is compared with."""

    version_id: Id
    name: str
    rows: int
    """Its training rows with an answer that a person wrote or approved."""


class DistilPlanTeacher(Answer):
    """One of several teachers, with its part of the work."""

    teacher: DistilModelOption
    categories: list[str]
    for_the_rest: bool
    """It also answers what no line of the table names."""
    prompts: int
    test_cases: int
    """The cases of its categories in the test set. They say whether it is good enough."""
    cost: CostRange
    """Of its answers to the prompts."""
    left_out: DistilProblem | None
    """Why it is locked. The run starts without its categories."""


class DistilPlan(Answer):
    can_start: bool
    problems: list[DistilProblem]
    warnings: list[str]
    run_file: str
    digest: str
    """Send it back to start exactly this."""
    can_override: bool
    """True when only the memory estimate of the training stands in the way."""
    can_accept_part: bool
    """True when `accept_part` would remove the problem with the budget."""
    can_write_answers: bool
    """True when a problem belongs only to on-policy distillation, so that learning from written
    answers is the way out."""
    teacher: DistilModelOption
    teachers: list[DistilPlanTeacher]
    """Every teacher with its categories, when there are several. The first is `teacher`."""
    student: DistilModelOption
    alternatives: list[DistilModelOption]
    """Teachers that are allowed and run here or have a connection, when the chosen one cannot
    answer. `files_here` says which have to be downloaded first."""
    prompt_set_id: Id
    test_set_id: Id | None
    test_set_name: str | None
    target_name: str
    estimate: DistilEstimate
    experts: DistilExperts | None
    ordinary: DistilOrdinary | None
    why_no_ordinary: str | None
    """Why there is nothing to compare the student with."""
    sample: bool


def those_who_teach(plan: DistilPlan) -> list[TeacherOfRun] | None:
    """What a run keeps about its teachers when there are several."""
    if not plan.teachers:
        return None
    return [
        TeacherOfRun(
            id=one.teacher.id,
            name=one.teacher.name,
            categories=tuple(one.categories),
            for_the_rest=one.for_the_rest,
            prompts=one.prompts,
            left_out=None if one.left_out is None else one.left_out.detail,
        )
        for one in plan.teachers
    ]


def problem_of(error: Exception) -> DistilProblem | None:
    """Every module raises errors with a code, a sentence and a next step. Others are bugs."""
    code, detail = getattr(error, "code", None), getattr(error, "detail", None)
    if not isinstance(code, str) or not isinstance(detail, str):
        return None
    return DistilProblem(
        code=code, detail=detail, next_step=getattr(error, "next_step", None) or "Try again."
    )


@dataclass(frozen=True, slots=True)
class Planner:
    catalogue: Catalogue
    compute: Compute
    evaluation: Evaluation
    fit: Fit
    llm: Llm
    pricing: Pricing
    prompts: PromptSets
    decisions: Overrides
    experts: Experts
    labelled: LabelledData
    datasets: Datasets
    own: OwnVersions
    now: Callable[[], datetime] = utc_now

    # --- what can be chosen ---------------------------------------------------

    def teachers(self, project_id: str, line_id: str) -> list[DistilModelOption]:
        """The versions that this project tuned itself, and every chat model that the rules of the
        project do not hide. Those that cannot be a teacher are in the list too, with the
        reason."""
        return [
            self._option(model, Purpose.TEACHER, project_id, line_id)
            for model in (
                *self.own.offered(project_id),
                *self.catalogue.list_models(project_id=project_id),
            )
            if model.use is ModelUse.CHAT
        ]

    def students(self, project_id: str, line_id: str) -> list[DistilModelOption]:
        return [
            self._option(model, Purpose.BASE, project_id, line_id)
            for model in self.catalogue.list_models(project_id=project_id)
            if model.use is ModelUse.CHAT and model.kind is not ModelKind.HOSTED
        ]

    def judges(self, project_id: str, line_id: str) -> list[DistilModelOption]:
        """Every chat model, as for `teachers`. What a judge says decides what the student learns,
        so its terms need the same permission."""
        return [
            self._option(model, Purpose.JUDGE_SHAPING, project_id, line_id)
            for model in self.catalogue.list_models(project_id=project_id)
            if model.use is ModelUse.CHAT
        ]

    def _option(
        self, model: ModelEntry, purpose: Purpose, project_id: str, line_id: str
    ) -> DistilModelOption:
        decision = self._decision(model.id, purpose, project_id, line_id)
        route = self.llm.find_route(model.id)
        here = self.catalogue.runs_here(model.id)
        return DistilModelOption(
            id=model.id,
            name=model.name,
            kind=model.kind,
            licence=decision.terms_name,
            parameters=model.parameters.value,
            context_tokens=model.context_length.value,
            blocked_reason=None if decision.allowed else decision.reason,
            blocked_next_step=None if decision.allowed else decision.next_step,
            place=route.place,
            place_detail=route.detail,
            stays_here=route.stays_here,
            runs_here=here.result,
            runs_here_reason=here.reason,
            files_here=route.place is Place.CONNECTION or self._missing(model) is None,
            sample_data=model.sample_data,
        )

    def _decision(
        self, model_id: str, purpose: Purpose, project_id: str, line_id: str
    ) -> LicenceDecision:
        return self.catalogue.licence_check(
            model_id, purpose, project_id=project_id, line_id=line_id, only_look=True
        )

    def _missing(self, model: ModelEntry, *, to_train: bool = False) -> DistilProblem | None:
        """Why the files cannot be used, such as "download it first"."""
        if model.kind is ModelKind.HOSTED:
            return None
        try:
            self.catalogue.local_files(self.own.base_of(model).id, to_train=to_train)
        except CatalogueError as error:
            return problem_of(error)
        return None

    # --- the plan -------------------------------------------------------------

    def plan(self, choices: DistilChoices) -> DistilPlan:
        """Raises only when a model, the prompts, a dataset or the target do not exist."""
        prompts = self.prompts.get(choices.prompt_set_id)
        lines = choices.teachers or ()
        teachers = {
            model_id: self._model(model_id)
            for model_id in dict.fromkeys(
                (choices.teacher_id, *(line.teacher_id for line in lines))
            )
        }
        own = {model_id: self.own.made_of(model) for model_id, model in teachers.items()}
        if choices.is_on_policy:
            for model_id, model in teachers.items():
                self._can_be_on_policy(model, own[model_id])
        first = None
        if choices.repairs_run_id is not None:
            first = first_run(choices.repairs_run_id, self.own, choices.line_id)
        spec = build_spec(
            choices,
            teachers={
                model_id: TeacherChoice(
                    id=model_id,
                    commit=None if model.kind is ModelKind.HOSTED else model.revision,
                    own=own[model_id],
                )
                for model_id, model in teachers.items()
            },
            teacher_name=listed([model.name for model in teachers.values()]),
            student=self._model(choices.student_id),
            prompts=prompts,
            target=self._target(choices.target_id),
            experts=None
            if choices.expert_version_id is None
            else self.datasets.get_version(choices.expert_version_id),
            ordinary=None if first is not None else self._ordinary_choice(choices, prompts),
            first=first,
        )
        return self.check(
            spec,
            project_id=choices.project_id,
            line_id=choices.line_id,
            accept_part=choices.accept_part,
            override_reason=choices.override_reason,
        )

    @staticmethod
    def _can_be_on_policy(teacher: ModelEntry, own: OwnTeacher | None) -> None:
        """Raises when there is no run file for it. A hosted model has no weights to name."""
        if not on_policy_is_there():
            raise DistillError(
                "This version of the app cannot train on-policy yet.",
                code="distill.on_policy_not_there",
                next_step="Learn from written answers instead.",
            )
        if teacher.kind is ModelKind.HOSTED:
            raise DistillError(
                f"A provider runs {teacher.name} and does not give its weights. The teacher has to "
                "score every word that the student could have written, and that needs the model "
                "itself.",
                code=NO_TOKEN_SCORES,
                next_step=INSTEAD + "choose an open model as the teacher.",
            )
        if own is not None and own.adapter is None:
            raise DistillError(
                f"{own.name} is a whole model, and the trainer can only score words with a model of "
                "your own that is an adapter on its base model.",
                code=NO_TOKEN_SCORES,
                next_step=INSTEAD + "choose a version that is an adapter.",
            )

    def _ordinary_choice(self, choices: DistilChoices, prompts: PromptSet) -> OrdinaryRun | None:
        if not choices.compare_with_ordinary:
            return None
        if choices.ordinary_version_id is not None:
            version = self.datasets.get_version(choices.ordinary_version_id)
            # A draft has no digest. The plan says that it cannot be used.
            return OrdinaryRun(version_id=version.id, digest=version.digest or "0" * 64)
        found = self.labelled.suggest(
            prompts, choices.expert_version_id, choices.line_id, self.test_set(choices.line_id)
        ).found
        if found is None:
            return None
        return OrdinaryRun(version_id=found.version_id, digest=found.digest)

    def check(
        self,
        spec: DistilSpec,
        *,
        project_id: str,
        line_id: str,
        accept_part: bool = False,
        override_reason: str | None = None,
    ) -> DistilPlan:
        """The plan of a run file, whether the screen made it or somebody brought it."""
        choice = spec.distillation
        student = self._model(spec.run.base_model.id)
        first = None
        if choice.repairs is not None:
            first = first_run(choice.repairs.run_id, self.own, line_id)
        prompts = self.prompts.find(choice.prompts, line_id)
        target = self._target(target_id_of(spec))
        test_set = self.test_set(line_id) if first is None else self._same_test_set(first)
        by_teacher = self.prompts.sizes(
            prompts.id,
            choice.prompts.use,
            spec.run.seed,
            choice.prompts.categories,
            teacher_of=lambda category: choice.teacher_for(category).id,
        )
        everybody = [
            self._share(spec, line, by_teacher.get(line.id, Sizes()), student, project_id, line_id)
            for line in lines_of(choice).values()
        ]
        teacher, shown = everybody[0].model, everybody[0].shown
        shares = [one for one in everybody if one.works]
        problems = [problem for one in shares for problem in one.problems]
        if not shares:  # Nobody is left, or there is only one and it cannot answer.
            shares = [one for one in everybody if one.sizes.count] or everybody[:1]
            problems = [problem for one in shares for problem in one.problems]
        if first is not None:
            problems = repair_problems(spec, first, teacher, self.own) or problems
        sizes = Sizes.together(one.sizes for one in shares)
        teacher_can_answer = not problems
        if choice.teachers and test_set is not None:
            problems += _not_tested(choice, shares, test_set)
        experts, wrong = self._experts(choice, project_id)
        labelled, not_ordinary = self._ordinary(choice, project_id, line_id, test_set)
        problems += [*wrong, *not_ordinary, *self._judge_problems(choice, project_id, line_id)]
        training = training_estimate(
            spec,
            student,
            sizes,
            experts,
            self.compute,
            target.id,
            # They score one after the other, so the largest decides about the memory.
            teacher=max(
                (one.model for one in shares), key=lambda model: model.parameters.value or 0
            ),
        )
        problems += self._student_problems(spec, student, project_id, line_id, target)
        if sizes.count == 0:
            problems.append(NO_PROMPT_LEFT)
        if prompts.taken_out:
            problems.append(_texts_are_gone(prompts.taken_out))
        if test_set is None:
            problems.append(NO_TEST_SET if first is None else TEST_SET_GONE)
        may_start = self.fit.may_start(line_id, RunKind.DISTIL)
        if not may_start.allowed:
            problems.append(
                DistilProblem(
                    code=f"fit.{may_start.code}",
                    detail=may_start.reason,
                    next_step=may_start.next_step,
                )
            )
        now = self.now()
        each = {
            one.model.id: teacher_estimate(
                choice, one.sizes, one.model, one.route, self.pricing, now
            )
            for one in everybody
        }
        costs = together([each[one.model.id] for one in shares], choice.budget.currency)
        extra = 0 if experts is None or choice.experts is None else choice.experts.weight
        extra *= 0 if experts is None else experts.count
        estimate = estimate_of(
            choice,
            sizes,
            costs,
            training,
            extra,
            ordinary=None
            if labelled is None
            else ordinary_estimate(spec, student, labelled, self.compute, target.id),
            ordinary_rows=None if labelled is None else labelled.rows,
            test=None
            if test_set is None or first is not None
            else tests_together(
                [
                    teacher_test(test_set, one.model, one.sizes, one.route, self.pricing, now)
                    for one in shares
                ]
            ),
        )
        budget = None
        if teacher_can_answer:
            budget = budget_problem(choice, costs, estimate, accept_part=accept_part)
        if budget is not None:
            problems.append(budget)
        blocked = training is not None and training.is_blocked and not override_reason
        can_override = blocked and not problems
        if blocked and training is not None:
            problems.append(_does_not_fit(choice, training))
        licence = [
            self._decision(model.id, purpose, project_id, line_id).warnings
            for model, purpose in (
                *((one.model, Purpose.TEACHER) for one in shares),
                (student, Purpose.BASE),
            )
        ]
        warnings = _about_the_table(everybody, choice, test_set) if choice.teachers else []
        warnings += [*may_start.notes, *(note for notes in licence for note in notes)]
        if test_set is not None:
            taught = [(one.model.id, one.model.name) for one in shares]
            warnings += about_the_judge(self.evaluation, test_set, taught)
        for one in shares:
            warnings += self.own.about_its_documents(one.model)
        warnings += self._overruled(line_id, [one.model.id for one in shares], student)
        warnings += self._about_the_checks(choice, [one.model for one in shares], experts)
        if first is not None:
            warnings += repair_warnings(spec, first)
        warnings += _warnings(spec, shares, student, sizes, training)
        if costs.hourly is not None and costs.hourly.total_picos and budget is None:
            most = left_for_the_teacher(choice.budget.money, estimate)
            by_the_hour = [one.model.name for one in shares if each[one.model.id].hourly]
            warnings.append(
                f"{listed(by_the_hour)} {'is' if len(by_the_hour) == 1 else 'are'} paid by the "
                f"hour, {costs.hourly.show()} each. Nobody knows yet how many hours it takes. The "
                f"run stops and asks when it has used {most.show()}."
            )
        return DistilPlan(
            can_start=not problems,
            problems=problems,
            warnings=list(dict.fromkeys(warnings)),
            run_file=spec.dump(),
            digest=spec.digest,
            can_override=can_override,
            can_accept_part=budget is not None and budget.code == "distill.budget_covers_part",
            can_write_answers=choice.is_on_policy
            and any(problem.code in ONLY_ON_POLICY for problem in problems),
            teacher=shown,
            teachers=[
                DistilPlanTeacher(
                    teacher=one.shown,
                    categories=list(one.line.categories),
                    for_the_rest=one.line.for_the_rest,
                    prompts=one.sizes.count,
                    test_cases=0 if test_set is None else _cases_for(one, choice, test_set),
                    cost=_cost_of(each[one.model.id]),
                    left_out=one.problems[0] if one.is_locked else None,
                )
                for one in everybody
            ]
            if choice.teachers
            else [],
            student=self._option(student, Purpose.BASE, project_id, line_id),
            alternatives=[]
            if teacher_can_answer or first is not None or choice.teachers
            else self._others(choice, teacher, student, project_id, line_id),
            prompt_set_id=prompts.id,
            test_set_id=test_set.id if test_set else None,
            test_set_name=test_set.name if test_set else None,
            target_name=target.name,
            estimate=estimate,
            experts=None if experts is None else experts_view(experts, choice),
            ordinary=None
            if labelled is None
            else DistilOrdinary(
                version_id=labelled.version_id, name=labelled.name, rows=labelled.rows
            ),
            why_no_ordinary=None
            if choice.ordinary is not None or first is not None
            else self.labelled.suggest(
                prompts,
                None if choice.experts is None else choice.experts.version_id,
                line_id,
                test_set,
            ).why_not
            or None,
            sample=teacher.sample_data or student.sample_data,
        )

    def _same_test_set(self, first: FirstRun) -> TestSet | None:
        """The one of the first distillation, so that before and after can be compared. A release
        still needs the test that the model line uses at that time."""
        assert first.row.test_set_id is not None
        try:
            return self.evaluation.get_test_set(
                first.row.test_set_id, version=first.row.test_set_version
            )
        except EvaluationError:
            return None

    def _model(self, model_id: str) -> ModelEntry:
        try:
            return self.catalogue.get_model(model_id)
        except UnknownModelError as error:
            raise DistillError(
                error.detail, code=error.code, status=error.status, next_step=error.next_step
            ) from None

    def _target(self, target_id: str) -> ComputeTarget:
        for target in self.compute.targets():
            if target.id == target_id:
                return target
        raise DistillError(
            "The computer or server that was chosen is not in the list any more.",
            code="distill.target_not_found",
            next_step="Choose another one.",
        )

    def test_set(self, line_id: str) -> TestSet | None:
        """The one with the most open cases, because it shows a gap best. The test never uses
        the blind ones, and a safety set does not say how good the answers are."""
        able = [
            one
            for one in self.evaluation.list_test_sets(line_id)
            if one.kind is TestSetKind.QUALITY and one.open_cases
        ]
        return max(able, key=lambda one: one.open_cases, default=None)

    def _share(
        self,
        spec: DistilSpec,
        line: TeacherOfRun,
        sizes: Sizes,
        student: ModelEntry,
        project_id: str,
        line_id: str,
    ) -> Share:
        """What one teacher has to do, and what stands in its way."""
        model = self._model(line.id)
        shown = self._option(model, Purpose.TEACHER, project_id, line_id)
        choice = next(one for one in spec.distillation.all_teachers if one.id == line.id)
        problems = self._teacher_problems(choice, model, shown, project_id, line_id)
        if spec.distillation.is_on_policy and not problems:
            problems = self._scoring_problems(model, student, spec)
        return Share(
            line=line,
            model=model,
            shown=shown,
            route=self.llm.find_route(model.id),
            sizes=sizes,
            problems=problems,
        )

    def _overruled(
        self, line_id: str, teacher_ids: Sequence[str], student: ModelEntry
    ) -> list[str]:
        found = self.decisions.active(line_id, key_for(teacher_ids), student.id)
        if found is None:
            return []
        return [
            f"{found.approver} has overruled the test of these models until {found.ends_on}: "
            f"{found.reason}"
        ]

    def _about_the_checks(
        self, choice: Distillation, teachers: Sequence[ModelEntry], experts: ExpertSummary | None
    ) -> list[str]:
        warnings = []
        judge = choice.checks.judge_id
        if itself := next((one for one in teachers if one.id == judge), None):
            warnings.append(
                f"{itself.name} would check its own answers against the passages. A judge tends to "
                "like its own work, so choose another model for the check."
            )
        elif judge is not None:
            warnings.append(
                "The check of the answers with a model is paid for apart, and is not part of this "
                "estimate."
            )
        if (
            experts is not None
            and choice.checks.longer_than_experts is not None
            and experts.count < ENOUGH_FOR_A_LENGTH
        ):
            warnings.append(
                f"There are fewer than {ENOUGH_FOR_A_LENGTH} expert rows, so the app does not "
                "compare the length of the answers with them."
            )
        return warnings

    # --- what stands in the way -----------------------------------------------

    def _experts(
        self, choice: Distillation, project_id: str
    ) -> tuple[ExpertSummary | None, list[DistilProblem]]:
        if choice.experts is None:
            return None, []
        try:
            found = self.experts.summary(choice.experts, project_id)
        except (DatasetsError, ExpertsError) as error:
            problem = problem_of(error)
            assert problem is not None
            return None, [problem]
        if found.count:
            return found, []
        return None, [
            DistilProblem(
                code="distill.no_expert_rows",
                detail=f"“{found.name}” has no row that a person wrote, edited or accepted."
                if not choice.experts.every_row
                else f"“{found.name}” has no row to train on.",
                next_step="Review some of its rows first, or say that experts wrote all of them.",
            )
        ]

    def _ordinary(
        self, choice: Distillation, project_id: str, line_id: str, test_set: TestSet | None
    ) -> tuple[Labelled | None, list[DistilProblem]]:
        if choice.ordinary is None:
            return None, []
        try:
            return self.labelled.chosen(choice.ordinary, project_id, line_id, test_set), []
        except (DatasetsError, OrdinaryError) as error:
            problem = problem_of(error)
            assert problem is not None
            return None, [problem]

    def _judge_problems(
        self, choice: Distillation, project_id: str, line_id: str
    ) -> list[DistilProblem]:
        """The check decides what the student learns, so its judge needs a permission too."""
        if choice.checks.judge_id is None:
            return []
        judge = self._model(choice.checks.judge_id)
        decision = self._decision(judge.id, Purpose.JUDGE_SHAPING, project_id, line_id)
        if not decision.allowed:
            return [
                DistilProblem(
                    code=f"catalogue.{decision.code.value}",
                    detail=f"{judge.name} cannot check the answers. {decision.reason}",
                    next_step=decision.next_step,
                )
            ]
        route = self.llm.find_route(judge.id)
        if route.place is not Place.NOWHERE:
            return []
        return [
            DistilProblem(
                code="distill.judge_not_connected",
                detail=f"{judge.name} cannot check the answers. {route.detail}",
                next_step=route.next_step,
            )
        ]

    def _teacher_problems(
        self,
        choice: TeacherChoice,
        teacher: ModelEntry,
        shown: DistilModelOption,
        project_id: str,
        line_id: str,
    ) -> list[DistilProblem]:
        if shown.blocked_reason is not None:
            decision = self._decision(teacher.id, Purpose.TEACHER, project_id, line_id)
            return [
                DistilProblem(
                    code=f"catalogue.{decision.code.value}",
                    detail=decision.reason,
                    next_step=decision.next_step,
                )
            ]
        if problem := self.own.problem(teacher, project_id):
            return [problem]
        is_other = choice.commit is not None and choice.commit != teacher.revision
        if is_other or choice.own != self.own.made_of(teacher):
            return [_other_commit(teacher)]
        if shown.place is Place.CONNECTION:
            return []
        if shown.place is Place.NOWHERE:
            route = self.llm.find_route(teacher.id)
            return [
                DistilProblem(
                    code="distill.teacher_not_connected",
                    detail=route.detail,
                    next_step=route.next_step,
                )
            ]
        if shown.runs_here is RunsHere.NO:
            return [
                DistilProblem(
                    code="distill.teacher_does_not_fit",
                    detail=f"{teacher.name} does not fit on this computer. "
                    f"{shown.runs_here_reason}",
                    next_step="Run it on a GPU server and add that server in Model catalogue, "
                    "under “Connections”. Or choose another teacher that is allowed.",
                )
            ]
        missing = self._missing(teacher)
        return [missing] if missing else []

    def _scoring_problems(
        self, teacher: ModelEntry, student: ModelEntry, spec: DistilSpec
    ) -> list[DistilProblem]:
        """What on-policy distillation needs besides a teacher that can answer the test."""
        if spec.run.target.kind is TargetKind.LOCAL_APPLE:
            return [
                DistilProblem(
                    code="distill.on_policy_needs_gpu_server",
                    detail="On-policy distillation does not work on a Mac.",
                    next_step=INSTEAD + "choose a GPU server to train on.",
                )
            ]
        # The one of a server that answers the test is not enough: the trainer loads the weights.
        if missing := self._missing(teacher):
            return [missing]
        if self._missing(student):  # `_student_problems` says it.
            return []
        problem = shared_problem(self.catalogue, self.own.base_of(teacher), student)
        return [problem] if problem else []

    def _student_problems(
        self,
        spec: DistilSpec,
        student: ModelEntry,
        project_id: str,
        line_id: str,
        target: ComputeTarget,
    ) -> list[DistilProblem]:
        decision = self._decision(student.id, Purpose.BASE, project_id, line_id)
        problems = []
        if not decision.allowed:
            problems.append(
                DistilProblem(
                    code=f"catalogue.{decision.code.value}",
                    detail=decision.reason,
                    next_step=decision.next_step,
                )
            )
        elif spec.run.base_model.commit != student.revision:
            problems.append(_other_commit(student))
        elif missing := self._missing(student, to_train=True):
            problems.append(missing)
        size = student.parameters.value
        if (
            target.id == LOCAL_TARGET_ID
            and best_gpu(target) is None
            and (size is None or size > SMALL_MODEL)
        ):
            problem = next((gpu for gpu in target.gpus if gpu.problem), None)
            problems.append(
                DistilProblem(
                    code="distill.no_gpu",
                    detail=(problem.problem if problem else None)
                    or f"This computer has no GPU that can train {student.name}.",
                    next_step=(problem.next_step if problem else None)
                    or "Add a GPU server under Compute, and choose it here.",
                )
            )
        return problems

    def _others(
        self,
        choice: Distillation,
        teacher: ModelEntry,
        student: ModelEntry,
        project_id: str,
        line_id: str,
    ) -> list[DistilModelOption]:
        """Teachers that run here or have a connection, the largest first. Models of a provider do not say how
        large they are, and come before open ones that are smaller than the student."""
        size = student.parameters.value or 0
        able = [
            option
            for option in self.teachers(project_id, line_id)
            if option.id not in (teacher.id, student.id)
            and option.blocked_reason is None
            and (
                option.place is Place.CONNECTION
                or (
                    option.place is Place.THIS_COMPUTER
                    and option.runs_here in (RunsHere.YES, RunsHere.PERHAPS)
                )
            )
            and (option.parameters is None or option.parameters > size)
            and (not choice.is_on_policy or self._knows_the_words(option.id, student))
        ]
        able.sort(key=lambda option: (option.parameters is not None, -(option.parameters or 0)))
        return able[:ALTERNATIVES]

    def _knows_the_words(self, teacher_id: str, student: ModelEntry) -> bool:
        """Only a model whose files are here can be compared."""
        teacher = self.catalogue.get_model(teacher_id)
        if teacher.kind is ModelKind.HOSTED:
            return False
        try:
            return shared_problem(self.catalogue, self.own.base_of(teacher), student) is None
        except CatalogueError:
            return False


@dataclass(frozen=True, slots=True, kw_only=True)
class Share:
    """One teacher with its part of the prompts."""

    line: TeacherOfRun
    model: ModelEntry
    shown: DistilModelOption
    route: ModelRoute
    sizes: Sizes
    problems: list[DistilProblem]

    @property
    def is_locked(self) -> bool:
        """Its licence or a rule says no. Everything else can be repaired by the person who
        starts the run, so it stops the start."""
        return self.shown.blocked_reason is not None

    @property
    def works(self) -> bool:
        return self.sizes.count > 0 and not self.is_locked


def _cases_for(share: Share, choice: Distillation, test_set: TestSet) -> int:
    return sum(
        part.cases for part in test_set.slices if choice.teacher_for(part.name).id == share.line.id
    )


def _not_tested(
    choice: Distillation, shares: Sequence[Share], test_set: TestSet
) -> list[DistilProblem]:
    """A teacher that no case tells anything about would be paid without a test (DST-2)."""
    return [
        DistilProblem(
            code="distill.teacher_not_tested",
            detail=f"The test set “{test_set.name}” has no case about {one.line.subject}, so nobody "
            f"can say whether {one.model.name} is better there than the untuned student.",
            next_step="Add such cases under Evaluation, with the same names of categories. Or "
            "give its prompts to another teacher.",
        )
        for one in shares
        if not _cases_for(one, choice, test_set)
    ]


def _about_the_table(
    everybody: Sequence[Share], choice: Distillation, test_set: TestSet | None
) -> list[str]:
    warnings = [
        f"{one.model.name} cannot be a teacher now, so {prompts_in_words(one.sizes.count)} about "
        f"{one.line.subject} {'gets' if one.sizes.count == 1 else 'get'} no answer. "
        f"{one.problems[0].detail} {one.problems[0].next_step}"
        for one in everybody
        if one.is_locked and one.sizes.count
    ]
    idle = [one for one in everybody if not one.sizes.count]
    warnings += [
        f"No prompt of this run is about {one.line.subject}, so {one.model.name} has nothing to do."
        for one in idle
    ]
    if test_set is not None:
        tested = {same_category(part.name) for part in test_set.slices if part.cases}
        missing = [
            name
            for one in everybody
            if one.works and _cases_for(one, choice, test_set)  # Else it cannot start anyway.
            for name in one.line.categories
            if same_category(name) not in tested
        ]
        if missing:
            warnings.append(
                f"The test set has no case about {names_of(missing)}, so the report cannot say how "
                "good the student gets there."
            )
    return warnings


def _cost_of(estimate: TeacherEstimate) -> CostRange:
    return range_of(estimate.low, estimate.high, estimate.basis)


def _does_not_fit(choice: Distillation, training: Estimate) -> DistilProblem:
    next_step = training.suggestion.text if training.suggestion else "Choose a smaller student."
    detail = training.headline
    if choice.is_on_policy:
        detail = f"Teacher and student have to be on the GPU at the same time. {detail}"
        next_step += (
            " Or learn from written answers: then the student has the GPU for itself while it "
            "trains."
        )
    return DistilProblem(code=NO_ROOM_FOR_BOTH, detail=detail, next_step=next_step)


def _other_commit(model: ModelEntry) -> DistilProblem:
    return DistilProblem(
        code="distill.other_commit",
        detail=f"The run file names another version of {model.name} than the catalogue has.",
        next_step="Make the same choices on the screen, to use the version of the catalogue.",
    )


def _warnings(
    spec: DistilSpec,
    shares: Sequence[Share],
    student: ModelEntry,
    sizes: Sizes,
    training: Estimate | None,
) -> list[str]:
    """What to know before a start, and what stops nobody."""
    choice = spec.distillation
    # The teacher of a repair is the student itself, before any tuning.
    warnings = []
    if choice.repairs is None:
        warnings = [note for one in shares for note in _about_the_size(one.model, student)]
    if sizes.count < FEW_PROMPTS:
        warnings.append(
            f"{prompts_in_words(sizes.count)} {'is' if sizes.count == 1 else 'are'} few. With "
            f"fewer than {FEW_PROMPTS}, the student sees too little of the task, and may only "
            "learn these answers by heart. Add more prompts if you can."
        )
    limit = spec.run.stages[0].settings.max_length
    if choice.is_on_policy:
        warnings += _about_on_policy(spec, sizes, limit)
        return [
            *warnings,
            *_about_the_training(training, "Nobody can say yet what this run costs."),
        ]
    for one in shares:
        window = one.model.context_length.value
        shown = one.sizes.longest_with_passage if choice.show_passages else one.sizes.longest_tokens
        if window is not None and shown + choice.longest_answer > window:
            warnings.append(
                f"The longest prompt needs about {shown:,} tokens, and with the answer that is "
                f"more than the {window:,} that {one.model.name} takes. Prompts that are too long "
                "get no answer, and are listed."
            )
    if sizes.longest_tokens + choice.longest_answer > limit:
        warnings.append(
            f"A row can be longer than the {limit:,} tokens that the training reads. Its end is "
            "then cut off. Shorten the longest answer, or raise the longest row in the settings "
            "of the training."
        )
    return [*warnings, *_about_the_training(training, "The sum holds only the teacher.")]


def _about_the_training(training: Estimate | None, so: str) -> list[str]:
    if training is None:
        return [f"Memory, time and cost of the training are not known. {so}"]
    return list(training.warnings)


def _about_on_policy(spec: DistilSpec, sizes: Sizes, limit: int) -> list[str]:
    choice, settings = spec.distillation, spec.run.stages[0].settings
    warnings = []
    if sizes.passage_tokens:
        warnings.append(
            "Neither the student nor the teacher sees the passages that these prompts cite. Use "
            "prompts that hold their passage when the answers have to come from documents."
        )
    if sizes.longest_tokens + choice.longest_answer > limit:
        warnings.append(
            f"The longest prompt and an answer of {choice.longest_answer:,} tokens can be longer "
            f"than the {limit:,} tokens that the training reads. Prompts that are too long are "
            "left out. Shorten the longest answer, or raise the longest row in the settings of "
            "the training."
        )
    if settings.epochs > 1:
        warnings.append(
            f"The student writes new answers in each of the {settings.epochs:g} passes over the "
            "prompts, so each pass takes as long as the first."
        )
    return warnings


def _about_the_size(teacher: ModelEntry, student: ModelEntry) -> list[str]:
    if teacher.id == student.id:
        return [
            f"Teacher and student are the same model, {teacher.name}. A student rarely gets "
            "better than its teacher, so choose a larger teacher."
        ]
    large, small = teacher.parameters.value, student.parameters.value
    if large is None or small is None or small < large:
        return []
    how = "as large as" if small == large else "larger than"
    return [
        f"The student {student.name} is {how} the teacher {teacher.name}. Distillation pays "
        "when a small model takes the place of a larger one. Here you would not save anything "
        "when it runs."
    ]
