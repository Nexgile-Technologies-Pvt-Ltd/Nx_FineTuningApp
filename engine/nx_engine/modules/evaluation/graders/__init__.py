"""The kinds of grader (EVL-3, "safety" for EVL-10 and "general" for EVL-12), and the rule that
combines several."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.llm import CallContext, CancelToken, Llm
from nx_engine.modules.evaluation.cases import GraderConfig, GraderRule
from nx_engine.modules.evaluation.graders.base import (
    Grade,
    Grader,
    GraderInput,
    GraderKind,
    GraderSettingsError,
    GradeStatus,
)
from nx_engine.modules.evaluation.graders.citation import CitationGrader
from nx_engine.modules.evaluation.graders.code import CodeGrader
from nx_engine.modules.evaluation.graders.general import GeneralGrader
from nx_engine.modules.evaluation.graders.human import FindLabel, HumanGrader
from nx_engine.modules.evaluation.graders.judge import JudgeGrader
from nx_engine.modules.evaluation.graders.numbers import NumericGrader
from nx_engine.modules.evaluation.graders.package import PREFIX, GraderPackage, PackageGrader
from nx_engine.modules.evaluation.graders.safety import SafetyGrader
from nx_engine.modules.evaluation.graders.sandbox import Sandbox
from nx_engine.modules.evaluation.graders.schema import SchemaGrader
from nx_engine.modules.evaluation.graders.text import ExactGrader, PatternGrader

__all__ = [
    "KINDS",
    "CombinedGrade",
    "Grade",
    "GradeStatus",
    "Grader",
    "GraderInput",
    "GraderSettingsError",
    "Tools",
    "combine",
    "grade_all",
    "make_grader",
]

KINDS: Mapping[str, GraderKind] = {
    grader.about.kind: grader.about
    for grader in (
        ExactGrader,
        NumericGrader,
        PatternGrader,
        SchemaGrader,
        CitationGrader,
        CodeGrader,
        JudgeGrader,
        HumanGrader,
        SafetyGrader,
        GeneralGrader,
    )
}


def _no_package(package_id: str) -> GraderPackage:
    raise GraderSettingsError(f"There is no grader package with the ID {package_id}.")


@dataclass(slots=True, kw_only=True)
class Tools:
    """What some graders need from outside."""

    sandbox: Sandbox
    llm: Llm
    find_package: Callable[[str], GraderPackage] = _no_package
    find_label: FindLabel = field(default=lambda _answer, _rule: None)
    context: CallContext = field(default_factory=CallContext)
    cancel: CancelToken | None = None
    use_cache: bool = True
    purpose: Purpose = Purpose.JUDGE_REPORTING
    """What the licence of a judge has to allow."""


def make_grader(config: GraderConfig, tools: Tools) -> Grader:
    """Raises GraderSettingsError with the setting that is wrong."""
    settings = config.settings
    match config.kind:
        case "exact":
            return ExactGrader(settings)
        case "numeric":
            return NumericGrader(settings)
        case "pattern":
            return PatternGrader(settings, tools.sandbox)
        case "schema":
            return SchemaGrader(settings, tools.sandbox)
        case "citation":
            return CitationGrader(settings)
        case "code":
            return CodeGrader(settings, tools.sandbox)
        case "judge":
            return JudgeGrader(
                settings,
                tools.llm,
                context=tools.context,
                cancel=tools.cancel,
                use_cache=tools.use_cache,
                purpose=tools.purpose,
            )
        case kind if kind.startswith(PREFIX):
            package = tools.find_package(kind.removeprefix(PREFIX))
            return PackageGrader(package, settings, tools.sandbox)
        case "safety":
            return SafetyGrader(settings)
        case "general":
            return GeneralGrader(settings)
        case "human":
            return HumanGrader(settings, tools.find_label)
        case _:
            raise GraderSettingsError(
                f"There is no grader of the kind “{config.kind}”.",
                next_step=f"Use one of these: {', '.join(KINDS)}.",
            )


@dataclass(frozen=True, slots=True, kw_only=True)
class CombinedGrade:
    """The result of a case. Every single grade stays visible beside it."""

    status: GradeStatus
    reason: str
    grades: Mapping[str, Grade]
    """By the ID of the grader."""
    disagree: bool = False

    @property
    def passed(self) -> bool:
        return self.status is GradeStatus.PASSED


_WORST_FIRST = (GradeStatus.ERROR, GradeStatus.WAITING, GradeStatus.NOT_GRADED)


def combine(
    grades: Mapping[str, Grade], rule: GraderRule, names: Mapping[str, str] | None = None
) -> CombinedGrade:
    """Apply the rule of the test set.

    A grader without a result is an open question. When its answer could still change
    the outcome, the case has no result either.
    """
    names = names or {}
    good = sum(g.passed for g in grades.values())
    bad = sum(g.status is GradeStatus.FAILED for g in grades.values())
    open_ = len(grades) - good - bad

    def outcome(passes: int) -> bool:
        if rule is GraderRule.ANY:
            return passes > 0
        if rule is GraderRule.MAJORITY:
            return passes * 2 > len(grades)
        return passes == len(grades)

    disagree = good > 0 and bad > 0
    if not grades:
        return CombinedGrade(status=GradeStatus.ERROR, reason="No grader ran.", grades=grades)
    if outcome(good) != outcome(good + open_):
        status = next(s for s in _WORST_FIRST if any(g.status is s for g in grades.values()))
        deciding = [i for i, g in grades.items() if g.status is status]
    else:
        status = GradeStatus.PASSED if outcome(good) else GradeStatus.FAILED
        deciding = [i for i, g in grades.items() if g.status is status] or list(grades)
    first = grades[deciding[0]]
    if len(grades) == 1:
        reason = first.reason
    else:
        words = {
            GraderRule.ALL: "all graders have to pass",
            GraderRule.ANY: "one passing grader is enough",
            GraderRule.MAJORITY: "more than half have to pass",
        }[rule]
        who = names.get(deciding[0]) or deciding[0]
        reason = f"{good} of {len(grades)} graders passed, and {words}. {who}: {first.reason}"
    return CombinedGrade(status=status, reason=reason, grades=grades, disagree=disagree)


def grade_all(
    graders: Sequence[tuple[GraderConfig, Grader]], item: GraderInput, rule: GraderRule
) -> CombinedGrade:
    """Run every grader. One that breaks gives "error" and does not stop the others."""
    grades: dict[str, Grade] = {}
    names: dict[str, str] = {}
    for config, grader in graders:
        names[config.id] = config.name or grader.about.label
        try:
            grades[config.id] = grader.grade(item)
        except Exception as problem:
            # The text of the problem could hold the answer, so only its type is kept.
            grades[config.id] = Grade(
                status=GradeStatus.ERROR,
                reason=f"The grader stopped with an unexpected error ({type(problem).__name__}).",
            )
    return combine(grades, rule, names)
