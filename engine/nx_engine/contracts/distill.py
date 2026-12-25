"""What the `distill` module offers the other modules: small models that learn from a teacher.

Owner: dev12 (E13).

A distillation is one run with several steps: test the teacher and the untuned student, let the
teacher answer the prompts, filter the answers into a dataset version, train the student with the
normal trainer, and compare. It starts from one file, with the same format `nx.run/v1` as every
other run. Two things are different in it:

* the dataset of its stage is empty, because the teacher has not written it yet, and
* it has a section `distillation` with the teacher, the prompts and the budget.

There are two ways to learn. With `written_answers` the teacher writes the dataset. With
`on_policy` the dataset holds only the questions: the student writes the answers itself during the
training, and the teacher says for each word how it would have gone on.

    spec = load_distil_file(text)               # raises RunFileError and names each wrong field
    run = registry.get(Distill).launch(spec, project_id=project_id, line_id=line_id)

When the answers or the questions are a frozen dataset version, `DistilSpec.with_dataset` makes the
`RunSpec` that `training` gets.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, Self, runtime_checkable

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    model_validator,
)

from nx_engine.contracts.catalogue import Catalogue, LicenceDecision, Purpose
from nx_engine.contracts.datasets import RowPurpose
from nx_engine.contracts.fit import OverrideReason
from nx_engine.contracts.pricing import Money
from nx_engine.contracts.registry import (
    GateEvidence,
    GateKind,
    GateRequest,
    GateSubject,
    Registry,
)
from nx_engine.contracts.security import Actor
from nx_engine.contracts.training import (
    BaseModelRef,
    Commit,
    DatasetRef,
    Digest,
    FieldProblem,
    Method,
    Number,
    RunFileError,
    RunSpec,
    Stage,
    StartFrom,
    Teacher,
    Text,
    dump_run_file,
    field_problems,
    load_run_file,
    parse_run_spec,
)

DISTIL_CHANGED = "distill.run.changed"
"""The topic when a distillation takes a step or ends, with `run_id`, `line_id`, `project_id`,
`state` and `step`. It can come more than once for the same step."""

WRITTEN_ANSWERS = "written_answers"
ON_POLICY = "on_policy"

ON_POLICY_STAGE = "distil_on_policy"
QUESTION_ROWS = "question"


def on_policy_is_there() -> bool:
    """Whether the trainer and the datasets of this version of the app know on-policy
    distillation."""
    # TODO(#117): always true when dev111 (#14) and dev24 (#11) have taken over their part.
    return ON_POLICY_STAGE in {method.value for method in Method} and QUESTION_ROWS in {
        purpose.value for purpose in RowPurpose
    }


MAX_ANSWERS_PER_PROMPT = 8
MAX_ON_POLICY_TEACHERS = 4
"""A run of `training` has four stages at most, and each teacher needs its own."""
MAX_EXPERT_WEIGHT = 20


class DistillError(Exception):
    """Every error names a stable code, a plain sentence and a next step."""

    code = "distill.error"
    status = 422
    next_step = "Try again. If it happens again, open the distillation and look at its steps."

    def __init__(
        self,
        detail: str,
        *,
        code: str | None = None,
        next_step: str | None = None,
        status: int | None = None,
    ) -> None:
        super().__init__(detail)
        self.detail = detail
        if code is not None:
            self.code = code
        if next_step is not None:
            self.next_step = next_step
        if status is not None:
            self.status = status


class DistilRunNotFoundError(DistillError):
    code = "distill.run_not_found"
    status = 404
    next_step = "Go back to the list of distillations and choose one that is there."


class PromptSetNotFoundError(DistillError):
    code = "distill.prompt_set_not_found"
    status = 404
    next_step = "Choose the prompts again."


# --------------------------------------------------------------------------------------
# 1. The run file
# --------------------------------------------------------------------------------------


class _Part(BaseModel):
    """Part of the run file. Unknown fields are refused, so a typing mistake cannot pass."""

    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class OwnTeacher(_Part):
    """What a version of the model registry is made of. Its ID means nothing in another workspace,
    and it can go, so the file says it too."""

    name: Text
    base: BaseModelRef
    adapter: StartFrom | None = None
    """None for a whole model. Then it can write answers, and cannot score those of the student."""


class TeacherChoice(_Part):
    id: Text
    """The ID in the catalogue, or of a version in the model registry."""

    commit: Commit | None = None
    """The fixed version of open weights. None for a hosted model, which has none, and for a version
    of the registry, which never changes."""

    own: OwnTeacher | None = Field(default=None, exclude_if=lambda own: own is None)
    """Only for a version of the registry."""


class CategoryTeacher(_Part):
    """One line of the table that sends categories to their own teachers."""

    categories: Annotated[tuple[Text, ...], Field(min_length=1, max_length=200)]
    """As they stand at the prompts. Case and spaces make no difference."""

    teacher: TeacherChoice


def same_category(name: str) -> str:
    """Two names of a category mean the same when this is equal."""
    return " ".join(name.split()).casefold()


class PromptChoice(_Part):
    set_id: Text
    digest: Digest
    """Over the texts of all prompts in the set, so that a changed set is noticed."""

    use: Annotated[int, Field(ge=1)]
    """How many prompts of the set the teacher answers. Fewer than all of them is a sample, which
    `seed` chooses. A larger sample contains the smaller one."""

    categories: tuple[Text, ...] = ()
    """Only prompts of these categories. Empty means every prompt of the set."""


class BudgetChoice(_Part):
    amount: Annotated[str, Field(pattern=r"^\d{1,9}(\.\d{1,6})?$")]
    """With a decimal point, such as "25.00". It covers the teacher and the training."""

    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]

    @property
    def money(self) -> Money:
        return Money.from_decimal(Decimal(self.amount), self.currency)


class ExpertRows(_Part):
    """Rows of a frozen dataset version that the student learns from beside the answers of the
    teacher. Where both answer the same prompt, the row of the expert is used."""

    version_id: Text
    digest: Digest
    every_row: StrictBool = False
    """False takes the rows that a person wrote, edited or accepted in the app. True takes every
    training row, for a dataset that experts wrote or checked somewhere else."""

    weight: Annotated[StrictInt, Field(ge=1, le=MAX_EXPERT_WEIGHT)] = 1
    """How many times the student sees each of these rows in one pass over the data. A row of
    the teacher is seen once."""


class OrdinaryRun(_Part):
    """An ordinary fine-tune to compare the student with: the same model and the same settings,
    trained on answers that people wrote. It answers whether a teacher was needed at all."""

    version_id: Text
    """A frozen dataset version with such answers."""

    digest: Digest


class AnswerChecks(_Part):
    """What an answer has to pass besides the fixed checks: refusals, repeats and test data."""

    judge_id: Text | None = None
    """The model that compares each answer with the passages it cites. Without one, the app
    compares only numbers, dates and names."""

    longer_than_experts: Annotated[Number, Field(ge=1, le=100)] | None = 3.0
    """An answer may have at most this many times the characters of a long expert row. Long means
    that 90 % of the expert rows are shorter. None sets no such limit."""


class Repair(_Part):
    """This run wins back general skills that an earlier distillation cost. The student goes on
    from that version (`start_from` of the run file), and its teacher is the model that it was
    before any tuning. The expert rows are then those of the task, so that it is not forgotten."""

    run_id: Text
    """The earlier distillation."""

    version_id: Text
    """The version that came out of it."""


class OnPolicy(_Part):
    """How the student and its teacher are compared, word by word. docs/decisions/E13.5.md says
    where the defaults come from."""

    divergence: Literal["reverse_kl", "forward_kl", "jensen_shannon"] = "reverse_kl"
    """`reverse_kl`: the student learns to leave out what the teacher would not say.
    `forward_kl`: it learns to cover everything that the teacher could say. `jensen_shannon` is
    half of both."""

    teacher_bits: Literal[16, 8, 4] = 16
    """For each weight of the teacher. Fewer bits need less memory, and make it less exact."""


_ON_POLICY_VALUES: Mapping[str, Any] = {
    "on_policy": {},
    "temperature": 1.0,
    "show_passages": False,
}
"""What a run file with `method: on_policy` means when it does not say it."""


class Distillation(_Part):
    """The section `distillation` of a run file."""

    method: Literal["written_answers", "on_policy"] = "written_answers"
    """`written_answers`: the student learns from texts that the teacher wrote. `on_policy`: the
    student writes, and the teacher scores each word."""

    teacher: TeacherChoice
    """Every prompt whose category is not in `teachers`, and every one without a category."""

    prompts: PromptChoice
    budget: BudgetChoice
    teachers: Annotated[tuple[CategoryTeacher, ...], Field(max_length=20)] = Field(
        default=(), exclude_if=lambda teachers: not teachers
    )
    """The teachers of single categories. A prompt has one category at most, so one line at most
    fits it. A file without this has one teacher, so its digest stays what it was."""

    answers_per_prompt: Annotated[int, Field(ge=1, le=MAX_ANSWERS_PER_PROMPT)] = 1
    longest_answer: Annotated[int, Field(ge=16, le=32_768)] = 1024
    """Tokens. An answer that does not end before this limit is left out. With `on_policy` the
    student stops there, and learns from what it has written."""

    temperature: Annotated[Number, Field(ge=0, le=2)] = 0.0
    """0 always takes the most likely word. Several answers to one prompt need more than 0. With
    `on_policy` it is the one of the student, more than 0, and 1 when nobody says anything."""

    keep_reasoning: StrictBool = False
    """Whether the student also learns the reasoning steps that the teacher shows."""

    show_passages: StrictBool = True
    """The teacher sees the passage that a prompt cites. The student never does, unless the
    passage is part of the prompt. With `on_policy` both read the same text, so it is false."""

    minimum_gap: Annotated[Number, Field(ge=0, le=100)] = 5.0
    """Points. So much better than the untuned student the teacher has to be on the test set, or
    the run stops before it asks the teacher for answers."""

    experts: ExpertRows | None = None
    checks: AnswerChecks = AnswerChecks()
    ordinary: OrdinaryRun | None = None
    """None trains only the student, so the report cannot say whether it needed a teacher."""

    on_policy: OnPolicy | None = Field(default=None, exclude_if=lambda value: value is None)
    """Only for `on_policy`. A file of the other method does not have it, so its digest stays what
    it was."""

    general_skills: StrictBool = Field(default=False, exclude_if=lambda value: not value)
    """Also test the general skills of the student against those that it had before any tuning. A
    file without this has no such test, so its digest stays what it was."""

    repairs: Repair | None = Field(default=None, exclude_if=lambda value: value is None)
    """Only for a run that wins back general skills."""

    @property
    def is_on_policy(self) -> bool:
        return self.method == ON_POLICY

    @property
    def all_teachers(self) -> tuple[TeacherChoice, ...]:
        """Each one once. The first is the one for everything that the table does not name."""
        found = {one.id: one for one in (self.teacher, *(line.teacher for line in self.teachers))}
        return tuple(found.values())

    def teacher_for(self, category: str | None) -> TeacherChoice:
        """The written rule: the line of the table with this category, and otherwise `teacher`."""
        if category is not None:
            wanted = same_category(category)
            for line in self.teachers:
                if any(same_category(name) == wanted for name in line.categories):
                    return line.teacher
        return self.teacher

    @model_validator(mode="after")
    def _one_teacher_for_each_category(self) -> Self:
        if not self.teachers:
            return self
        if self.repairs is not None:
            raise ValueError(
                "teachers must be empty for a run with 'repairs', because only the model from "
                "before any tuning knows what was lost"
            )
        seen: dict[str, str] = {}
        for line in self.teachers:
            for name in line.categories:
                if (key := same_category(name)) in seen:
                    raise ValueError(f"teachers names the category “{name}” twice")
                seen[key] = name
        for one in (self.teacher, *(line.teacher for line in self.teachers)):
            if one != next(it for it in self.all_teachers if it.id == one.id):
                raise ValueError(f"teachers names two versions of {one.id}")
        if self.is_on_policy and len(self.all_teachers) > MAX_ON_POLICY_TEACHERS:
            raise ValueError(
                f"with the method 'on_policy' there can be {MAX_ON_POLICY_TEACHERS} teachers at "
                "most, because each one needs a stage of the training"
            )
        return self

    @model_validator(mode="after")
    def _repairs_something(self) -> Self:
        if self.repairs is None:
            return self
        wrong = {
            "method must be 'written_answers', because the student also learns rows of its task": (
                self.is_on_policy
            ),
            "general_skills must be true, because the report compares them": (
                not self.general_skills
            ),
            "ordinary must be empty, because the student is compared with itself": (
                self.ordinary is not None
            ),
            "checks.longer_than_experts must be empty, because answers to general questions have "
            "another length than those of the task": self.checks.longer_than_experts is not None,
        }
        if found := [problem for problem, is_wrong in wrong.items() if is_wrong]:
            raise ValueError(f"for a run with 'repairs', {'; '.join(found)}")
        return self

    @model_validator(mode="before")
    @classmethod
    def _defaults_of_the_method(cls, data: Any) -> Any:
        if isinstance(data, Mapping) and data.get("method") == ON_POLICY:
            return {**_ON_POLICY_VALUES, **data}
        return data

    @model_validator(mode="after")
    def _belongs_to_the_method(self) -> Self:
        if not self.is_on_policy:
            if self.on_policy is not None:
                raise ValueError("on_policy has no meaning for the method 'written_answers'")
            return self
        if self.on_policy is None:
            raise ValueError("on_policy is needed for the method 'on_policy'")
        wrong = {
            "teacher.commit is needed, because the trainer loads the weights of the teacher": any(
                one.commit is None and one.own is None for one in self.all_teachers
            ),
            "teacher.own.adapter is needed, because the trainer loads a model of your own only as "
            "an adapter on its base model": any(
                one.own is not None and one.own.adapter is None for one in self.all_teachers
            ),
            "answers_per_prompt must be 1, because the student writes one answer in each pass": (
                self.answers_per_prompt != 1
            ),
            "temperature must be more than 0, because the student has to try different words": (
                self.temperature == 0
            ),
            "keep_reasoning must be false, because the teacher writes nothing": self.keep_reasoning,
            "show_passages must be false, because the teacher reads what the student reads": (
                self.show_passages
            ),
            "experts must be empty, because only questions are used": self.experts is not None,
            "checks.judge_id must be empty, because there are no answers to check": (
                self.checks.judge_id is not None
            ),
        }
        if found := [problem for problem, is_wrong in wrong.items() if is_wrong]:
            raise ValueError(f"for the method 'on_policy', {'; '.join(found)}")
        return self

    @model_validator(mode="after")
    def _samples_differ(self) -> Self:
        if self.answers_per_prompt > 1 and self.temperature == 0:
            raise ValueError(
                "temperature must be more than 0 for several answers to one prompt, because "
                "they would all be the same"
            )
        return self


_NO_DATASET = DatasetRef(version_id="not-written-yet", digest="0" * 64)
_NOT_THERE = (
    "is not possible yet, because the trainer of this version of the app cannot learn this way. "
    "Use written_answers"
)


def _stage_method(distillation: Distillation) -> str:
    return ON_POLICY_STAGE if distillation.is_on_policy else Method.SFT.value


def _teacher_of_the_stage(distillation: Distillation, teacher: TeacherChoice) -> dict[str, Any]:
    """The same choices, in the words of `training`."""
    assert distillation.on_policy is not None
    own = teacher.own
    model: dict[str, Any] = {"model": {"id": teacher.id, "commit": teacher.commit}}
    if own is not None and own.adapter is not None:
        model = {
            "model": own.base.model_dump(mode="json"),
            "adapter": own.adapter.model_dump(mode="json"),
        }
    return {
        **model,
        "weights_bits": distillation.on_policy.teacher_bits,
        "divergence": distillation.on_policy.divergence,
        "temperature": distillation.temperature,
        "longest_answer": distillation.longest_answer,
    }


@dataclass(frozen=True, slots=True, kw_only=True)
class DistilSpec:
    """Everything somebody chose for one distillation."""

    run: RunSpec
    """The training part. Its dataset is a placeholder, and nobody else should read it."""

    distillation: Distillation

    @classmethod
    def build(cls, distillation: Distillation, **training: Any) -> DistilSpec:
        """Put a spec together. `training` holds the fields of the run file besides `stages`, and
        `settings` for its one stage. Raises `RunFileError`."""
        settings = training.pop("settings", {})
        method = _stage_method(distillation)
        return cls.parse(
            {
                "schema": "nx.run/v1",
                **training,
                "stages": [{"method": method, "dataset": None, "settings": settings}],
                "distillation": distillation.model_dump(mode="json"),
            }
        )

    @classmethod
    def parse(cls, data: Mapping[str, Any]) -> DistilSpec:
        """Check the fields of a file. Raises `RunFileError` with the name of each wrong one."""
        rest = dict(data)
        section = rest.pop("distillation", None)
        problems: list[FieldProblem] = []
        distillation = None
        if not isinstance(section, Mapping):
            problems.append(FieldProblem("distillation", "is missing"))
        else:
            try:
                distillation = Distillation.model_validate(dict(section))
            except ValidationError as error:
                problems += [
                    FieldProblem(f"distillation.{found.field}".rstrip("."), found.problem)
                    for found in field_problems(error)
                ]
        stages = rest.get("stages")
        if not isinstance(stages, Sequence) or len(stages) != 1 or not isinstance(stages[0], dict):
            problems.append(FieldProblem("stages", "needs exactly one stage"))
            raise RunFileError(problems)
        stage = dict(stages[0])
        if stage.pop("dataset", None) is not None:
            problems.append(
                FieldProblem(
                    "stages[0].dataset",
                    "must be empty, because the dataset is made during the run",
                )
            )
        if stage.pop("teacher", None) is not None:
            problems.append(
                FieldProblem("stages[0].teacher", "must be in the section `distillation`")
            )
        if distillation is not None:
            method = _stage_method(distillation)
            if stage.get("method", method) != method:
                problems.append(FieldProblem("stages[0].method", f"must be {method}"))
            stage["method"] = method
            if distillation.is_on_policy:
                if not on_policy_is_there():
                    problems.append(FieldProblem("distillation.method", _NOT_THERE))
                    raise RunFileError(problems)
                stage["teacher"] = _teacher_of_the_stage(distillation, distillation.teacher)
        rest["stages"] = [{**stage, "dataset": _NO_DATASET.model_dump()}]
        try:
            run = parse_run_spec(rest)
        except RunFileError as error:
            raise RunFileError(
                [*problems, *error.problems], code=error.code, next_step=error.next_step
            ) from None
        if problems or distillation is None:
            raise RunFileError(problems)
        return cls(run=run, distillation=distillation)

    def dump(self) -> str:
        """The text of the run file. Every field is written, with its value of today."""
        data = yaml.safe_load(dump_run_file(self.run))
        data["stages"][0]["dataset"] = None
        data["stages"][0].pop("teacher", None)
        data["distillation"] = self.distillation.model_dump(mode="json")
        return yaml.safe_dump(
            data, sort_keys=False, allow_unicode=True, default_flow_style=False, width=1000
        )

    @property
    def digest(self) -> str:
        """The same for two files that make the same choices, whatever their layout."""
        return "sha256:" + hashlib.sha256(self.dump().encode()).hexdigest()

    def with_dataset(self, dataset: DatasetRef) -> RunSpec:
        """The run file for `training`, on the dataset version that holds the answers, or only the
        questions."""
        return self._with_stages(self.run.stages[0].model_copy(update={"dataset": dataset}))

    def with_questions(self, questions: Mapping[str, DatasetRef]) -> RunSpec:
        """The same for on-policy distillation with several teachers: one dataset version for each,
        by its ID. They score one after the other, so only one of them needs room on the GPU. A
        teacher without questions is left out."""
        first = self.run.stages[0].model_dump(mode="json")
        return self._with_stages(
            *(
                Stage.model_validate(
                    {
                        **first,
                        "dataset": questions[teacher.id].model_dump(mode="json"),
                        "teacher": _teacher_of_the_stage(self.distillation, teacher),
                    }
                )
                for teacher in self.distillation.all_teachers
                if teacher.id in questions
            )
        )

    def _with_stages(self, *stages: Stage) -> RunSpec:
        changes: dict[str, Any] = {"stages": stages}
        if "distillation" in RunSpec.model_fields:
            # TODO(#14): dev111 adds this field, so that the file still names the teacher.
            changes["distillation"] = self.distillation.model_dump(mode="json")
        return self.run.model_copy(update=changes)


def ordinary_run_of(spec: DistilSpec) -> RunSpec | None:
    """The run file of the ordinary fine-tune. It differs from the one of the student only in its
    dataset, its name, and in that it has no teacher."""
    chosen = spec.distillation.ordinary
    if chosen is None:
        return None
    dataset = DatasetRef(version_id=chosen.version_id, digest=chosen.digest)
    stage = Stage(method=Method.SFT, dataset=dataset, settings=spec.run.stages[0].settings)
    name = f"Ordinary fine-tune beside {spec.run.name}"[:200]
    return spec.run.model_copy(update={"stages": (stage,), "name": name})


def load_distil_file(source: str | bytes | Path) -> DistilSpec:
    """Read a run file with a section `distillation`. Raises `RunFileError`.

    `training` reads the text first, so that the same rules hold here: no secrets, no repeated
    fields and no tricks of YAML. It names no field when the text itself is the problem.
    """
    raw = source.read_bytes() if isinstance(source, Path) else source
    try:
        load_run_file(raw)
    except RunFileError as error:
        if any(not found.field or found.field.startswith("line ") for found in error.problems):
            raise
    text = raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw
    return DistilSpec.parse(yaml.safe_load(text))


def is_distil_file(source: str) -> bool:
    """Whether this text belongs here, and not to the launch screen of `training`. A file that
    already names its dataset is an ordinary training, wherever the answers came from."""
    try:
        data = yaml.safe_load(source)
    except yaml.YAMLError:
        return False
    if not isinstance(data, dict) or data.get("distillation") is None:
        return False
    stages = data.get("stages")
    first = stages[0] if isinstance(stages, list) and stages else None
    return not (isinstance(first, dict) and first.get("dataset"))


# --------------------------------------------------------------------------------------
# 2. A run
# --------------------------------------------------------------------------------------


class DistilStep(StrEnum):
    TEST = "test"
    """The teacher and the untuned student answer the test set."""

    ANSWERS = "answers"
    """The teacher answers the prompts. An on-policy run does not have this step."""

    DATASET = "dataset"
    """The answers are filtered, mixed with expert rows and frozen. For an on-policy run, the
    questions are."""

    TRAINING = "training"
    REPORT = "report"
    """The student is tested and compared."""


class DistilState(StrEnum):
    """The job states of docs/architecture.md."""

    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    """Somebody paused it, or it waits for an answer. `reason` and `next_step` say which."""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_final(self) -> bool:
        return self in (DistilState.SUCCEEDED, DistilState.FAILED, DistilState.CANCELLED)


class DistilTestOutcome(StrEnum):
    """What the test of teacher and untuned student says about the rest of the run."""

    PASSED = "passed"
    """The teacher is clearly better, and by enough."""

    STUDENT_GOOD_ENOUGH = "student_good_enough"
    """The untuned student already passes the rules of the model line."""

    TEACHER_FAILS = "teacher_fails"
    """The teacher itself does not reach the floor. Nobody can overrule this."""

    GAP_TOO_SMALL = "gap_too_small"
    NOT_ENOUGH_CASES = "not_enough_cases"
    """The test set is too small to see a gap of this size."""

    SOME_CATEGORIES = "some_categories"
    """Better on the whole, and clearly worse in a category that the prompts have too."""

    INCOMPLETE = "incomplete"
    """Too many cases ended in an error, so the scores say nothing."""

    @property
    def can_be_overruled(self) -> bool:
        return self not in (
            DistilTestOutcome.PASSED,
            DistilTestOutcome.TEACHER_FAILS,
            DistilTestOutcome.INCOMPLETE,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class DistilOverride:
    """A named person goes on although the test says "no", until a date. The same rules hold as
    for a "no" of the fit check: a reason, a last day, and it stays on the record.

    It counts for the same teacher and student in this model line, and only against this
    outcome. Another "no" needs another decision."""

    id: str
    line_id: str
    run_id: str
    """The distillation that it was recorded for."""

    teacher_id: str
    student_id: str
    overrules: DistilTestOutcome
    approver: str
    kind: OverrideReason
    reason: str
    created_at: datetime
    ends_on: date
    """The last day on which it counts, in UTC."""

    closed_at: datetime | None = None
    closed_because: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class DistilRun:
    id: str
    project_id: str
    line_id: str
    name: str
    spec: DistilSpec
    state: DistilState
    step: DistilStep
    code: str | None = None
    """A stable name for `reason`."""

    reason: str | None = None
    next_step: str | None = None
    dataset_version_id: str | None = None
    """The version with the answers of the teacher and the expert rows. It is a draft until the
    run has reached its step `training`."""

    training_run_id: str | None = None
    teacher_test_id: str | None = None
    """The run of `evaluation` that tested the teacher."""

    student_test_id: str | None = None
    """The one that tested the student before any training."""

    test_outcome: DistilTestOutcome | None = None
    version_id: str | None = None
    """The version in the registry that the student became."""

    final_test_id: str | None = None
    """The run of `evaluation` that tested it, on the same cases as the first two tests."""

    ordinary_run_id: str | None = None
    """The training of the ordinary fine-tune that the student is compared with."""

    general_test_id: str | None = None
    """The run of `evaluation` that tested general skills of the version, before and after."""

    created_at: datetime
    ended_at: datetime | None = None
    sample: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ForgottenTexts:
    prompts: int
    answers: int


@runtime_checkable
class Distill(Protocol):
    """The interface. `nx_engine.fakes.distill.FakeDistill` is a working stand-in."""

    def launch(self, spec: DistilSpec, *, project_id: str, line_id: str) -> DistilRun:
        """Check the plan once more and start. Raises `DistillError`, or the error of the module
        that refuses it, such as the licence gate or the fit check."""
        ...

    def get_run(self, run_id: str) -> DistilRun:
        """Raises `DistilRunNotFoundError`."""
        ...

    def list_runs(self, line_id: str) -> Sequence[DistilRun]:
        """Newest first."""
        ...

    def cancel(self, run_id: str) -> DistilRun:
        """Stop the step that runs now. What was paid for stays, such as answers."""
        ...

    def overrides(self, line_id: str) -> Sequence[DistilOverride]:
        """Who overruled the test of a teacher in this model line, ended ones too, the newest
        first. For the evidence pack."""
        ...

    def forget_texts(
        self,
        project_id: str,
        document_ids: Collection[str],
        name: re.Pattern[str] | None = None,
        *,
        reason: str,
        actor: Actor | None = None,
    ) -> ForgottenTexts:
        """Delete the text of every prompt that cites one of these documents or holds the name, of
        every answer to such a prompt, and of every other answer that holds the name (MON-9).

        Lengths, costs and digests stay, so the reports of old runs keep their numbers. Prompts
        that lost a text cannot be used for a new run. Raises `DistillError` with the code
        `distill.run_needs_texts` while a run is under way that needs one of them. Nothing is
        deleted then."""
        ...


def may_score(
    spec: RunSpec,
    *,
    project_id: str,
    line_id: str,
    catalogue: Catalogue,
    versions: Registry,
) -> GateRequest | None:
    """What a person sees before a model scores the answers of another one in its training (REG-4).
    None for a run without a teacher.

    `training` asks this at each start, and `distill` asks before its own runs: the same kind, the
    same model line, and the same teachers in the same versions. So one yes counts in both places,
    and nobody is asked twice.
    """
    subjects: dict[str, GateSubject] = {}
    evidence: dict[str, GateEvidence] = {}
    for stage in spec.stages:
        if stage.teacher is None:
            continue
        subject, terms = _scores(stage.teacher, project_id, line_id, catalogue, versions)
        subjects[subject.id] = subject
        evidence[subject.id] = GateEvidence(
            label=f"Licence of {subject.name}",
            value=terms.reason,
            is_ok=terms.allowed,
            screen_path=f"/catalogue/models/{terms.model_id}",
        )
    if not subjects:
        return None
    student = catalogue.get_model(spec.base_model.id).name
    teachers = " and ".join(one.name for one in subjects.values())
    return GateRequest(
        kind=GateKind.TEACHER,
        project_id=project_id,
        line_id=line_id,
        title=f"Let {teachers} score the answers of {student} in its training",
        subjects=tuple(subjects.values()),
        evidence=(*evidence.values(), GateEvidence(label="First run", value=spec.name)),
        screen_path=f"/training?line={line_id}",
    )


def _scores(
    teacher: Teacher, project_id: str, line_id: str, catalogue: Catalogue, versions: Registry
) -> tuple[GateSubject, LicenceDecision]:
    def terms_of(model_id: str) -> LicenceDecision:
        return catalogue.licence_check(
            model_id, Purpose.TEACHER, project_id=project_id, line_id=line_id, only_look=True
        )

    model, adapter = teacher.model, teacher.adapter
    if adapter is None:
        name = catalogue.get_model(model.id).name
        return GateSubject(type="model", id=model.id, name=name, version=model.commit), terms_of(
            model.id
        )
    own = versions.find_by_run(adapter.run_id)
    if own is None:
        # A run that nobody has registered yet. Its adapter is what teaches.
        name = f"the adapter of run {adapter.run_id}"
        subject = GateSubject(
            type="run", id=adapter.run_id, name=name, version=adapter.adapter_digest
        )
        return subject, terms_of(model.id)
    terms = terms_of(own.id)
    version = terms.terms_version or "unknown"
    name = catalogue.get_model(own.id).name
    return GateSubject(type="model", id=own.id, name=name, version=version), terms
