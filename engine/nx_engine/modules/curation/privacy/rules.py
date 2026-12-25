"""The rules a user can set: what to look for, what to leave alone, and what to do."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cached_property
from typing import Protocol, cast

from .types import CUSTOM_PREFIX, TITLES, DataType

#: Raise this when the detectors change, so that older chunk sets count as out of date.
DETECTOR_VERSION = "1"

MAX_PATTERN_LENGTH = 1000
MAX_LIST_WORDS = 100_000


class PrivacyAction(StrEnum):
    #: Replace the value with its type, such as ``[EMAIL]``.
    LABEL = "label"
    #: Replace it with a steady stand-in, such as ``[PERSON 7Q2MX4KD]``. The same value
    #: gets the same stand-in in every document of the project.
    STAND_IN = "stand_in"
    #: Keep the whole document out of training until a person has decided.
    HOLD = "hold"
    #: Leave the value in the text.
    KEEP = "keep"


class UnsupportedLanguage(StrEnum):
    """What to do with a document whose language has no support."""

    HOLD = "hold"
    #: Use it, with a flag on each chunk that says it was not fully checked.
    ALLOW = "allow"


class RuleError(ValueError):
    """A rule cannot be used. ``next_step`` tells the user how to repair it."""

    def __init__(self, detail: str, next_step: str) -> None:
        super().__init__(detail)
        self.detail = detail
        self.next_step = next_step


@dataclass(frozen=True, slots=True)
class CustomPattern:
    """A customer rule by pattern, such as ``KD-[0-9]{6}`` for customer numbers.

    Patterns use the RE2 syntax, https://github.com/google/re2/wiki/Syntax. RE2 runs in
    linear time, so a badly written pattern cannot stop the app.
    """

    name: str
    pattern: str
    ignore_case: bool = False


@dataclass(frozen=True, slots=True)
class WordList:
    """A customer rule by words, such as the names of all employees."""

    name: str
    words: tuple[str, ...]
    #: The type to report, such as ``person``. Empty means ``custom:<name>``.
    type: str = ""


@dataclass(frozen=True, slots=True)
class ExceptionWord:
    """A value that is no personal data here, such as a product named after a person."""

    text: str
    #: Only for finds of this type. ``None`` means for all types.
    type: str | None = None


@dataclass(frozen=True)
class PrivacyRules:
    """One version of the rules. A change makes a new object with a new ``version``."""

    #: PrivacyAction for each type. A type that is not named here gets ``default_action``.
    actions: Mapping[str, PrivacyAction] = field(default_factory=dict)
    default_action: PrivacyAction = PrivacyAction.LABEL
    patterns: tuple[CustomPattern, ...] = ()
    word_lists: tuple[WordList, ...] = ()
    exceptions: tuple[ExceptionWord, ...] = ()
    unsupported_language: UnsupportedLanguage = UnsupportedLanguage.HOLD

    def __post_init__(self) -> None:
        names = [p.name for p in self.patterns] + [w.name for w in self.word_lists]
        for name in names:
            if not name.strip():
                raise RuleError("A rule has no name.", "Give the rule a name.")
        for pattern in self.patterns:
            compile_pattern(pattern)
        for word_list in self.word_lists:
            if not any(word.strip() for word in word_list.words):
                raise RuleError(
                    f'The word list "{word_list.name}" is empty.', "Add at least one word."
                )
            if len(word_list.words) > MAX_LIST_WORDS:
                raise RuleError(
                    f'The word list "{word_list.name}" has {len(word_list.words):,} words. '
                    f"The limit is {MAX_LIST_WORDS:,}.",
                    "Split it into several lists.",
                )
        unknown = {t for t in self.actions if t not in self.types()}
        if unknown:
            raise RuleError(
                f"There is no rule for {', '.join(sorted(unknown))}.",
                "Choose one of the listed types, or add your own rule first.",
            )

    def types(self) -> tuple[str, ...]:
        """Every type these rules can report, built-in types first."""
        own = [CUSTOM_PREFIX + pattern.name for pattern in self.patterns]
        own += [word_list.type or CUSTOM_PREFIX + word_list.name for word_list in self.word_lists]
        return tuple(dict.fromkeys([*DataType, *own]))

    def action(self, type: str) -> PrivacyAction:
        return self.actions.get(type, self.default_action)

    @cached_property
    def version(self) -> str:
        """A digest over the rules and the detectors. Equal rules give an equal version."""
        content = {"detectors": DETECTOR_VERSION, "rules": self.as_dict()}
        text = json.dumps(content, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(text.encode()).hexdigest()[:16]

    def as_dict(self) -> dict[str, object]:
        """Plain data for storage. ``from_dict`` reads it back."""
        return {
            "actions": {name: str(action) for name, action in sorted(self.actions.items())},
            "default_action": str(self.default_action),
            "patterns": [
                {"name": p.name, "pattern": p.pattern, "ignore_case": p.ignore_case}
                for p in self.patterns
            ],
            "word_lists": [
                {"name": w.name, "words": list(w.words), "type": w.type} for w in self.word_lists
            ],
            "exceptions": [{"text": e.text, "type": e.type} for e in self.exceptions],
            "unsupported_language": str(self.unsupported_language),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, object]) -> PrivacyRules:
        def rows(key: str) -> Sequence[Mapping[str, object]]:
            return data.get(key, ())  # type: ignore[return-value]

        actions: Mapping[str, str] = data.get("actions", {})  # type: ignore[assignment]
        return cls(
            actions={str(name): PrivacyAction(value) for name, value in actions.items()},
            default_action=PrivacyAction(str(data.get("default_action", PrivacyAction.LABEL))),
            patterns=tuple(
                CustomPattern(
                    str(row["name"]), str(row["pattern"]), bool(row.get("ignore_case", False))
                )
                for row in rows("patterns")
            ),
            word_lists=tuple(
                WordList(
                    str(row["name"]),
                    tuple(row["words"]),  # type: ignore[arg-type]
                    str(row.get("type", "")),
                )
                for row in rows("word_lists")
            ),
            exceptions=tuple(
                ExceptionWord(
                    str(row["text"]), None if row.get("type") is None else str(row["type"])
                )
                for row in rows("exceptions")
            ),
            unsupported_language=UnsupportedLanguage(
                str(data.get("unsupported_language", UnsupportedLanguage.HOLD))
            ),
        )


def title_of(type: str) -> str:
    """The name of a type for a screen."""
    return TITLES.get(type, type.removeprefix(CUSTOM_PREFIX))


class CompiledPattern(Protocol):
    """The part of an RE2 pattern that the detectors use."""

    def finditer(self, text: str) -> Iterator[re.Match[str]]: ...


def compile_pattern(rule: CustomPattern) -> CompiledPattern:
    """Check and compile a customer pattern. Raises ``RuleError`` when it cannot be used."""
    if not rule.pattern or len(rule.pattern) > MAX_PATTERN_LENGTH:
        raise RuleError(
            f'The pattern of "{rule.name}" must have from 1 to {MAX_PATTERN_LENGTH} characters.',
            "Shorten the pattern, or use a word list.",
        )
    try:
        import re2  # type: ignore[import-not-found, import-untyped]
    except ImportError:
        raise RuleError(
            "Rules by pattern are not available in this version of the app.",
            "Use a word list, or update the app.",
        ) from None
    options = re2.Options()
    options.case_sensitive = not rule.ignore_case
    options.log_errors = False
    try:
        compiled = re2.compile(rule.pattern, options=options)
    except re2.error as error:
        reason = error.args[0] if error.args else error
        if isinstance(reason, bytes):
            reason = reason.decode("utf-8", "replace")
        raise RuleError(
            f'The pattern of "{rule.name}" cannot be read: {reason}.',
            "Check the brackets and signs. Look-around and back-references are not supported.",
        ) from error
    if compiled.search("") is not None:
        raise RuleError(
            f'The pattern of "{rule.name}" also matches an empty text.',
            "Make at least one part of the pattern required.",
        )
    return cast(CompiledPattern, compiled)
