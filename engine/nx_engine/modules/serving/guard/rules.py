"""What a user can set for the guardrails of one model line."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, StringConstraints, model_validator

from nx_engine.core.types import ContractModel
from nx_engine.modules.serving.guard.patterns import Pattern, PatternError
from nx_engine.modules.serving.guard.ready import ReadyFinder

MOST_RULES = 50
MOST_WORDS = 5_000
DEFAULT_MESSAGE = "This was stopped by a rule of the model line."

type Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
type RuleId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,40}$")]
type Entry = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]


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
    id: RuleId
    name: Name
    kind: GuardRuleKind
    applies_to: list[GuardDirection] = Field(min_length=1, max_length=2)
    action: GuardAction
    enabled: bool = True
    words: list[Entry] = Field([], max_length=MOST_WORDS)
    pattern: str = Field("", max_length=500, description="In the syntax of RE2.")
    ignore_case: bool = False
    ready: ReadyFinder | None = None
    question: str = Field(
        "", max_length=500, description="For a small model. “Yes” means that the rule applies."
    )
    model_id: str | None = Field(
        None, max_length=200, description="The small model in the catalogue."
    )

    @model_validator(mode="after")
    def _is_complete(self) -> Self:
        if len(set(self.applies_to)) != len(self.applies_to):
            raise ValueError("A rule names each direction once.")
        if self.kind is GuardRuleKind.WORDS and not any(
            letter.isalnum() for word in self.words for letter in word
        ):
            raise ValueError(f"Add at least one word to the rule “{self.name}”.")
        if self.kind is GuardRuleKind.READY and self.ready is None:
            raise ValueError(f"Choose what the rule “{self.name}” looks for.")
        if self.kind is GuardRuleKind.PATTERN:
            try:
                Pattern(self.pattern, ignore_case=self.ignore_case)
            except PatternError as error:
                raise ValueError(f"The rule “{self.name}”: {error}") from None
        if self.kind is GuardRuleKind.MODEL:
            if not self.question.strip() or not self.model_id:
                raise ValueError(f"The rule “{self.name}” needs a question and a small model.")
            if self.action is GuardAction.REDACT:
                raise ValueError(
                    f"The rule “{self.name}” asks a model. It says yes or no, and not which words "
                    "it means. Choose to stop, to warn, or only to log."
                )
        return self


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

    @model_validator(mode="after")
    def _ids_are_different(self) -> Self:
        if len({rule.id for rule in self.rules}) != len(self.rules):
            raise ValueError("Two rules have the same ID.")
        return self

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
