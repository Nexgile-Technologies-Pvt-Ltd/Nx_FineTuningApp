"""A conversation of an agent is for training or for testing, and never for both (TRC-6).

`traces` knows what its conversations are used for. It cannot see a case that somebody types or
brings in from a file, so this module asks before such a case goes into a test set.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from nx_engine.contracts.traces import CaseSide, Traces
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.modules.evaluation.cases import CaseOrigin, CaseText, NewCase
from nx_engine.modules.evaluation.testsets import CasesNotValidError

WHY = (
    "nearly the same as a conversation that is for training, so the model may have learned the "
    "answer."
)


class UsedForTrainingError(CasesNotValidError):
    code = "evaluation.cases_used_for_training"
    status = 409
    next_step = "Leave these cases out, or ask something else."


class Conversations:
    """`find` raises `ModuleNotAvailableError` while the module `traces` is off."""

    def __init__(self, find: Callable[[], Traces]) -> None:
        self._find = find

    def for_training(self, project_id: str, cases: Sequence[NewCase]) -> list[int]:
        """The places of the cases that a model may have learned. The public sets are left out:
        everybody knows them, and no agent of the user wrote them."""
        places = [n for n, case in enumerate(cases) if case.origin is not CaseOrigin.PUBLIC_SET]
        if not places:
            return []
        try:
            found = self._find().sides_like(project_id, [said(cases[n].text) for n in places])
        except ModuleNotAvailableError:
            return []
        not_for_tests = {CaseSide.TRAINING, CaseSide.KEPT_OUT}
        return [
            place for n, place in enumerate(places) if found.get(n, frozenset()) & not_for_tests
        ]

    def refuse_training(self, project_id: str, cases: Sequence[NewCase]) -> None:
        taken = self.for_training(project_id, cases)
        if not taken:
            return
        if len(cases) == 1:
            raise UsedForTrainingError(f"This case asks {WHY}")
        raise UsedForTrainingError(
            f"{len(taken)} of these {len(cases)} cases ask {WHY}",
            [f"Case {place + 1}." for place in taken],
        )


def said(text: CaseText) -> list[str]:
    """What the user says in a case, the first message first."""
    return [*(turn.content for turn in text.history if turn.role == "user"), text.question]
