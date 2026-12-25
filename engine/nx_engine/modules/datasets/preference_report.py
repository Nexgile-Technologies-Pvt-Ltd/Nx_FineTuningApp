"""What preference rows can teach a model, and what is wrong with them (DAT-2).

Everything here is counted from the rows alone, so the stand-in for `datasets` uses it too.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace

from nx_engine.contracts.datasets import Mistake, PreferenceReport, RowOrigin, Split
from nx_engine.modules.datasets.answers import length_of, why_same

# From this difference of the average lengths on, the report warns (proposed).
LENGTH_APART = 0.2
# With fewer pairs that teach something, no training run starts (proposed).
FEWEST_PAIRS = 10
# Amazon recommends at least this many for its models. See docs/decisions/E11.4.md.
FEW_PAIRS = 1_000
# With a larger part of pairs that teach nothing, no training run starts (proposed).
MOST_ALIKE = 0.5


@dataclass(frozen=True, slots=True, kw_only=True)
class Pair:
    """What the report needs to know about a preference row."""

    better: str
    worse: str
    split: Split
    # Who wrote the better answer.
    written_by: RowOrigin
    reason: str | None
    mistake: Mistake | None
    harmful: bool
    # A judge or a person looked at it.
    judged: bool


def make_report(version_id: str, pairs: Iterable[Pair], *, over_limit: int = 0) -> PreferenceReport:
    count = to_train = alike = better = worse = harmful = without_reason = not_judged = 0
    writers: Counter[RowOrigin] = Counter()
    mistakes: Counter[Mistake] = Counter()
    for pair in pairs:
        count += 1
        same = why_same(pair.better, pair.worse) is not None
        alike += same
        to_train += pair.split is Split.TRAIN and not same
        better += length_of(pair.better)
        worse += length_of(pair.worse)
        writers[pair.written_by] += 1
        if pair.mistake is not None:
            mistakes[pair.mistake] += 1
        harmful += pair.harmful
        without_reason += pair.reason is None
        not_judged += not pair.judged
    report = PreferenceReport(
        version_id=version_id,
        pairs=count,
        to_train=to_train,
        alike=alike,
        chosen_length=better / count if count else 0.0,
        rejected_length=worse / count if count else 0.0,
        chosen_by=dict(writers),
        mistakes=dict(mistakes),
        harmful=harmful,
        without_reason=without_reason,
        not_judged=not_judged,
        over_limit=over_limit,
        warnings=(),
    )
    problem, next_step = _problem(report)
    return replace(report, warnings=tuple(_warnings(report)), problem=problem, next_step=next_step)


def _pairs(count: int) -> str:
    return "1 pair" if count == 1 else f"{count:,} pairs"


def _problem(report: PreferenceReport) -> tuple[str | None, str | None]:
    """Why no training run can start with these pairs, and what to do."""
    if not report.pairs:
        return None, None
    if report.alike / report.pairs > MOST_ALIKE:
        return (
            f"In {report.alike:,} of {_pairs(report.pairs)}, both answers say the same. The model "
            "would learn layout and length, and not what is right.",
            "Leave these pairs out, or give them a worse answer that has a mistake.",
        )
    if report.to_train < FEWEST_PAIRS:
        there = "1 pair is" if report.to_train == 1 else f"{report.to_train:,} pairs are"
        return (
            f"Only {there} there to train on. Preference tuning needs at least {FEWEST_PAIRS}.",
            "Add more pairs of a better and a worse answer.",
        )
    return None, None


def _warnings(report: PreferenceReport) -> list[str]:
    if not report.pairs:
        return []
    out = []
    if abs(report.longer) > LENGTH_APART:
        what = "longer" if report.longer > 0 else "shorter"
        out.append(
            f"The better answers are {abs(report.longer):.0%} {what} than the worse ones on "
            f"average. The model can learn to write {what} answers instead of better ones."
        )
    if FEWEST_PAIRS <= report.to_train < FEW_PAIRS:
        out.append(
            f"{_pairs(report.to_train)} to train on are few for preference tuning. Amazon, for "
            f"example, recommends at least {FEW_PAIRS:,} for its models."
        )
    if report.not_judged:
        out.append(
            f"Nobody has looked at {_pairs(report.not_judged)}. Run the check with a judge, or "
            "review them, to find out whether the better answer is really better."
        )
    if report.alike:
        out.append(f"In {_pairs(report.alike)}, both answers say the same. They teach nothing.")
    if report.without_reason:
        out.append(
            f"{_pairs(report.without_reason)} do not say why the better answer is better."
            if report.without_reason > 1
            else "1 pair does not say why the better answer is better."
        )
    return out
