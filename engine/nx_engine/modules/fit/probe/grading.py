"""Let the graders of a test set decide whether an answer is right.

The same fact can be written in many ways, so a comparison of texts would call right answers wrong. The
real `evaluation` module has these two calls. They are not in its contract yet, so `graders_of` looks
whether they are there. Without them, a probe cannot start.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, cast, runtime_checkable

from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.evaluation import AnswerGrade, AnswerToGrade, Evaluation
from nx_engine.contracts.llm import CallContext, CancelToken


@runtime_checkable
class Graders(Protocol):
    def grade_answers(
        self,
        test_set_id: str,
        answers: Sequence[AnswerToGrade],
        *,
        version: int | None = None,
        purpose: Purpose = Purpose.JUDGE_REPORTING,
        context: CallContext | None = None,
        cancel: CancelToken | None = None,
    ) -> Sequence[AnswerGrade]: ...

    def judge_models(self, test_set_id: str, *, version: int | None = None) -> Sequence[str]: ...


def graders_of(evaluation: Evaluation) -> Graders | None:
    return cast(Graders, evaluation) if isinstance(evaluation, Graders) else None
