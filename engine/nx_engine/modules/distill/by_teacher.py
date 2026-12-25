"""What each of several teachers did in each of its categories, and what that cost (DST-13).

The results come from the tests of the run, and the tokens and prices from the answers that are
kept with it. A GPU that is paid by the hour has no price for one category. Its hours are in the
cost of all teachers together.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress

from nx_engine.contracts.cost import Cost
from nx_engine.contracts.distill import load_distil_file, same_category
from nx_engine.contracts.evaluation import Evaluation, EvaluationError, EvaluationRun, SliceResult
from nx_engine.core import registry
from nx_engine.core.types import BigInt

from .answers import Answers, PartOfTheAnswers
from .gap import DistilScore, score_of
from .models import RunRow
from .money import Answer
from .several import TeacherOfRun, teachers_of
from .spent import DistilSpent, test_of


class DistilTeacherResult(Answer):
    """One teacher in one category."""

    category: str | None
    """None for prompts without a category."""
    prompts: int
    answers: int
    """That it was asked for."""
    kept: int
    input_tokens: BigInt
    output_tokens: BigInt
    cost_micros: BigInt | None
    """None when a price is missing, and for a GPU that is paid by the hour."""
    currency: str | None
    teacher: DistilScore | None
    """In the test cases of this category. None when the test set has none."""
    untuned: DistilScore | None
    student: DistilScore | None
    """After its training."""


class DistilTeacherReport(Answer):
    model_id: str
    name: str
    for_the_rest: bool
    left_out: str | None
    """Why it did nothing."""
    test_run_id: str | None
    test: DistilSpent
    """What its test cost, before anything else."""
    categories: list[DistilTeacherResult]


def report_of_each(row: RunRow, answers: Answers) -> list[DistilTeacherReport]:
    """Nothing for a run with one teacher."""
    if not row.teachers:
        return []
    evaluation, cost = registry.get(Evaluation), registry.get(Cost)
    choice = load_distil_file(row.run_file).distillation
    parts = answers.by_category(row.id, row.prompt_set_id)
    before = _parts(evaluation, row.student_test_id)
    after = _parts(evaluation, row.final_test_id)
    # A category with test cases counts too, when no prompt of the run has it.
    names: dict[str, str | None] = {
        **{same_category(part.category or ""): part.category for part in parts},
        **{key: part.name for key, part in before.items()},
    }

    def of(teacher: TeacherOfRun) -> DistilTeacherReport:
        mine = _parts(evaluation, teacher.test_id)
        found = []
        for key, name in names.items():
            if choice.teacher_for(name).id != teacher.id:
                continue
            part = next(
                (it for it in parts if same_category(it.category or "") == key), PartOfTheAnswers()
            )
            found.append(
                DistilTeacherResult(
                    category=name,
                    prompts=part.prompts,
                    answers=part.asked,
                    kept=part.kept,
                    input_tokens=part.input_tokens,
                    output_tokens=part.output_tokens,
                    cost_micros=part.cost_micros,
                    currency=part.currency,
                    teacher=_score(mine.get(key)),
                    untuned=_score(before.get(key)),
                    student=_score(after.get(key)),
                )
            )
        return DistilTeacherReport(
            model_id=teacher.id,
            name=teacher.name,
            for_the_rest=teacher.for_the_rest,
            left_out=teacher.left_out,
            test_run_id=teacher.test_id,
            test=test_of(cost, teacher.id, teacher.test_id),
            categories=sorted(found, key=lambda one: (one.category is None, one.category or "")),
        )

    return [of(teacher) for teacher in teachers_of(row)]


def _score(part: SliceResult | None) -> DistilScore | None:
    return None if part is None else score_of(part.score)


def _parts(evaluation: Evaluation, run_id: str | None) -> Mapping[str, SliceResult]:
    """By the key of the category."""
    run: EvaluationRun | None = None
    if run_id is not None:
        with suppress(EvaluationError):  # Somebody deleted it.
            run = evaluation.get_run(run_id)
    if run is None:
        return {}
    return {same_category(part.name): part for part in run.slices if part.score.cases}
