"""Several teachers in one run, each for its own categories (DST-13).

The run file has the table: a line for each group of categories with its teacher, and one teacher
for everything else. A prompt has one category at most, so one teacher at most answers it.

* All of them get the same test set. Each one counts only in the cases of its own categories, so
  together they are compared with the student like one teacher.
* They work one after the other. So a computer that has room for only one of them is enough.
* A teacher that its licence locks is left out with its categories. The others go on.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from pydantic import BaseModel, ConfigDict

from nx_engine.contracts.distill import Distillation
from nx_engine.contracts.evaluation import (
    Difference,
    EvaluationRun,
    Interval,
    PairedComparison,
    Performance,
    RunComparison,
    Score,
)

from .closed import CONFIDENCE, PairChange
from .models import RunRow


class TeacherOfRun(BaseModel):
    """One teacher of a run, and what it does there."""

    model_config = ConfigDict(frozen=True)

    id: str
    name: str
    categories: tuple[str, ...] = ()
    """The ones of the table."""
    for_the_rest: bool = True
    """It also answers what the table does not name."""
    prompts: int = 0
    left_out: str | None = None
    """Why it answers nothing: one sentence."""
    test_id: str | None = None
    """The run of `evaluation` with this teacher."""
    dataset_version_id: str | None = None
    """The questions that it scores, in an on-policy run."""

    @property
    def works(self) -> bool:
        return self.prompts > 0 and self.left_out is None

    @property
    def subject(self) -> str:
        """What it is asked about, in words."""
        if not self.categories:
            return "everything else"
        named = names_of(self.categories)
        return f"{named} and everything else" if self.for_the_rest else named


def names_of(categories: Sequence[str]) -> str:
    return listed([f"“{name}”" for name in categories])


def listed(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def lines_of(choice: Distillation) -> dict[str, TeacherOfRun]:
    """Each teacher once with all of its categories, without a name and without prompts yet. The
    one for everything else is the first."""
    found: dict[str, TeacherOfRun] = {
        choice.teacher.id: TeacherOfRun(id=choice.teacher.id, name=choice.teacher.id)
    }
    for line in choice.teachers:
        one = found.get(line.teacher.id) or TeacherOfRun(
            id=line.teacher.id, name=line.teacher.id, for_the_rest=False
        )
        found[one.id] = one.model_copy(update={"categories": one.categories + line.categories})
    return found


def teachers_of(row: RunRow) -> list[TeacherOfRun]:
    """Those of a run, with the work that each of them has. One for most runs."""
    if row.teachers:
        return [TeacherOfRun.model_validate(one) for one in row.teachers]
    return [
        TeacherOfRun(
            id=row.teacher_id,
            name=row.teacher_name,
            prompts=max(1, row.estimate.get("teacher", {}).get("prompts", 1)),
            test_id=row.teacher_test_id,
            dataset_version_id=row.dataset_version_id,
        )
    ]


def working(row: RunRow) -> list[TeacherOfRun]:
    return [one for one in teachers_of(row) if one.works]


def key_for(teacher_ids: Iterable[str]) -> str:
    """Names several teachers together. A decision about their test counts only for them."""
    return " + ".join(sorted(teacher_ids))


def key_of(row: RunRow) -> str:
    return key_for(one.id for one in working(row)) or row.teacher_id


def as_data(teachers: Iterable[TeacherOfRun]) -> list[dict[str, Any]]:
    return [one.model_dump(mode="json") for one in teachers]


def changed(row: RunRow, values: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The value of the column with something new about some teachers, by their ID. Nothing for a
    run with one teacher, because its own columns say it."""
    if not row.teachers:
        return {}
    return {
        "teachers": as_data(
            one.model_copy(update=values.get(one.id, {})) for one in teachers_of(row)
        )
    }


# --- the test ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class AsOne:
    """Several teachers and the student, on the cases for which one of them is there."""

    teacher: EvaluationRun
    """Each category with the result of its own teacher."""
    student: EvaluationRun
    compared: RunComparison
    """The teachers against the student."""
    teacher_of: Mapping[str, str]
    """The name of the teacher of each category of the test set."""


def as_one(
    teachers: Sequence[TeacherOfRun],
    choice: Distillation,
    runs: Mapping[str, EvaluationRun],
    student: EvaluationRun,
    compare: Callable[[str, str], RunComparison],
) -> AsOne:
    """`runs` has the test of every teacher that works. `compare` is the one of `evaluation`."""
    names = {one.id: one.name for one in teachers}
    who = {
        part.name: teacher_id
        for part in student.slices
        if (teacher_id := choice.teacher_for(part.name).id) in runs
    }
    pairs = {teacher_id: compare(run.id, student.id) for teacher_id, run in runs.items()}
    results = {
        teacher_id: {part.name: part for part in run.slices} for teacher_id, run in runs.items()
    }
    first = next(iter(runs.values()))
    return AsOne(
        teacher=replace(
            first,
            slices=tuple(results[one][name] for name, one in who.items() if name in results[one]),
            score=_all_of(
                results[one][name].score for name, one in who.items() if name in results[one]
            ),
            performance=Performance(),
        ),
        student=only(student, who),
        compared=pooled(
            {
                name: found
                for name, one in who.items()
                if (found := pairs[one].slices.get(name)) is not None
            }
        ),
        teacher_of={name: names[one] for name, one in who.items()},
    )


def only(run: EvaluationRun, categories: Iterable[str]) -> EvaluationRun:
    """The same run, as if the test set had only these categories."""
    wanted = set(categories)
    parts = tuple(part for part in run.slices if part.name in wanted)
    if len(parts) == len(run.slices):
        return run
    return replace(run, slices=parts, score=_all_of(part.score for part in parts))


def _all_of(parts: Iterable[Score]) -> Score:
    scores = list(parts)
    cases, passed = sum(one.cases for one in scores), sum(one.passed for one in scores)
    return Score(
        cases=cases,
        passed=passed,
        failed=sum(one.failed for one in scores),
        errors=sum(one.errors for one in scores),
        rate=passed / cases if cases else None,
        interval=None,
    )


def pooled(slices: Mapping[str, PairedComparison]) -> RunComparison:
    """The comparison over all of these categories. No case is in two of them, so the cases that
    one side passed and the other did not add up."""
    parts = list(slices.values())
    cases = sum(one.cases for one in parts)
    whole = PairedComparison(
        difference=Difference.NOT_COMPARABLE,
        cases=cases,
        fixed=sum(one.fixed for one in parts),
        broken=sum(one.broken for one in parts),
        both_passed=sum(one.both_passed for one in parts),
        both_failed=sum(one.both_failed for one in parts),
        change=None,
        interval=None,
        detail="",
    )
    if not cases or any(one.difference is Difference.NOT_COMPARABLE for one in parts):
        return RunComparison(overall=whole, slices=slices)
    low, high = PairChange.of(whole).interval
    difference = Difference.NO_CLEAR_DIFFERENCE
    if low > 0:
        difference = Difference.BETTER
    elif high < 0:
        difference = Difference.WORSE
    return RunComparison(
        overall=replace(
            whole,
            difference=difference,
            change=(whole.fixed - whole.broken) / cases,
            interval=Interval(low=low, high=high, confidence=CONFIDENCE, method="Agresti-Min"),
        ),
        slices=slices,
    )
