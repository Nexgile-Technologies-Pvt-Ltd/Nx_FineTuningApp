"""Let the graders of a test set decide whether an answer is right.

The same fact can be written in many ways, so a comparison of texts would call right answers wrong. The
call is asked for in https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/16. Until the
`evaluation` module has it, `graders_of` gives None, and a probe cannot start.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol, cast, runtime_checkable

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.contracts.llm import CallContext


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerToGrade:
    question: str
    answer: str
    reference: str


class AnswerGrade(Protocol):
    @property
    def passed(self) -> bool | None: ...
    @property
    def reason(self) -> str: ...


@runtime_checkable
class Graders(Protocol):
    def grade_answers(
        self,
        test_set_id: str,
        answers: Sequence[Any],
        *,
        version: int | None = None,
        purpose: Purpose = Purpose.JUDGE_REPORTING,
        context: CallContext | None = None,
    ) -> Sequence[AnswerGrade]: ...

    def judge_models(self, test_set_id: str, *, version: int | None = None) -> Sequence[str]: ...


def graders_of(evaluation: Evaluation) -> Graders | None:
    return cast(Graders, evaluation) if isinstance(evaluation, Graders) else None
