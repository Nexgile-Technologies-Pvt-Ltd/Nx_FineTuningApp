"""Scores answers against those of the reference: the two of a shadow, or a new model's own
while its task moves in steps.

The gateway keeps the texts in memory until this fetches them, and `evaluation` stores none.
So an answer is scored once, and what is left of it is yes or no.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from nx_engine.contracts.llm import CancelToken, Message
from nx_engine.contracts.router import RouterNotFoundError
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.rollout_watch import RolloutWatch, scoring_job
from nx_engine.modules.router.shadow_store import ShadowStore, job_of

log = logging.getLogger(__name__)

#: So many at the same time (proposed). Each one asks two models.
AT_ONCE = 4
#: The log brings an answer a moment after its texts.
_WAIT_FOR_THE_LOG = 15.0

type Take = Callable[[int], Sequence[Mapping[str, Any]]]
"""``GatewayLink.take_shadow_texts``."""


type LineOf = Callable[[str], str | None]
"""The model line whose judge scores the answers of this move."""


@dataclass(frozen=True, slots=True)
class ScoringProblem:
    detail: str
    next_step: str | None


def why_not_scored(parts: Parts, line_id: str | None) -> ScoringProblem | None:
    """Why nobody can score the answers of a task that belongs to this model line."""
    if line_id is None:
        return ScoringProblem(
            "This task belongs to no model line, so no judge knows it.",
            "Choose the model line of this task in the policy.",
        )
    scorer = parts.evaluation.live_scorer(line_id)
    if scorer.problem is None:
        return None
    return ScoringProblem(scorer.problem, scorer.next_step)


class Scoring:
    def __init__(
        self, parts: Parts, shadows: ShadowStore, moves: RolloutWatch, line_of: LineOf, take: Take
    ) -> None:
        self._parts = parts
        self._shadows = shadows
        self._moves = moves
        self._line_of = line_of
        self._take = take

    def work(self, stopping: threading.Event, cancel: CancelToken) -> None:
        """Score what waits at the gateway. Returns when nothing is left, or at the end."""
        with ThreadPoolExecutor(AT_ONCE, thread_name_prefix="router_scores") as pool:
            while not stopping.is_set() and (texts := self._take(AT_ONCE)):
                list(pool.map(lambda one: self._score(one, stopping, cancel), texts))

    def _score(
        self, texts: Mapping[str, Any], stopping: threading.Event, cancel: CancelToken
    ) -> None:
        answers = [texts["real"]]
        if (move_id := texts["rollout_id"]) is not None:
            line_id, job = self._line_of(move_id), scoring_job(move_id)
        else:
            answers, job = [texts["real"], texts["shadow"]], job_of(texts["shadow_id"])
            try:
                line_id = self._shadows.get(texts["shadow_id"]).line_id
            except RouterNotFoundError:
                return
        if line_id is None:
            return
        good: tuple[bool | None, ...] = (None,) * len(answers)
        problem = "The judge could not say for one of the two answers."
        try:
            scores = self._parts.evaluation.score_live_answers(
                line_id,
                [Message(role=m["role"], content=m["content"]) for m in texts["messages"]],
                tuple(answers),
                job_id=job,
                local_only=texts["local_only"],
                cancel=cancel,
            )
            good = tuple(score.is_good for score in scores)
        except Exception as error:
            # The type is enough to find it. A message of an unknown error could hold text.
            log.warning("An answer could not be scored: %s", type(error).__name__)
            detail = getattr(error, "detail", None)
            problem = detail if isinstance(detail, str) else "Look at the log file."
        waited = 0.0
        while waited <= _WAIT_FOR_THE_LOG:
            if self._keep(texts, good, problem) or stopping.wait(0.5):
                return
            waited += 0.5

    def _keep(self, texts: Mapping[str, Any], good: tuple[bool | None, ...], problem: str) -> bool:
        """False when the log does not have the answer yet."""
        if texts["rollout_id"] is not None:
            return self._moves.scored(texts["id"], good[0])
        real, shadow = good
        if real is None or shadow is None:
            return self._shadows.not_scored(texts["id"], problem)
        return self._shadows.scored(texts["id"], real=real, shadow=shadow)
