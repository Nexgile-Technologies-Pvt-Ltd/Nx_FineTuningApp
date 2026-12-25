"""The grader "human": a person decides."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar

from nx_engine.modules.evaluation.graders.base import (
    Grade,
    GraderInput,
    GraderKind,
    GradeStatus,
    Setting,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class HumanLabel:
    passed: bool
    reason: str
    by: str
    at: datetime


type FindLabel = Callable[[str, str], HumanLabel | None]
"""Takes the ID of a stored answer and the rule, in the words that the person got."""


class HumanGrader:
    about: ClassVar = GraderKind(
        kind="human",
        label="A person",
        use_for="Cases that only an expert can judge.",
        settings=(
            Setting(
                name="instructions",
                label="What the person should check",
                default="Is the answer right, and would you send it?",
                kind="long_text",
            ),
        ),
    )

    def __init__(self, settings: Mapping[str, object], find: FindLabel) -> None:
        self.instructions = str(self.about.read(settings)["instructions"])
        self._find = find

    def grade(self, item: GraderInput) -> Grade:
        label = self._find(item.answer_id, self.instructions) if item.answer_id else None
        if label is None:
            return Grade(
                status=GradeStatus.WAITING,
                reason="A person has to look at this answer. Until then it does not count as "
                "passed.",
            )
        reason = label.reason or f"{label.by} gave no reason."
        return Grade(
            status=GradeStatus.PASSED if label.passed else GradeStatus.FAILED,
            score=1.0 if label.passed else 0.0,
            reason=reason,
            details={"by": label.by, "at": label.at.isoformat()},
        )
