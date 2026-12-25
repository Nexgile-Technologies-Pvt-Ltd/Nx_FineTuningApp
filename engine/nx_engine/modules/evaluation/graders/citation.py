"""The grader "citation": does the cited passage say what the answer claims?

It compares words, numbers and quotes. It sees that a passage is about something
else or names another number. It does not understand meaning: "is covered" and "is
not covered" look alike to it, unless the answer quotes the passage. For that, add
an AI judge or a person. docs/decisions/E16.2.md says so too.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import ClassVar

from nx_engine.modules.evaluation.cases import Passage, normalise
from nx_engine.modules.evaluation.graders.base import (
    Grade,
    GraderInput,
    GraderKind,
    Setting,
    error,
    failed,
    passed,
    shorten,
)
from nx_engine.modules.evaluation.graders.numbers import find_numbers

_MARKER = re.compile(r"\[([^\[\]\n]{1,200})\]|\(([^()\n]{1,200})\)")
_NUMBERS = re.compile(r"\A\s*\d{1,3}(?:\s*[,;]\s*\d{1,3})*\s*\Z")
_PAGE = re.compile(r"\b(?:p|pp|page|s|seite)\.?\s*(\d{1,5})\b", re.IGNORECASE)
_QUOTE = re.compile(r"[“\"„»«]([^“”\"„»«\n]{8,})[”\"“«»]")
_CONTENT_LENGTH = 4
"""Shorter words, such as "the" and "for", say nothing about the topic."""


@dataclass(frozen=True, slots=True)
class _Citation:
    shown: str
    claim: str
    passages: Sequence[Passage]
    """Every passage that the citation can mean. One of them has to fit."""


class CitationGrader:
    about: ClassVar = GraderKind(
        kind="citation",
        label="Citation",
        use_for="Answers that name their source, such as [1] or [Travel guide.pdf, page 4].",
        settings=(
            Setting(
                name="min_overlap",
                label="Share of the claim's words that the passage has to contain",
                default=0.6,
                kind="number",
                minimum=0,
                maximum=1,
                help="Numbers and quotes always have to be in the passage.",
            ),
            Setting(
                name="region",
                label="How numbers are written",
                default="en",
                kind="choice",
                choices={"en": "1,000.5", "de": "1.000,5", "fr": "1 000,5", "ch": "1’000.5"},
            ),
        ),
    )

    def __init__(self, settings: Mapping[str, object]) -> None:
        values = self.about.read(settings)
        self._min_overlap = float(values["min_overlap"] or 0)
        self._region = str(values["region"])

    def grade(self, item: GraderInput) -> Grade:
        if not any(p.text.strip() for p in item.passages):
            return error("This case has no source passage, so a citation cannot be checked.")
        if not item.answer.strip():
            return failed("The answer is empty.")
        citations = _read(item.answer, item.passages)
        if isinstance(citations, Grade):
            return citations
        if not citations:
            return failed("The answer cites no source.")
        for citation in citations:
            problems = [self._problem(citation.claim, passage) for passage in citation.passages]
            if all(problems):
                return failed(f"The source {citation.shown} does not support this: {problems[0]}")
        count = len(citations)
        return passed(
            "The cited passage contains what the answer says."
            if count == 1
            else f"The passages of all {count} citations contain what the answer says."
        )

    def _problem(self, claim: str, passage: Passage) -> str | None:
        text = normalise(passage.text)
        for quote in _QUOTE.findall(claim):
            if normalise(quote) not in text:
                return f"“{shorten(quote)}” is not a quote from it."
        known = {n.value for n in find_numbers(passage.text, self._region)}
        for number in find_numbers(claim, self._region):
            if number.value is not None and number.value not in known:
                return f"the number {number.text} is not in it."
        words = {w for w in normalise(claim).split() if len(w) >= _CONTENT_LENGTH}
        if words:
            have = set(text.split())
            share = sum(w in have for w in words) / len(words)
            if share < self._min_overlap:
                return (
                    f"it is about something else, as only {share:.0%} of the words of "
                    f"“{shorten(claim)}” are in it."
                )
        return None


def _read(answer: str, passages: Sequence[Passage]) -> list[_Citation] | Grade:
    found: list[_Citation] = []
    start = 0
    for match in _MARKER.finditer(answer):
        inner = (match.group(1) or match.group(2)).strip()
        in_brackets = match.group(1) is not None
        if in_brackets and _NUMBERS.match(inner):
            chosen: list[Passage] = []
            for number in map(int, re.findall(r"\d+", inner)):
                if not 1 <= number <= len(passages):
                    have = "1 passage" if len(passages) == 1 else f"{len(passages)} passages"
                    return failed(f"The answer cites [{number}], but there is only {have}.")
                chosen.append(passages[number - 1])
        else:
            named = _named(inner, passages)
            if named is None:
                if in_brackets and "." in inner:
                    return failed(f"The answer cites “{shorten(inner)}”, which is not a source.")
                continue  # Ordinary brackets, such as "(about 5 days)".
            chosen = named
            if not chosen:
                return failed(f"The answer cites “{shorten(inner)}”, but not a passage from there.")
        claim = answer[start : match.start()].strip(" \n\t.;,")
        if not claim and found:
            claim = found[-1].claim  # "[1][2]": both belong to the same sentence.
        found.append(_Citation(match.group(0), claim, chosen))
        start = match.end()
    return found


def _named(inner: str, passages: Sequence[Passage]) -> list[Passage] | None:
    """The passages of the named document. None when no document is named, and an
    empty list when the document fits but the page does not."""
    words = normalise(inner)
    fitting = [p for p in passages if (n := normalise(p.document_name)) and n in words]
    if not fitting:
        return None
    if page := _PAGE.search(inner):
        return [p for p in fitting if p.page in (None, int(page.group(1)))]
    return fitting
