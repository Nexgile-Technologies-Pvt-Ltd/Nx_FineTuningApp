"""General skills of a student: before any tuning, after the distillation and after a repair
(DST-12). Nothing here reads, stores or asks a model.

What counts is the change from the model before tuning, and never a fixed floor. A model that was
weak in a skill from the start did not lose it here.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from nx_engine.contracts.evaluation import (
    Assessment,
    Difference,
    EvaluationRun,
    PairedComparison,
    RunComparison,
)

from .gap import MOST_ERRORS, DistilScore, in_words, number, score_of, score_of_run
from .money import Answer

WEAK = 0.5
"""A model that passed less than this before any tuning gets a note about it (proposed)."""


class DistilColumnState(StrEnum):
    """How far one test of a report has got."""

    DONE = "done"
    WORKING = "working"
    """It is trained or tested now, or waits for that. `reason` says which."""
    NOT_POSSIBLE = "not_possible"
    NOT_DONE = "not_done"
    """It was not asked for, or it failed. `reason` says which."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TestUsed:
    """The test set that every model of a report answered."""

    __test__ = False  # it is not a test of pytest

    id: str
    name: str
    version: int


class DistilWhen(StrEnum):
    BEFORE_TUNING = "before_tuning"
    DISTILLED = "distilled"
    REPAIRED = "repaired"


class DistilStages(Answer):
    """One part of a test at every point in time that has a result."""

    name: str | None
    """None for the whole test."""
    scores: dict[DistilWhen, DistilScore]
    since_tuning: dict[DistilWhen, Difference]
    """Against the model before any tuning, case by case."""
    repair_did: Difference | None
    """After the repair against before it."""


class DistilGeneral(Answer):
    """The test of general skills."""

    state: DistilColumnState
    reason: str | None
    """Why there is no result, or what it waits for."""
    next_step: str | None
    test_set_id: str | None
    test_set_name: str | None
    test_set_version: int | None
    headline: str
    whole: DistilStages | None
    skills: list[DistilStages]
    is_lost: bool
    """The newest version is clearly worse than before any tuning, as a whole or in one skill."""
    lost: list[str]
    """The names of these skills."""
    test_run_ids: dict[DistilWhen, str]
    notes: list[str]


class DistilRepairVerdict(StrEnum):
    INCOMPLETE = "incomplete"
    RULES_NOT_PASSED = "rules_not_passed"
    """The repaired student does not pass the rules of its model line on its own task."""
    TASK_WORSE = "task_worse"
    NOT_WON_BACK = "not_won_back"
    PARTLY_WON_BACK = "partly_won_back"
    """Clearly better than before the repair, and still clearly worse than before any tuning."""
    WON_BACK = "won_back"


class DistilRules(Answer):
    """What the rules of the model line say about one test run on the task. It allows no release:
    that needs the full test of the version, with its blind cases."""

    passed: bool
    summary: str


class DistilRepairReport(Answer):
    """A student before and after its repair, on its task and in general skills."""

    is_final: bool
    verdict: DistilRepairVerdict | None
    """None while something is still under way."""
    headline: str
    detail: str
    next_step: str
    first_run_id: str
    versions: dict[DistilWhen, str]
    """In the model registry. Both stay there, and nobody chooses one of them by itself."""
    test_set_id: str
    test_set_name: str
    test_set_version: int
    task: DistilStages
    categories: list[DistilStages]
    rules: dict[DistilWhen, DistilRules]
    test_run_ids: dict[DistilWhen, str]
    general: DistilGeneral


# --- general skills ------------------------------------------------------------------------------


def not_there(
    state: DistilColumnState,
    reason: str,
    next_step: str | None = None,
    *,
    test: TestUsed | None = None,
    runs: Mapping[DistilWhen, str] | None = None,
) -> DistilGeneral:
    return DistilGeneral(
        state=state,
        reason=reason,
        next_step=next_step,
        test_set_id=test.id if test else None,
        test_set_name=test.name if test else None,
        test_set_version=test.version if test else None,
        headline=reason,
        whole=None,
        skills=[],
        is_lost=False,
        lost=[],
        test_run_ids=dict(runs or {}),
        notes=[],
    )


def general_of(
    test: TestUsed,
    distilled: EvaluationRun,
    repaired: EvaluationRun | None = None,
    repair_did: RunComparison | None = None,
) -> DistilGeneral:
    """Of one finished test, or of two when there was a repair."""
    runs = {DistilWhen.DISTILLED: distilled}
    if repaired is not None:
        runs[DistilWhen.REPAIRED] = repaired
    ids = {when: run.id for when, run in runs.items()}
    newest = repaired or distilled
    base = newest.against_base
    if base is None or not base.available or base.comparison is None:
        why = None if base is None else base.unavailable_reason
        return not_there(
            DistilColumnState.NOT_DONE,
            f"The model before tuning has no result. {why or ''}".strip(),
            "Open the test run under Evaluation, look at the reason, then test again there.",
            test=test,
            runs=ids,
        )
    whole = _whole(runs, repair_did)
    skills = [_skill(name, runs, repair_did) for name in _names(newest)]
    last = DistilWhen.REPAIRED if repaired is not None else DistilWhen.DISTILLED
    lost = [
        one.name
        for one in skills
        if one.name is not None and one.since_tuning.get(last) is Difference.WORSE
    ]
    is_lost = bool(lost) or whole.since_tuning.get(last) is Difference.WORSE
    return DistilGeneral(
        state=DistilColumnState.DONE,
        reason=None,
        next_step=None,
        test_set_id=test.id,
        test_set_name=test.name,
        test_set_version=test.version,
        headline=_headline(whole, last, lost, base.comparison),
        whole=whole,
        skills=skills,
        is_lost=is_lost,
        lost=lost,
        test_run_ids=ids,
        notes=_about_the_start(whole, skills),
    )


def _names(run: EvaluationRun) -> list[str]:
    return [part.name for part in run.slices if part.score.cases]


def _whole(
    runs: Mapping[DistilWhen, EvaluationRun], repair_did: RunComparison | None
) -> DistilStages:
    scores: dict[DistilWhen, DistilScore] = {}
    since: dict[DistilWhen, Difference] = {}
    for when, run in runs.items():
        base = run.against_base
        if base is not None and base.reference_score is not None and base.reference_score.cases:
            scores[DistilWhen.BEFORE_TUNING] = score_of(base.reference_score)
        if base is not None and base.comparison is not None:
            since[when] = base.comparison.difference
        scores[when] = score_of_run(run)
    return DistilStages(
        name=None,
        scores=scores,
        since_tuning=since,
        repair_did=None if repair_did is None else repair_did.overall.difference,
    )


def _skill(
    name: str, runs: Mapping[DistilWhen, EvaluationRun], repair_did: RunComparison | None
) -> DistilStages:
    scores: dict[DistilWhen, DistilScore] = {}
    since: dict[DistilWhen, Difference] = {}
    for when, run in runs.items():
        part = next((one for one in run.slices if one.name == name and one.score.cases), None)
        if part is None:
            continue
        if part.against_base is not None and part.against_base.cases:
            scores[DistilWhen.BEFORE_TUNING] = _score_before(part.against_base)
            since[when] = part.against_base.difference
        scores[when] = score_of(part.score)
    did = None if repair_did is None else repair_did.slices.get(name)
    return DistilStages(
        name=name,
        scores=scores,
        since_tuning=since,
        repair_did=None if did is None else did.difference,
    )


def _score_before(compared: PairedComparison) -> DistilScore:
    """`evaluation` gives the model before tuning no score of its own for each skill, and says for
    each case which of the two passed."""
    passed = compared.both_passed + compared.broken
    return DistilScore(cases=compared.cases, passed=passed, errors=0, rate=passed / compared.cases)


def _headline(
    whole: DistilStages, last: DistilWhen, lost: list[str], compared: PairedComparison
) -> str:
    change = _from_to(whole, DistilWhen.BEFORE_TUNING, last)
    if whole.since_tuning.get(last) is Difference.WORSE:
        return f"General skills dropped {change}."
    if lost:
        names = ", ".join(f"“{name}”" for name in lost)
        return f"General skills dropped in {names}. All together went {change}."
    if whole.since_tuning.get(last) is Difference.BETTER:
        return f"General skills got better, {change}."
    return f"No clear drop in general skills: {change}. {compared.detail}".strip()


def _from_to(stages: DistilStages, first: DistilWhen, last: DistilWhen) -> str:
    before, after = stages.scores.get(first), stages.scores.get(last)
    if before is None or after is None:
        return ""
    return f"from {number(before.rate)}% to {number(after.rate)}%"


def _about_the_start(whole: DistilStages, skills: list[DistilStages]) -> list[str]:
    """Bad general skills after tuning are no fault of the tuning when they were bad before."""

    def is_weak(stages: DistilStages) -> bool:
        before = stages.scores.get(DistilWhen.BEFORE_TUNING)
        return before is not None and before.rate < WEAK

    weak = [one for one in skills if is_weak(one)]
    if not weak and not is_weak(whole):
        return []
    where = (
        ", ".join(
            f"“{one.name}” ({number(one.scores[DistilWhen.BEFORE_TUNING].rate)}%)" for one in weak
        )
        or "this test"
    )
    return [
        f"The model was weak before any tuning in {where}. The comparison starts from there, so "
        "only a change since then counts."
    ]


# --- the repair ----------------------------------------------------------------------------------


NOTHING_CHOSEN = (
    "Nothing was chosen for you. Both versions are in the model registry, and the one that you "
    "release needs its own full test, as every version."
)


def task_of(
    runs: Mapping[DistilWhen, EvaluationRun],
    since_tuning: Mapping[DistilWhen, RunComparison],
    repair_did: RunComparison | None,
) -> tuple[DistilStages, list[DistilStages]]:
    """The task as a whole, and each of its categories when there is more than one."""
    whole = DistilStages(
        name=None,
        scores={when: score_of_run(run) for when, run in runs.items()},
        since_tuning={when: found.overall.difference for when, found in since_tuning.items()},
        repair_did=None if repair_did is None else repair_did.overall.difference,
    )
    newest = runs.get(DistilWhen.REPAIRED) or runs[DistilWhen.DISTILLED]
    names = _names(newest)
    if len(names) < 2:
        return whole, []
    categories = []
    for name in names:
        did = None if repair_did is None else repair_did.slices.get(name)
        categories.append(
            DistilStages(
                name=name,
                scores={
                    when: score_of(part.score)
                    for when, run in runs.items()
                    for part in run.slices
                    if part.name == name and part.score.cases
                },
                since_tuning={
                    when: found.slices[name].difference
                    for when, found in since_tuning.items()
                    if name in found.slices
                },
                repair_did=None if did is None else did.difference,
            )
        )
    return whole, categories


def rules_of(assessment: Assessment | None) -> DistilRules | None:
    if assessment is None:
        return None
    return DistilRules(passed=assessment.passed, summary=assessment.summary)


def judge_the_repair(
    task: DistilStages, general: DistilGeneral, rules: Mapping[DistilWhen, DistilRules]
) -> DistilRepairVerdict:
    """Bad news comes first."""
    after = task.scores[DistilWhen.REPAIRED]
    of_the_skills = None if general.whole is None else general.whole.scores[DistilWhen.REPAIRED]
    if (
        any(
            score is None or not score.cases or score.errors > MOST_ERRORS * score.cases
            for score in (after, of_the_skills)
        )
        or task.repair_did is Difference.NOT_COMPARABLE
    ):
        return DistilRepairVerdict.INCOMPLETE
    assert general.whole is not None
    its = rules.get(DistilWhen.REPAIRED)
    if its is None or not its.passed:
        return DistilRepairVerdict.RULES_NOT_PASSED
    if task.repair_did is Difference.WORSE:
        return DistilRepairVerdict.TASK_WORSE
    is_better = general.whole.repair_did is Difference.BETTER or any(
        one.repair_did is Difference.BETTER for one in general.skills
    )
    if not is_better:
        return DistilRepairVerdict.NOT_WON_BACK
    return DistilRepairVerdict.PARTLY_WON_BACK if general.is_lost else DistilRepairVerdict.WON_BACK


def repair_report_of(
    test: TestUsed,
    *,
    first_run_id: str,
    versions: Mapping[DistilWhen, str],
    test_run_ids: Mapping[DistilWhen, str],
    runs: Mapping[DistilWhen, EvaluationRun],
    since_tuning: Mapping[DistilWhen, RunComparison],
    repair_did: RunComparison | None,
    general: DistilGeneral,
    rules: Mapping[DistilWhen, DistilRules],
    happens_now: str,
) -> DistilRepairReport:
    """`runs` are the finished tests of the task. There is a verdict as soon as both tests of the
    repaired student have ended, and `happens_now` stands there until then."""
    task, categories = task_of(runs, since_tuning, repair_did)
    verdict, words = None, (happens_now, "", "")
    if DistilWhen.REPAIRED in runs and general.state is not DistilColumnState.WORKING:
        verdict = judge_the_repair(task, general, rules)
        words = words_of_the_repair(verdict, task, general, rules)
    return DistilRepairReport(
        is_final=verdict is not None,
        verdict=verdict,
        headline=words[0],
        detail=words[1],
        next_step=words[2],
        first_run_id=first_run_id,
        versions=dict(versions),
        test_set_id=test.id,
        test_set_name=test.name,
        test_set_version=test.version,
        task=task,
        categories=categories,
        rules=dict(rules),
        test_run_ids=dict(test_run_ids),
        general=general,
    )


def words_of_the_repair(
    verdict: DistilRepairVerdict,
    task: DistilStages,
    general: DistilGeneral,
    rules: Mapping[DistilWhen, DistilRules],
) -> tuple[str, str, str]:
    """The headline, the numbers behind it, and the next best step."""
    on_the_task = _numbers("On its task", task)
    in_general = "" if general.whole is None else _numbers("In general skills", general.whole)
    detail = " ".join(part for part in (on_the_task, in_general) if part)
    match verdict:
        case DistilRepairVerdict.INCOMPLETE:
            return (
                "The tests say nothing yet.",
                general.reason or "Too many answers ended in an error, or the tests differ.",
                "Open the test runs under Evaluation, look at the reason, then test again.",
            )
        case DistilRepairVerdict.RULES_NOT_PASSED:
            its, first = rules.get(DistilWhen.REPAIRED), rules.get(DistilWhen.DISTILLED)
            why = its.summary if its else "The rules of this model line cannot be read."
            before = (
                " Before the repair it did not pass them either."
                if first is not None and not first.passed
                else ""
            )
            return (
                "The repaired student does not pass the rules of this model line.",
                f"{why}{before} {detail}",
                "Keep the version from before the repair, or repair it again with more rows of its "
                f"task. {NOTHING_CHOSEN}",
            )
        case DistilRepairVerdict.TASK_WORSE:
            won = (
                "It won back general skills, and it"
                if general.whole is not None and general.whole.repair_did is Difference.BETTER
                else "It"
            )
            return (
                f"The repair cost the student a part of its task. {won} "
                f"went {_from_to(task, DistilWhen.DISTILLED, DistilWhen.REPAIRED)} there.",
                detail,
                f"Look at both, and decide which one you need. {NOTHING_CHOSEN}",
            )
        case DistilRepairVerdict.NOT_WON_BACK:
            return (
                "The repair did not clearly win back general skills.",
                detail,
                "Use more or other general prompts, or more passes over them. Keep the version "
                f"from before the repair until then. {NOTHING_CHOSEN}",
            )
        case DistilRepairVerdict.PARTLY_WON_BACK:
            return (
                "The repair won back a part of the general skills, and did not clearly harm the task.",
                detail,
                f"Repair the new version once more if the rest matters to you. {NOTHING_CHOSEN}",
            )
        case DistilRepairVerdict.WON_BACK:
            return (
                "The repair won back the general skills, and did not clearly harm the task.",
                detail,
                f"Test the new version in full, and release it if it passes. {NOTHING_CHOSEN}",
            )


def _numbers(where: str, stages: DistilStages) -> str:
    names = {
        DistilWhen.BEFORE_TUNING: "before any tuning",
        DistilWhen.DISTILLED: "after the distillation",
        DistilWhen.REPAIRED: "after the repair",
    }
    parts = [
        f"{in_words(stages.scores[when])} {name}"
        for when, name in names.items()
        if when in stages.scores
    ]
    return f"{where} it passed {', '.join(parts)}." if parts else ""
