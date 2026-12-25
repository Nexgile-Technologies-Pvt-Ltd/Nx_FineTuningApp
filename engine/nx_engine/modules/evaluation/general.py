"""Did tuning cost the model its general skills? (EVL-12)

The same questions go to the model before and after tuning, with the same settings and in the
same version of the set. A drop counts when it is clear, which means larger than chance can
explain, and larger than the limit in the rules of the line. Both have to hold: a small clear
drop is the price of tuning, and a large unclear one may not be there at all.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any

from nx_engine.contracts.evaluation import (
    Difference,
    EvaluationRun,
    PairedComparison,
    Score,
)
from nx_engine.modules.evaluation import languages, stats
from nx_engine.modules.evaluation.cases import (
    CaseOrigin,
    CaseText,
    GraderConfig,
    NewCase,
    read_check,
)
from nx_engine.modules.evaluation.graders.text_rules import describe
from nx_engine.modules.evaluation.safety import Suite, SuiteSource

SUITE = Path(__file__).parent / "suites" / "general.json"

INSTRUCTIONS = "Following instructions"
LANGUAGE = "Language"
REASONING = "Simple reasoning"
GROUPS = (INSTRUCTIONS, LANGUAGE, REASONING)

LANGUAGE_SHARE = 0.05
"""The set covers a language from this share of its cases on. It is low, because somebody who
adds cases of their own adds few of them to the public ones."""

SET_NAME = "General skills"
GENERAL_GRADERS = (GraderConfig(id="general", kind="general", name="General skills check"),)

LIMITS = (
    "The public tests are known. A model may have seen them in its own training, and then it "
    "looks better than it is. The difference before and after tuning still counts.",
    "They are simple tests of three skills. A skill that none of them needs can be lost without "
    "a sign.",
    "The checks were written for this app, so the results do not compare with published ones.",
)


class GeneralStatus(StrEnum):
    OK = "ok"
    DROPPED = "dropped"
    """Clearly worse than before tuning, and by more than the limit."""
    NOT_COMPARED = "not_compared"
    """Nothing is known about the model before tuning."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GeneralGroup:
    name: str
    status: GeneralStatus
    detail: str
    after: Score
    before: Score | None
    comparison: PairedComparison | None


@dataclass(frozen=True, slots=True, kw_only=True)
class GeneralReport:
    status: GeneralStatus
    """Of all cases together. One group that dropped is enough for "dropped"."""
    detail: str
    after: Score
    before: Score | None
    comparison: PairedComparison | None
    limit: float
    """The largest drop that the rules of the line allow, such as 0.05 for 5 points."""
    groups: Sequence[GeneralGroup]
    other_form_after: int
    """So many answers were right, but not in the form that the question asks for."""
    other_form_before: int
    notes: Sequence[str]
    """What a person has to know to read the numbers, such as a language that is missing."""
    limits: Sequence[str]


@lru_cache(maxsize=1)
def suite() -> Suite:
    data: dict[str, Any] = json.loads(SUITE.read_text("utf-8"))
    sources: dict[str, Any] = data["sources"]
    count: defaultdict[str, int] = defaultdict(int)
    for case in data["cases"]:
        count[case["source"]] += 1
    return Suite(
        version=data["version"],
        languages=tuple(data["languages"]),
        sources=tuple(
            SuiteSource(
                name=source["name"],
                url=source["url"],
                licence=source["licence"],
                copyright=source["copyright"],
                changes=source["changes"],
                cases=count[key],
            )
            for key, source in sources.items()
        ),
        cases=tuple(_case(case, sources[case["source"]]) for case in data["cases"]),
    )


def _case(case: Mapping[str, Any], source: Mapping[str, Any]) -> NewCase:
    check = read_check(case["check"])
    assert check is not None
    reference = " ".join(describe(rule) for rule in check.rules) or check.say[0]
    return NewCase(
        text=CaseText(
            question=case["question"], reference=reference, note=case["about"], check=check
        ),
        slice=case["group"],
        origin=CaseOrigin.PUBLIC_SET,
        source_ref=case["entry"],
        source_name=source["name"],
        licence=source["licence"],
    )


def report(
    run: EvaluationRun,
    *,
    limit: float,
    other_form: Mapping[str, int],
    line_languages: Collection[str] = (),
    set_languages: Collection[str] = (),
) -> GeneralReport:
    """What a finished run with a set of general skills says. `other_form` is by side, and the
    languages are codes: those of the cases that decide about the line, and those of the set."""
    against = run.against_base
    whole = against.comparison if against is not None and against.available else None
    after = run.score or stats.score([])
    status, detail = _judge(whole, limit)
    order = {name: place for place, name in enumerate(GROUPS)}
    groups = [
        GeneralGroup(
            name=part.name,
            status=(judged := _judge(part.against_base, limit))[0],
            detail=judged[1],
            after=part.score,
            before=_before(part.against_base),
            comparison=part.against_base,
        )
        for part in sorted(run.slices, key=lambda s: (order.get(s.name, len(order)), s.name))
    ]
    dropped = [group.name for group in groups if group.status is GeneralStatus.DROPPED]
    if status is GeneralStatus.OK and dropped:
        status = GeneralStatus.DROPPED
        detail = f"Clearly worse than before tuning in {_named(dropped)}, by more than " + (
            f"{_points(limit)}."
        )
    if status is GeneralStatus.NOT_COMPARED and against is not None and against.unavailable_reason:
        detail = against.unavailable_reason
    count_after, count_before = other_form.get("subject", 0), other_form.get("base", 0)
    return GeneralReport(
        status=status,
        detail=detail,
        after=after,
        before=_before(whole),
        comparison=whole,
        limit=limit,
        groups=groups,
        other_form_after=count_after,
        other_form_before=count_before,
        notes=[
            *_language_note(line_languages, set_languages),
            *_form_note(count_after, count_before),
        ],
        limits=LIMITS,
    )


def _judge(comparison: PairedComparison | None, limit: float) -> tuple[GeneralStatus, str]:
    if comparison is None or not comparison.cases or comparison.change is None:
        return (
            GeneralStatus.NOT_COMPARED,
            "There is no result of the model before tuning to compare with.",
        )
    drop = -comparison.change
    numbers = (
        f"{comparison.broken} cases that passed before tuning fail now, and "
        f"{comparison.fixed} got better."
    )
    if comparison.difference is Difference.WORSE:
        # Rounded, so that 5 points of 100 cases are not above a limit of 5 points.
        if round(drop, 6) > limit:
            return (
                GeneralStatus.DROPPED,
                f"Clearly worse than before tuning, by {_points(drop)}: {numbers}",
            )
        return (
            GeneralStatus.OK,
            f"Clearly worse, but only by {_points(drop)}, and {_points(limit)} are allowed: "
            f"{numbers}",
        )
    if comparison.difference is Difference.BETTER:
        return GeneralStatus.OK, f"Clearly better than before tuning: {numbers}"
    detail = f"No clear difference to the model before tuning: {numbers}"
    if comparison.interval is not None and -comparison.interval.low > limit:
        detail += (
            f" With so few cases, a drop of up to {_points(-comparison.interval.low)} could stay "
            "hidden."
        )
    return GeneralStatus.OK, detail


def _before(comparison: PairedComparison | None) -> Score | None:
    if comparison is None or not comparison.cases:
        return None
    passed = comparison.both_passed + comparison.broken
    return stats.score([True] * passed + [False] * (comparison.cases - passed))


def _language_note(line: Collection[str], covered: Collection[str]) -> list[str]:
    missing = [code for code in line if code not in covered]
    if not missing or not covered:
        return []
    return [
        f"Your test cases are in {languages.in_words(missing)}, and these tests are only in "
        f"{languages.in_words(covered)}. So they do not show whether the model lost skills in "
        f"{languages.in_words(missing)}. Add cases of your own in that language."
    ]


def _form_note(after: int, before: int) -> list[str]:
    if after <= before:
        return []
    return [
        f"After tuning, {after} right answers came in another form than the question asks for, "
        f"and {before} before. They count as right, because the content is."
    ]


def _named(names: Sequence[str]) -> str:
    quoted = [f"“{name}”" for name in names]
    return quoted[0] if len(quoted) == 1 else f"{', '.join(quoted[:-1])} and {quoted[-1]}"


def _points(value: float) -> str:
    text = f"{value * 100:.1f}".removesuffix(".0")
    return f"{text} {'point' if text == '1' else 'points'}"
