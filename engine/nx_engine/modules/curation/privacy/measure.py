"""Measures how much is missed, on a sample that a person marked by hand."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from .detect import Detector, Hint
from .types import Finding


@dataclass(frozen=True, slots=True)
class Mark:
    """A value that a person marked in the original text."""

    start: int
    end: int
    type: str


@dataclass(frozen=True, slots=True)
class SampleDocument:
    """A document of the sample. Every value in it must be marked, not only some."""

    id: str
    text: str
    marks: tuple[Mark, ...]
    language: str = "und"
    hints: tuple[Hint, ...] = ()
    #: Only this part was marked. The rules still read the whole text, as they do in use.
    part: tuple[int, int] | None = None


@dataclass(frozen=True, slots=True)
class Miss:
    """A marked value that would stay in the text, or a part of it."""

    document_id: str
    start: int
    end: int
    type: str
    #: Some characters of the value were found, but not all of them.
    partly_found: bool


@dataclass(frozen=True, slots=True)
class FalseHit:
    """A find that a person did not mark."""

    document_id: str
    start: int
    end: int
    type: str
    rule: str


@dataclass(frozen=True, slots=True)
class TypeResult:
    """The result for one type, in one language or in all languages together."""

    type: str
    #: ``None`` stands for the whole sample.
    language: str | None
    marked: int
    #: Marked values that disappear completely, under any label.
    found: int
    #: Part of ``found``: under the label of another type, such as a phone number that
    #: was taken for a bank account.
    found_as_other_type: int
    #: Finds of this type that nobody marked.
    false_hits: int
    documents: int

    @property
    def recall(self) -> float | None:
        """Share of the marked values that were found. ``None`` means "not measured"."""
        return self.found / self.marked if self.marked else None

    @property
    def recall_range(self) -> tuple[float, float] | None:
        """The 95% interval. A small sample gives a wide one."""
        return wilson(self.found, self.marked) if self.marked else None


@dataclass(frozen=True, slots=True)
class RecallReport:
    rules_version: str
    documents: int
    results: tuple[TypeResult, ...]
    misses: tuple[Miss, ...] = ()
    false_hits: tuple[FalseHit, ...] = ()
    #: Types that the rules look for and that the sample does not contain.
    not_measured: tuple[str, ...] = ()

    def result(self, type: str, language: str | None = None) -> TypeResult | None:
        for row in self.results:
            if (row.type, row.language) == (type, language):
                return row
        return None


@dataclass
class _Counts:
    marked: int = 0
    found: int = 0
    other: int = 0
    false_hits: int = 0
    documents: set[str] = field(default_factory=set)


def measure(sample: Sequence[SampleDocument], detector: Detector) -> RecallReport:
    """Compare the finds with the marks.

    A value counts as found only when all of its letters and digits are covered. Half
    a name in the training data is still a leak.
    """
    counts: dict[tuple[str, str | None], _Counts] = defaultdict(_Counts)
    misses: list[Miss] = []
    false_hits: list[FalseHit] = []
    for document in sample:
        found = detector.find(document.text, document.hints)
        if document.part is not None:
            first, last = document.part
            found = tuple(f for f in found if f.start < last and f.end > first)
        for mark in document.marks:
            overlapping = [f for f in found if f.start < mark.end and f.end > mark.start]
            complete = _is_covered(document.text, mark, overlapping)
            for key in ((mark.type, None), (mark.type, document.language)):
                row = counts[key]
                row.marked += 1
                row.documents.add(document.id)
                row.found += complete
                row.other += complete and all(f.type != mark.type for f in overlapping)
            if not complete:
                misses.append(Miss(document.id, mark.start, mark.end, mark.type, bool(overlapping)))
        for item in found:
            if any(item.start < mark.end and item.end > mark.start for mark in document.marks):
                continue
            false_hits.append(FalseHit(document.id, item.start, item.end, item.type, item.rule))
            for key in ((item.type, None), (item.type, document.language)):
                counts[key].false_hits += 1
                counts[key].documents.add(document.id)
    types = list(dict.fromkeys([*detector.rules.types(), *sorted(type for type, _ in counts)]))
    for type in types:
        counts[(type, None)]  # a type without marks gets a row that says "not measured"
    order = {type: place for place, type in enumerate(types)}
    results = tuple(
        TypeResult(
            type, language, row.marked, row.found, row.other, row.false_hits, len(row.documents)
        )
        for (type, language), row in sorted(
            counts.items(), key=lambda entry: (order[entry[0][0]], entry[0][1] or "")
        )
    )
    return RecallReport(
        rules_version=detector.rules.version,
        documents=len(sample),
        results=results,
        misses=tuple(misses),
        false_hits=tuple(false_hits),
        not_measured=tuple(r.type for r in results if r.language is None and not r.marked),
    )


def _is_covered(text: str, mark: Mark, found: Iterable[Finding]) -> bool:
    covered = {place for item in found for place in range(item.start, item.end)}
    return all(place in covered for place in range(mark.start, mark.end) if text[place].isalnum())


def wilson(found: int, total: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a share, which also holds for small samples.

    https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm
    """
    share = found / total
    spread = z * math.sqrt(share * (1 - share) / total + z * z / (4 * total * total))
    middle = share + z * z / (2 * total)
    scale = 1 + z * z / total
    return max(0.0, (middle - spread) / scale), min(1.0, (middle + spread) / scale)
