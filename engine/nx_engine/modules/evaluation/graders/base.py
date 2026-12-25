"""What every grader has in common.

A grader takes the question, the answer and the reference, and says whether the
answer passed, with a reason that a person can read. A grader that cannot decide
says "error", and an error never counts as passed.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import ClassVar, Protocol

from nx_engine.contracts.evaluation import EvaluationError
from nx_engine.modules.evaluation.cases import CaseCheck, Passage, Turn


class GradeStatus(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    ERROR = "error"
    """The grader itself did not work. Never counts as passed."""
    WAITING = "waiting"
    """A person has to look at it first. Does not count as passed either."""
    NOT_GRADED = "not_graded"
    """The grader refused to judge this text. Does not count as passed either."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GraderInput:
    question: str
    answer: str
    reference: str | None = None
    history: Sequence[Turn] = ()
    passages: Sequence[Passage] = ()
    check: CaseCheck | None = None
    """What a case of a safety set expects."""
    answer_id: str | None = None
    """The stored answer. The human grader finds the person's label with it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Grade:
    status: GradeStatus
    reason: str
    """One or two plain sentences. It may quote the answer, so treat it like the case."""
    score: float | None = None
    """From 0 to 1. None when there is no result."""
    suggestion: str | None = None
    """For example another grader that fits better."""
    can_retry: bool = False
    """True for a problem that may go away, such as a model that is still loading."""
    details: Mapping[str, str | int | float | bool | None] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.status is GradeStatus.PASSED


def passed(reason: str, **more: object) -> Grade:
    values = {"score": 1.0} | more
    return Grade(status=GradeStatus.PASSED, reason=reason, **values)  # type: ignore[arg-type]


def failed(reason: str, **more: object) -> Grade:
    values = {"score": 0.0} | more
    return Grade(status=GradeStatus.FAILED, reason=reason, **values)  # type: ignore[arg-type]


def error(reason: str, **more: object) -> Grade:
    return Grade(status=GradeStatus.ERROR, reason=reason, **more)  # type: ignore[arg-type]


NO_REFERENCE = "This case has no right answer to compare with. Add one, or use another grader."


class GraderSettingsError(EvaluationError):
    code = "evaluation.grader_settings_not_valid"
    next_step = "Correct the settings of the grader, then try it on a sample answer."


type SettingValue = str | int | float | bool | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Setting:
    """One setting. The screen builds its form from this list."""

    name: str
    label: str
    default: SettingValue
    kind: str = "text"
    """"text", "long_text", "code", "number", "switch", "choice", "model" or "json"."""
    choices: Mapping[str, str] = field(default_factory=dict)
    """Value and label."""
    help: str = ""
    minimum: float | None = None
    maximum: float | None = None
    required: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class GraderKind:
    kind: str
    label: str
    use_for: str
    settings: Sequence[Setting] = ()
    newer_kind: str | None = None
    """For an own grader of a project: the kind of its newest version, when this is an older one."""

    def read(self, given: Mapping[str, object]) -> dict[str, SettingValue]:
        """Check settings and fill in the defaults. Raises GraderSettingsError."""
        known = {setting.name: setting for setting in self.settings}
        if unknown := sorted(set(given) - set(known)):
            raise GraderSettingsError(f"{self.label} has no setting “{unknown[0]}”.")
        return {name: _check(setting, given.get(name)) for name, setting in known.items()}


def _check(setting: Setting, value: object) -> SettingValue:
    if value is None or (value == "" and setting.kind != "switch"):
        if setting.required:
            raise GraderSettingsError(f"“{setting.label}” is missing.")
        return setting.default
    if setting.kind == "switch":
        if isinstance(value, bool):
            return value
        raise GraderSettingsError(f"“{setting.label}” is either on or off.")
    if setting.kind == "number":
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise GraderSettingsError(f"“{setting.label}” has to be a number.")
        low, high = setting.minimum, setting.maximum
        if (low is not None and value < low) or (high is not None and value > high):
            limits = f"at least {low:g}" if high is None else f"from {low or 0:g} to {high:g}"
            raise GraderSettingsError(f"“{setting.label}” has to be {limits}.")
        return value
    if not isinstance(value, str):
        raise GraderSettingsError(f"“{setting.label}” has to be text.")
    if setting.kind == "choice" and value not in setting.choices:
        allowed = ", ".join(setting.choices)
        raise GraderSettingsError(f"“{setting.label}” has to be one of these: {allowed}.")
    return value


class Grader(Protocol):
    about: ClassVar[GraderKind]

    def grade(self, item: GraderInput) -> Grade: ...


def shorten(text: str, limit: int = 80) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
