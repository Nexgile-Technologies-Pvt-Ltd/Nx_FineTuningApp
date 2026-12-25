"""What is unusual at a source, so that a person has to look first (SRC-10).

Four rules: somebody new changed the file, the file is of a new kind, too many files changed at
once, or little of the earlier text is left. The first sync has nothing to compare with. It
teaches the app who works at the source and which kinds of files there are, and only a list that
a person made before can hold something back.

``sync.py`` asks for each new or changed file, ``extraction.py`` for each new text, and
``held.py`` has what a person decides.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from statistics import median
from typing import Any, Self

from sqlalchemy import select
from sqlalchemy.orm import Session

from nx_engine.modules.sources.connectors.base import Person
from nx_engine.modules.sources.models import SyncRow
from nx_engine.modules.sources.preview import type_label

FEWEST = 20
"""So many changes in a day are never unusual (proposed)."""
MOST_WITHOUT_HISTORY = 100
"""About 250 bad documents were enough in the study, whatever the number of good ones. So the size
of a source alone never lets more than this through (proposed)."""
SHARE_OF_ALL = 0.01
TIMES_THE_USUAL = 3
ENOUGH_DAYS = 3
"""Days with changes, before the app says what is usual (proposed)."""
LOOK_BACK = timedelta(days=90)
ONE_DAY = timedelta(days=1)
LEAST_LEFT = 0.2
"""When less of the earlier text is left, the document is another one (proposed)."""
_WORDS_TO_COMPARE = 50
"""A shorter text says too little."""
_SHOWN = 10


class HoldCode(StrEnum):
    AUTHOR = "unknown_author"
    NO_AUTHOR = "no_author"
    TYPE = "new_type"
    VOLUME = "many_changes"
    CONTENT = "content_replaced"
    AGAIN = "held_before"
    """The same content is held back, or was rejected, under another name."""


TITLES = {
    HoldCode.AUTHOR: "From somebody who is not approved",
    HoldCode.NO_AUTHOR: "The source does not say who changed it",
    HoldCode.TYPE: "A new type of file",
    HoldCode.VOLUME: "Many changes at once",
    HoldCode.CONTENT: "Little of the earlier content is left",
    HoldCode.AGAIN: "The same content was held back before",
}
NEXT_STEP = "Open “Held back”, look at the document, and release or reject it."

type Reasons = Mapping[str, str]
"""The words for each code, for a person."""


@dataclass(frozen=True, slots=True)
class HoldRules:
    """What a person chose for one source, and what the app has learned there."""

    check_people: bool | None = None
    """``None``: as soon as the source has said who changed a file."""
    people: Mapping[str, str] = field(default_factory=dict)
    """The names of the approved people, by their IDs at the source."""
    people_chosen: bool = False
    """A person made this list, so the first sync adds nobody to it."""
    check_types: bool = True
    types: tuple[str, ...] = ()
    types_chosen: bool = False
    check_volume: bool = True
    volume_limit: int | None = None
    """New and changed documents in 24 hours. ``None``: from the normal activity."""
    check_rewrites: bool = True
    learned_for: str | None = None
    """The place and the rules of the source when a first sync had ended."""

    @classmethod
    def from_dict(cls, saved: Mapping[str, Any]) -> Self:
        return cls(**{**saved, "types": tuple(saved.get("types", ()))})

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "people": dict(self.people), "types": list(self.types)}

    @property
    def is_checking_people(self) -> bool:
        return bool(self.people) if self.check_people is None else self.check_people

    def learn(self, people: Mapping[str, str], types: Iterable[str], place: str) -> Self:
        """After the first sync of a place."""
        approved, known = self.people, self.types
        if not self.people_chosen:
            approved = {**approved, **people}
        if not self.types_chosen:
            known = tuple(sorted({*known, *types}))
        return replace(self, people=approved, types=known, learned_for=place)

    def approve(self, people: Mapping[str, str], types: Iterable[str]) -> Self:
        return replace(
            self, people={**self.people, **people}, types=tuple(sorted({*self.types, *types}))
        )


@dataclass(frozen=True, slots=True)
class Normal:
    """How much changes at a source on a day when something changes. The first sync and what was
    held back do not count."""

    usual: float
    """The middle one of all these days, so that one large day changes little."""
    busiest: int
    days: int
    last_day: int
    """Let in during the last 24 hours."""

    def limit(self, chosen: int | None, documents: int) -> int:
        if chosen is not None:
            return chosen
        limit = min(MOST_WITHOUT_HISTORY, max(FEWEST, int(documents * SHARE_OF_ALL)))
        if self.days >= ENOUGH_DAYS:
            limit = max(limit, round(self.usual * TIMES_THE_USUAL))
        return limit


def normal_activity(session: Session, source_id: str, now: datetime) -> Normal:
    found = select(SyncRow.started_at, SyncRow.activity).where(
        SyncRow.source_id == source_id, SyncRow.started_at > now - LOOK_BACK
    )
    by_day: Counter[str] = Counter()
    last_day = 0
    for started_at, activity in session.execute(found):
        if activity is None or activity["is_first"]:
            continue
        let_in = activity["brought"] - activity["held"]
        if let_in > 0:
            by_day[started_at.date().isoformat()] += let_in
            last_day += let_in if started_at > now - ONE_DAY else 0
    days = list(by_day.values())
    return Normal(median(days) if days else 0, max(days, default=0), len(days), last_day)


class Watch:
    """Looks at what one sync brings."""

    def __init__(self, rules: HoldRules, normal: Normal, *, documents: int, is_first: bool) -> None:
        self._rules = rules
        self._normal = normal
        self._documents = documents
        self.is_first = is_first
        self.limit = normal.limit(rules.volume_limit, documents)
        self.brought = 0
        self.held = 0
        self.people: dict[str, str] = {}
        self._people: Counter[str | None] = Counter()
        self.types: Counter[str] = Counter()

    def look_at(
        self, person: Person | None, media_type: str, earlier_type: str | None
    ) -> dict[str, str]:
        """Why a person has to see this new or changed file first. Counts it as well."""
        rules = self._rules
        reasons: dict[str, str] = {}
        self.brought += 1
        self.types[media_type] += 1
        self._people[person.key if person else None] += 1
        if person is not None:
            self.people[person.key] = person.name
        if rules.is_checking_people and (rules.people_chosen or not self.is_first):
            if person is None:
                reasons[HoldCode.NO_AUTHOR] = "The source does not say who made this version."
            elif person.key not in rules.people:
                reasons[HoldCode.AUTHOR] = (
                    f"{person.name} made this version, and is not on the list of approved people."
                )
        label = type_label(media_type)
        if (
            rules.check_types
            and (rules.types_chosen or not self.is_first)
            and media_type not in rules.types
        ):
            reasons[HoldCode.TYPE] = f"This source had no files of the type {label} before."
        if rules.check_rewrites and earlier_type not in (None, media_type):
            reasons[HoldCode.CONTENT] = (
                f"It was a file of the type {type_label(str(earlier_type))} before, and is one of "
                f"the type {label} now."
            )
        if self.is_over:
            reasons[HoldCode.VOLUME] = self.too_many
        return reasons

    @property
    def is_over(self) -> bool:
        if self.is_first or not self._rules.check_volume:
            return False
        return self._normal.last_day + self.brought > self.limit

    @property
    def too_many(self) -> str:
        documents = "1 document" if self.limit == 1 else f"{self.limit:,} documents"
        return f"More than {documents} were new or changed in 24 hours, which is the limit here."

    def activity(self) -> dict[str, Any]:
        """For the report, so that a person can compare it with a normal day."""
        known = self._rules.people
        return {
            "is_first": self.is_first,
            "brought": self.brought,
            "held": self.held,
            "limit": self.limit,
            "checks_volume": self._rules.check_volume,
            "usual": self._normal.usual,
            "busiest": self._normal.busiest,
            "days": self._normal.days,
            "last_day": self._normal.last_day,
            "documents": self._documents,
            "people": [
                {
                    "name": None if key is None else self.people[key],
                    "count": count,
                    "is_approved": key in known,
                }
                for key, count in self._people.most_common(_SHOWN)
            ],
            "people_count": len(self._people),
            "types": [
                {"label": type_label(media_type), "count": count}
                for media_type, count in self.types.most_common(_SHOWN)
            ],
        }


def share_left(before: str, after: str) -> float | None:
    """How much of the words before are still there, in the same small groups of three.

    ``None`` when the text before was too short to say anything.
    """
    old = _WORD.findall(before.casefold())
    if len(old) < _WORDS_TO_COMPARE:
        return None
    groups = _groups(old)
    still = groups & _groups(_WORD.findall(after.casefold()))
    return still.total() / groups.total()


def too_little_left(share: float) -> str:
    return (
        f"Only {share:.0%} of the earlier text is still in this version. It can be another "
        "document under the same name."
    )


_WORD = re.compile(r"\w+")


def _groups(words: Sequence[str]) -> Counter[tuple[str, ...]]:
    return Counter(zip(words, words[1:], words[2:], strict=False))
