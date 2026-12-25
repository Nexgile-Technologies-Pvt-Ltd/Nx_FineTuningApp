"""What a user can set for the guardrails of one model line."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated

from pydantic import Field, StringConstraints

from nx_engine.contracts.serving import ServingError
from nx_engine.core.types import ContractModel
from nx_engine.modules.serving.guard.patterns import Pattern, PatternError
from nx_engine.modules.serving.guard.ready import ReadyFinder

MOST_RULES = 50
MOST_WORDS = 5_000
DEFAULT_MESSAGE = "This was stopped by a rule of the model line."

_Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
_RuleId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,40}$")]
_Word = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]


class RuleError(ServingError):
    """A rule that cannot work as it stands."""

    code = "serving.guardrail_rule"
    status = 422
    next_step = "Correct the rule and save it again."


class GuardMode(StrEnum):
    OFF = "off"
    TEST = "test"
    """Every rule is checked and logged, and nothing is changed or stopped."""
    ON = "on"


class GuardDirection(StrEnum):
    QUESTION = "question"
    """What goes in: the messages with the roles "user" and "tool"."""
    ANSWER = "answer"
    """What comes out: the text, the reasoning steps, and what the model sends to tools."""


class GuardAction(StrEnum):
    BLOCK = "block"
    REDACT = "redact"
    """Put "[removed]" in its place."""
    WARN = "warn"
    """Let it through, and name the rule in the answer to the agent."""
    LOG = "log"


class GuardRuleKind(StrEnum):
    WORDS = "words"
    PATTERN = "pattern"
    READY = "ready"
    MODEL = "model"
    """A small model answers a question about the text with yes or no."""


class WhenCheckFails(StrEnum):
    CLOSED = "closed"
    """Stop the request. Nothing unchecked goes through."""
    OPEN = "open"
    """Let it through. The log says that nobody checked it."""


class GuardRule(ContractModel):
    id: _RuleId
    name: _Name
    kind: GuardRuleKind
    applies_to: list[GuardDirection] = Field(min_length=1, max_length=2)
    action: GuardAction
    enabled: bool = True
    words: list[_Word] = Field([], max_length=MOST_WORDS)
    pattern: str = Field("", max_length=500, description="In the syntax of RE2.")
    ignore_case: bool = False
    ready: ReadyFinder | None = None
    question: str = Field(
        "", max_length=500, description="For a small model. “Yes” means that the rule applies."
    )
    model_id: str | None = Field(
        None, max_length=200, description="The small model in the catalogue."
    )


class Guardrails(ContractModel):
    """The settings of one model line."""

    mode: GuardMode = GuardMode.OFF
    when_check_fails: WhenCheckFails = WhenCheckFails.CLOSED
    message: str = Field(
        DEFAULT_MESSAGE,
        min_length=1,
        max_length=500,
        description="What the caller reads when something was stopped.",
    )
    rules: list[GuardRule] = Field([], max_length=MOST_RULES)

    @property
    def is_active(self) -> bool:
        return self.mode is not GuardMode.OFF and any(rule.enabled for rule in self.rules)

    @property
    def small_models(self) -> set[str]:
        """The models that have to run for these rules."""
        if self.mode is GuardMode.OFF:
            return set()
        return {
            rule.model_id
            for rule in self.rules
            if rule.enabled and rule.kind is GuardRuleKind.MODEL and rule.model_id
        }


def require_sound(settings: Guardrails) -> None:
    """Raises RuleError for the first rule that cannot work, in words for the person."""
    if len({rule.id for rule in settings.rules}) != len(settings.rules):
        raise RuleError("Two rules have the same ID.")
    for rule in settings.rules:
        if mistake := _mistake(rule):
            raise RuleError(f"The rule “{rule.name}”: {mistake}")


def _mistake(rule: GuardRule) -> str | None:
    if len(set(rule.applies_to)) != len(rule.applies_to):
        return "Name each direction once."
    match rule.kind:
        case GuardRuleKind.WORDS:
            for word in rule.words:
                if not any(letter.isalnum() for letter in word):
                    return f"“{word}” has no letter and no digit."
            if not rule.words:
                return "Add at least one word."
        case GuardRuleKind.READY:
            if rule.ready is None:
                return "Choose what it finds."
        case GuardRuleKind.PATTERN:
            try:
                Pattern(rule.pattern, ignore_case=rule.ignore_case)
            except PatternError as error:
                return str(error)
        case GuardRuleKind.MODEL:
            if not rule.question.strip() or not rule.model_id:
                return "It needs a question and a small model."
            if rule.action is GuardAction.REDACT:
                return (
                    "A small model says yes or no, and not which words it means. Choose to stop, "
                    "to warn, or only to log."
                )
    return None
