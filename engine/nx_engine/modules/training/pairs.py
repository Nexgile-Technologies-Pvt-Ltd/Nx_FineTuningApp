"""Looks at preference pairs before a run learns from them.

When the two answers of a pair differ only in layout, or one only repeats itself, the model
learns to write in another shape and not to be right. The dataset report of E11.4 (#98) judges
the meaning. What is here is simple, always gives the same answer, and stops the worst cases.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from nx_engine.contracts.datasets import (
    DatasetRow,
    Datasets,
    DatasetVersion,
    Message,
    RowKind,
    Split,
)
from nx_engine.contracts.training import TrainingError

FEWEST_PAIRS = 10
"""That teach something (proposed). The same number as for conversations."""
MOST_ALIKE = 0.5
"""With a larger part of pairs that teach nothing, the run does not start (proposed)."""
LENGTH_APART = 0.2
"""From this difference of the average lengths on, the plan warns. The number is from E11.4."""

_WORD = re.compile(r"\w+")


@dataclass(frozen=True, slots=True)
class PairsReport:
    pairs: int
    """Those that were looked at."""
    alike: int
    """Pairs whose answers have the same words in the same order, apart from layout, capital
    letters, punctuation and repeated words."""
    chosen_words: float
    """On average."""
    rejected_words: float

    @property
    def longer(self) -> float:
        """How much longer the better answers are on average, as a part of the worse ones.
        Negative when they are shorter."""
        return self.chosen_words / self.rejected_words - 1 if self.rejected_words else 0.0


_known: dict[str, PairsReport] = {}


def report_of(version: DatasetVersion, datasets: Datasets) -> PairsReport:
    """Of all pairs for training. They are looked at once, because a frozen version never
    changes."""
    key = f"{version.id} {version.digest}"
    if version.digest is None or key not in _known:
        rows = datasets.iter_rows(version.id, split=Split.TRAIN)
        report = look_at(row for row in rows if row.kind is RowKind.PREFERENCE)
        if version.digest is None:
            return report
        while len(_known) >= 100:
            _known.pop(next(iter(_known)), None)
        _known[key] = report
    return _known[key]


def look_at(rows: Iterable[DatasetRow]) -> PairsReport:
    pairs = alike = chosen_words = rejected_words = 0
    for row in rows:
        chosen, rejected = _words(row.chosen), _words(row.rejected)
        pairs += 1
        alike += list(dict.fromkeys(chosen)) == list(dict.fromkeys(rejected))
        chosen_words += len(chosen)
        rejected_words += len(rejected)
    count = max(1, pairs)
    return PairsReport(pairs, alike, chosen_words / count, rejected_words / count)


def _words(answer: Sequence[Message]) -> list[str]:
    parts = []
    for message in answer:
        parts.append(message.content or "")
        parts += [f"{call.name} {call.arguments}" for call in message.tool_calls]
    return _WORD.findall(" ".join(parts).casefold())


def require_different(name: str, report: PairsReport, fewest: int = FEWEST_PAIRS) -> None:
    """Raises when the pairs are too few, or teach only layout and length."""
    good = report.pairs - report.alike
    if report.pairs and report.alike / report.pairs > MOST_ALIKE:
        raise TrainingError(
            f"In {report.alike:,} of {report.pairs:,} pairs of “{name}”, both answers say the "
            "same and differ only in layout or length. The model would learn the wrong lesson.",
            code="training.pairs_alike",
            next_step="Replace these pairs with ones in which the worse answer has a mistake, "
            "for example a wrong fact or a missing step.",
        )
    if good < fewest:
        raise TrainingError(
            f"“{name}” has {good} pairs to train on whose answers really differ. That is too few "
            f"to learn from. It needs at least {fewest}.",
            code="training.too_few_pairs",
            next_step="Add more pairs of a better and a worse answer, and freeze a new version.",
        )


def warnings_of(name: str, report: PairsReport) -> list[str]:
    found = []
    if report.alike:
        found.append(
            f"In {report.alike:,} of {report.pairs:,} pairs of “{name}”, both answers say the same "
            "and differ only in layout or length. They teach nothing about right and wrong."
        )
    if abs(report.longer) > LENGTH_APART:
        what = "longer" if report.longer > 0 else "shorter"
        found.append(
            f"In “{name}”, the better answers are {abs(report.longer):.0%} {what} than the worse "
            f"ones on average. The model can learn to write {what} answers instead of better ones."
        )
    return found
