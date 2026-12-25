"""Compares every part with our rules. The rules are in docs/decisions/E20.5.md."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import IntEnum
from typing import Protocol

from nx_engine.modules.security.supply.decisions import Decisions
from nx_engine.modules.security.supply.parts import Kind, Part
from nx_engine.modules.security.supply.severity import Level
from nx_engine.modules.security.supply.sources import Hole, NotChecked

WAITING_TIME = timedelta(days=7)
"""(proposed) Most packages that somebody took over were found and removed within days."""
WAITING_HINT = (
    "Wait, use an earlier version, or add a [[new_version]] with the reason to decisions.toml. "
    "Packages that somebody took over are mostly found within days."
)


class Stops(IntEnum):
    """A hole that is found tonight must not stop fourteen people tomorrow whose change has nothing
    to do with it. So a part that is on `main` already stops only a release, and one that comes
    with this change stops the change."""

    NOTHING = 0
    RELEASE = 1
    PUSH = 2
    """And a release too."""


@dataclass(frozen=True, slots=True)
class Finding:
    stops: Stops
    about: str
    text: str


@dataclass(frozen=True, slots=True)
class Result:
    findings: tuple[Finding, ...]
    not_checked: tuple[str, ...] = ()
    """Reasons. A check that did not take place never passes."""
    counted: int = 0
    licences: dict[Part, str] = field(default_factory=dict)
    """The licence under which we use each part, as far as it is known."""
    holes: tuple[Hole, ...] = ()

    def passes(self, *, release: bool) -> bool:
        limit = Stops.RELEASE if release else Stops.PUSH
        return not self.not_checked and all(it.stops < limit for it in self.findings)


type Known = frozenset[tuple[str, str]]


class Asks(Protocol):
    def dated(self, parts: Iterable[Part]) -> list[Part]: ...

    def holes(self, parts: Sequence[Part]) -> list[Hole]: ...

    def licences(self, parts: Iterable[Part]) -> dict[Part, str]: ...


class Allows(Protocol):
    """tools/nx_tasks/licences.py, so that the list from AGENTS.md exists once."""

    READ_BY_HAND: dict[str, str]
    WAITING_FOR_ARYAN: dict[str, frozenset[str]]

    def allowed(self, expression: str) -> bool: ...


def check(
    parts: Sequence[Part],
    asks: Asks,
    rules: Allows,
    decisions: Decisions,
    now: datetime,
    known: Iterable[Part] = (),
) -> Result:
    """`known` is what is on `main` already. Without it, every part counts as new."""
    before = frozenset((part.key, part.version) for part in known)
    findings = [*_digests(parts)]
    not_checked, licences, holes = [], {}, []
    fresh = [part for part in parts if part.uploaded is None and _when(part, before) is Stops.PUSH]
    try:
        dated = asks.dated(fresh)
    except NotChecked as reason:
        not_checked.append(f"Age of new versions: {reason}")
        dated = []
    findings += _new_versions([*parts, *dated], decisions, now, before)
    try:
        unknown = asks.licences([part for part in parts if not part.licence])
    except NotChecked as reason:
        not_checked.append(f"Licences: {reason}")
    else:
        for part in parts:
            named = part.licence or unknown.get(part, "")
            licence, finding = _licence(part, named, rules, decisions, before)
            licences[part] = licence
            findings += [finding] if finding else []
    try:
        holes = asks.holes(parts)
    except NotChecked as reason:
        not_checked.append(f"Known holes: {reason}")
    else:
        findings += _holes(holes, decisions, now.date(), before)
    findings.sort(key=lambda it: (-it.stops, it.about, it.text))
    return Result(tuple(findings), tuple(not_checked), len(parts), licences, tuple(holes))


def _digests(parts: Iterable[Part]) -> Iterator[Finding]:
    for part in parts:
        if not part.digests:
            text = (
                f"{' and '.join(part.listed_in)} holds no digest for it, so a changed file would "
                "not be noticed. Take the package from its registry instead of an address."
            )
            yield Finding(Stops.PUSH, str(part), text)


def _new_versions(
    parts: Iterable[Part], decisions: Decisions, now: datetime, before: Known
) -> Iterator[Finding]:
    allowed = {(it.part, it.version) for it in decisions.new_versions}
    for part in parts:
        if part.uploaded is None or now - part.uploaded >= WAITING_TIME:
            continue
        if (part.key, part.version) in allowed:
            continue
        old_enough = part.uploaded + WAITING_TIME
        text = (
            f"This version is from {_day(part.uploaded)}, less than seven days ago. It is old "
            f"enough on {_day(old_enough)}, {old_enough:%H:%M} UTC."
        )
        yield Finding(_when(part, before), str(part), text)


def _day(moment: date) -> str:
    return f"{moment.day} {moment:%B %Y}"


def _when(part: Part, before: Known) -> Stops:
    return Stops.RELEASE if (part.key, part.version) in before else Stops.PUSH


def _licence(
    part: Part, named: str, rules: Allows, decisions: Decisions, before: Known
) -> tuple[str, Finding | None]:
    """The licence that we use it under, and what is wrong with it."""
    for decision in decisions.licences:
        if decision.part == part.key and decision.says == named:
            if rules.allowed(decision.licence):
                return decision.licence, None
            text = f"decisions.toml chose “{decision.licence}”, which AGENTS.md does not allow."
            return decision.licence, Finding(_when(part, before), str(part), text)
    if by_hand := rules.READ_BY_HAND.get(part.name):
        return by_hand, None
    for question in decisions.questions:
        if question.part in (part.key, _family(part)) and question.says == named:
            text = (
                f"Its licence “{named or 'none named'}” waits for an answer in #{question.issue}."
            )
            return named, Finding(Stops.RELEASE, str(part), text)
    waiting = rules.WAITING_FOR_ARYAN.get(named)
    if waiting is not None and (not waiting or part.name in waiting):
        return named, Finding(Stops.RELEASE, str(part), f"“{named}” waits for an answer in #24.")
    if not named:
        text = (
            "It names no licence. Read the files of the package, then add a [[licence]] to "
            "decisions.toml."
        )
        return "", Finding(_when(part, before), str(part), text)
    if not rules.allowed(named):
        text = (
            f"“{named}” is not a licence that AGENTS.md allows. Use another package, or ask with "
            "the label `needs-aryan` and add a [[question]] to decisions.toml. If only the words "
            "are unusual, add a [[licence]]."
        )
        return named, Finding(_when(part, before), str(part), text)
    if others := [it for it in _choices(named) if not rules.allowed(it)]:
        text = (
            f"It offers a choice, “{named}”, and {' and '.join(others)} is not allowed. Add a "
            "[[licence]] to decisions.toml that says which one we take."
        )
        return named, Finding(_when(part, before), str(part), text)
    return named, None


def _family(part: Part) -> str:
    """`pypi:nvidia-*` stands for all packages whose name starts like this."""
    return f"{part.kind}:{part.name.partition('-')[0]}-*"


def _choices(expression: str) -> list[str]:
    if not re.search(r"\bOR\b", expression):
        return []
    return [it.strip("() ") for it in re.split(r"\bOR\b|\bAND\b", expression)]


def _holes(
    holes: Iterable[Hole], decisions: Decisions, today: date, before: Known
) -> Iterator[Finding]:
    for hole in holes:
        part = hole.part
        ships = f"in {', '.join(sorted(part.ships_in))}" if part.ships_in else "used to build"
        fix = f"Closed in {', '.join(hole.fixed_in[-3:])}." if hole.fixed_in else ""
        if not fix and part.kind is not Kind.GIT:
            fix = "There is no fix yet."
        about = f"{part} ({ships})"
        text = f"{hole.id}, {hole.level.word}: {hole.summary}. {fix}".rstrip().replace("….", "…")
        if hole.malicious:
            text = f"{hole.id}: this package is an attack. Remove it now, and tell #20. {text}"
            yield Finding(Stops.PUSH, about, text)
            continue
        stops = _when(part, before) if _matters(hole) else Stops.NOTHING
        excused = [it for it in decisions.holes if it.part == part.key and it.hole in hole.ids]
        if stops and excused:
            last = max(excused, key=lambda it: it.until)
            if today <= last.until:
                stops, note = Stops.NOTHING, f"Accepted until {_day(last.until)}: {last.why}"
            else:
                note = f"The exception ended on {_day(last.until)}."
            text = f"{text} {note}"
        yield Finding(stops, about, text)


def _matters(hole: Hole) -> bool:
    """A critical hole always does, because a tool of ours could then change a release. In a part
    that ships, a high one does too, and one that nobody has rated yet."""
    if hole.level is Level.CRITICAL:
        return True
    return bool(hole.part.ships_in) and hole.level in (Level.HIGH, Level.UNKNOWN)
