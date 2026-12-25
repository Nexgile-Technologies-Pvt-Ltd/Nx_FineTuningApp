"""Works out which version of a document applies, from dates, areas and version numbers.

Likeness of the text plays no part here. A document counts as replaced only when another one

1. applies from a known date,
2. comes later, by date or by version number, and nothing contradicts that,
3. covers the whole area of the old one.

When something is missing, the result is a question. The app retires nothing by itself.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from .reading import DateProblem, order_of
from .regions import Cover, cover


class VersionQuestionKind(StrEnum):
    """What a person has to say before the app can suggest anything."""

    DATE_MISSING = "date_missing"
    DATE_SEVERAL = "date_several"
    DATE_UNCLEAR = "date_unclear"
    #: One document names an area, and the other one does not.
    AREA_MISSING = "area_missing"
    #: Both name one, and nobody knows how they relate.
    AREAS_NOT_COMPARED = "areas_not_compared"
    #: The later date has the lower version number.
    ORDER = "order"
    #: Two versions start on the same day.
    SAME_DATE = "same_date"
    #: The file changed since the app read it.
    CHANGED = "changed"


_ABOUT_DATE = {
    DateProblem.MISSING: VersionQuestionKind.DATE_MISSING,
    DateProblem.SEVERAL: VersionQuestionKind.DATE_SEVERAL,
    DateProblem.UNCLEAR: VersionQuestionKind.DATE_UNCLEAR,
}


class Standing(StrEnum):
    IN_FORCE = "in_force"
    #: Its own date has not come yet.
    STARTS_LATER = "starts_later"
    #: Another version applies now. A person has to confirm it.
    REPLACED = "replaced"
    #: Another version will apply from a later date.
    REPLACED_LATER = "replaced_later"
    ASK = "ask"


@dataclass(frozen=True, slots=True)
class Version:
    """One document, with what it says or what a person said about it."""

    document_id: str
    effective_from: date | None
    date_problem: DateProblem | None
    version: str | None
    regions: tuple[str, ...]
    #: Digest of the text. Two copies of one version raise no question.
    text: str = ""
    changed: bool = False


@dataclass(frozen=True, slots=True)
class Judgement:
    standing: Standing
    #: The next version, which takes its place.
    successor_id: str | None = None
    #: The first day on which the next version applies.
    replaced_from: date | None = None
    questions: tuple[VersionQuestionKind, ...] = ()
    #: Later versions that cover only a part of its area, so that it still applies elsewhere.
    partly_replaced_by: tuple[str, ...] = ()
    #: Versions for other areas. All of them apply at the same time.
    elsewhere: tuple[str, ...] = ()


class _Order(StrEnum):
    LATER = "later"
    EARLIER = "earlier"
    UNKNOWN = "unknown"


def judge(versions: Sequence[Version], today: date) -> dict[str, Judgement]:
    """Every document of a family, compared with all the others."""
    return {
        old.document_id: _judge(old, [new for new in versions if new is not old], today)
        for old in versions
    }


def _judge(old: Version, others: Iterable[Version], today: date) -> Judgement:
    if old.changed:
        return Judgement(Standing.ASK, questions=(VersionQuestionKind.CHANGED,))
    questions: dict[VersionQuestionKind, None] = {}
    next_ones: list[tuple[date, tuple[int, ...], str]] = []
    partly, elsewhere = [], []
    for new in others:
        if new.changed:
            continue
        covered = cover(new.regions, old.regions)
        if covered is Cover.NONE:
            elsewhere.append(new.document_id)
            continue
        order, question = _compare(new, old)
        if question and new.text != old.text:
            questions[question] = None
        if order is not _Order.LATER or new.effective_from is None:
            continue
        if covered is Cover.ALL:
            number = order_of(new.version) if new.version else ()
            next_ones.append((new.effective_from, number, new.document_id))
        elif covered is Cover.PART:
            partly.append(new.document_id)
        else:
            one_is_empty = not new.regions or not old.regions
            questions[
                VersionQuestionKind.AREA_MISSING
                if one_is_empty
                else VersionQuestionKind.AREAS_NOT_COMPARED
            ] = None
    found = Judgement(
        Standing.IN_FORCE, partly_replaced_by=tuple(partly), elsewhere=tuple(elsewhere)
    )
    if next_ones:
        day, _, successor_id = min(next_ones)
        standing = Standing.REPLACED if day <= today else Standing.REPLACED_LATER
        return _with(found, standing, successor_id=successor_id, replaced_from=day)
    if questions:
        return _with(found, Standing.ASK, questions=tuple(questions))
    if old.effective_from is not None and old.effective_from > today:
        return _with(found, Standing.STARTS_LATER)
    return found


def _with(
    found: Judgement,
    standing: Standing,
    *,
    successor_id: str | None = None,
    replaced_from: date | None = None,
    questions: tuple[VersionQuestionKind, ...] = (),
) -> Judgement:
    return Judgement(
        standing,
        successor_id,
        replaced_from,
        questions,
        found.partly_replaced_by,
        found.elsewhere,
    )


def _compare(new: Version, old: Version) -> tuple[_Order, VersionQuestionKind | None]:
    """Whether `new` comes after `old`, or what `old` lacks to say so."""
    by_number = None
    if new.version and old.version:
        by_number = _sign(order_of(new.version), order_of(old.version))
    if new.effective_from and old.effective_from:
        by_date = _sign(new.effective_from, old.effective_from)
        if by_date and by_number and by_date != by_number:
            return _Order.UNKNOWN, VersionQuestionKind.ORDER
        sign = by_date or by_number
        if not sign:
            return _Order.UNKNOWN, VersionQuestionKind.SAME_DATE
        return (_Order.LATER if sign > 0 else _Order.EARLIER), None
    # The numbers are enough for the order. The date of the later one is still needed.
    if by_number:
        if by_number > 0:
            return _Order.LATER, None
        return _Order.EARLIER, _about_date(old)
    return _Order.UNKNOWN, _about_date(old)


def _about_date(version: Version) -> VersionQuestionKind | None:
    if version.effective_from is not None:
        return None
    return _ABOUT_DATE[version.date_problem or DateProblem.MISSING]


def _sign[T: (date, tuple[int, ...])](one: T, two: T) -> int:
    return (one > two) - (one < two)
