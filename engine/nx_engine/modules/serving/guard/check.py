"""The rules of one model line, ready to use. Everything here is plain calculation."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from nx_engine.modules.serving.guard import ready
from nx_engine.modules.serving.guard.patterns import Pattern
from nx_engine.modules.serving.guard.rules import (
    GuardAction,
    GuardDirection,
    GuardMode,
    Guardrails,
    GuardRule,
    GuardRuleKind,
    WhenCheckFails,
)
from nx_engine.modules.serving.guard.words import Words

log = logging.getLogger(__name__)

REMOVED = "[removed]"
CHECK_FAILED = (
    "The guardrails could not check this, so it was stopped. Try again, or tell the person who "
    "looks after this model line."
)


class StoppedError(Exception):
    """The caller gets this text and nothing else."""

    def __init__(self, message: str, *, failed: bool = False) -> None:
        super().__init__(message)
        self.failed = failed
        """The check itself did not work, and the line is set to stop then."""


class Scanner(Protocol):
    def scan(self, text: str, start: int, final: bool) -> tuple[list[tuple[int, int]], int]:
        """The places that it finds from `start` on, and up to where nothing can change any
        more when the text goes on. `final` says that it does not go on."""
        ...


@dataclass(frozen=True, slots=True)
class Finder:
    """A rule that knows the place of what it finds."""

    rule: GuardRule
    scanner: Scanner


@dataclass(frozen=True, slots=True)
class Hit:
    rule: GuardRule
    start: int
    end: int


@dataclass(frozen=True, slots=True, kw_only=True)
class Note:
    """One line for the log. It names the rule and never the text."""

    rule_id: str
    rule_name: str
    direction: GuardDirection
    action: GuardAction
    """What the rule asks for. When its check has failed: BLOCK when this stopped the text, and LOG
    when the text went through."""
    count: int = 1
    is_test: bool = False
    """Nothing was done, because the guardrails run as a test."""
    failed: bool = False
    """The check itself did not work."""


@dataclass(slots=True)
class Notes:
    """What the rules did in one request."""

    is_test: bool = False
    each: dict[tuple[str, GuardDirection, bool], Note] = field(default_factory=dict)

    def add(
        self,
        rule: GuardRule,
        direction: GuardDirection,
        count: int = 1,
        *,
        failed: bool = False,
        stopped: bool = False,
    ) -> None:
        key = (rule.id, direction, failed)
        before = self.each.get(key)
        self.each[key] = Note(
            rule_id=rule.id,
            rule_name=rule.name,
            direction=direction,
            action=_action_after(stopped) if failed else rule.action,
            count=count + (before.count if before else 0),
            is_test=self.is_test,
            failed=failed,
        )

    def warnings(self) -> list[str]:
        """The names of the rules that only warn."""
        if self.is_test:
            return []
        # A check that failed says nothing about the text, so it is no warning.
        found = (it.rule_name for it in self.each.values() if it.action is GuardAction.WARN)
        return list(dict.fromkeys(found))


class Guard:
    """The active rules of a line."""

    def __init__(self, settings: Guardrails, *, line_id: str = "") -> None:
        self.settings = settings
        self.line_id = line_id
        self.is_test = settings.mode is GuardMode.TEST
        self.stops_when_check_fails = settings.when_check_fails is WhenCheckFails.CLOSED
        active = [rule for rule in settings.rules if rule.enabled]
        self._finders = [
            Finder(rule, _scanner(rule)) for rule in active if rule.kind is not GuardRuleKind.MODEL
        ]
        self._askers = [rule for rule in active if rule.kind is GuardRuleKind.MODEL]

    def finders(self, direction: GuardDirection) -> list[Finder]:
        return [it for it in self._finders if direction in it.rule.applies_to]

    def askers(self, direction: GuardDirection) -> list[GuardRule]:
        return [rule for rule in self._askers if direction in rule.applies_to]

    def scan(
        self,
        finder: Finder,
        text: str,
        start: int,
        final: bool,
        notes: Notes,
        direction: GuardDirection,
    ) -> tuple[list[Hit], int]:
        """What one rule finds from `start` on, and up to where it is sure. Raises StoppedError
        when the check does not work and nothing unchecked may go through."""
        try:
            found, sure = finder.scanner.scan(text, start, final)
        except Exception as error:
            # Only the kind of the error, because its words could hold a part of the text.
            log.error("The rule %s could not be checked: %s", finder.rule.id, type(error).__name__)
            self.failed(finder.rule, notes, direction)
            return [], len(text)
        if found:
            notes.add(finder.rule, direction, len(found))
        return [Hit(finder.rule, *place) for place in found], sure

    def find(self, text: str, direction: GuardDirection, notes: Notes) -> list[Hit]:
        """In a whole text. Raises StoppedError like `scan`."""
        return [
            hit
            for finder in self.finders(direction)
            for hit in self.scan(finder, text, 0, True, notes, direction)[0]
        ]

    def failed(self, rule: GuardRule, notes: Notes, direction: GuardDirection) -> None:
        """Write it down. Then raise StoppedError, or let the text through."""
        if self.note_failed(rule, notes, direction) and not self.is_test:
            raise StoppedError(CHECK_FAILED, failed=True)

    def note_failed(self, rule: GuardRule, notes: Notes, direction: GuardDirection) -> bool:
        """Whether this stops the text. In a test: whether it would."""
        stops = self.stops_when_check_fails and rule.action in (
            GuardAction.BLOCK,
            GuardAction.REDACT,
        )
        notes.add(rule, direction, failed=True, stopped=stops)
        return stops

    def does(self, rule: GuardRule, *actions: GuardAction) -> bool:
        """Whether the rule really does one of these. As a test, nothing is ever done."""
        return not self.is_test and rule.action in actions

    def stopped(self) -> StoppedError:
        return StoppedError(self.settings.message)


def _action_after(stopped: bool) -> GuardAction:
    return GuardAction.BLOCK if stopped else GuardAction.LOG


def _scanner(rule: GuardRule) -> Scanner:
    if rule.kind is GuardRuleKind.WORDS:
        return Words(rule.words)
    if rule.kind is GuardRuleKind.READY and rule.ready is not None:
        return ready.pattern(rule.ready)
    return Pattern(rule.pattern, ignore_case=rule.ignore_case)


def without(text: str, hits: Sequence[Hit]) -> str:
    """The text without what the rules have found. Places that overlap become one."""
    pieces, at = [], 0
    for start, end in merged([(hit.start, hit.end) for hit in hits]):
        pieces += [text[at:start], REMOVED]
        at = end
    return "".join([*pieces, text[at:]])


def merged(places: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    result: list[tuple[int, int]] = []
    for start, end in sorted(places):
        if result and start < result[-1][1]:
            result[-1] = (result[-1][0], max(end, result[-1][1]))
        else:
            result.append((start, end))
    return result


type Change = Callable[[str], str]


def change_texts(value: object, change: Change) -> object:
    """The same value with every text in it changed, also the names of fields."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, list):
        return [change_texts(item, change) for item in value]
    if isinstance(value, dict):
        return {change(str(name)): change_texts(item, change) for name, item in value.items()}
    return value
