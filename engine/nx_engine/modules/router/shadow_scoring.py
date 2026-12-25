"""Scores the answers of a shadow, and the real ones to the same requests.

The gateway keeps the texts in memory until this fetches them, and `evaluation` stores none.
So a pair is scored once, and what is left of it is two times yes or no.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from nx_engine.contracts.llm import CancelToken, Message
from nx_engine.contracts.router import RouterNotFoundError
from nx_engine.modules.router.parts import Parts
from nx_engine.modules.router.shadow_store import ShadowStore, job_of

log = logging.getLogger(__name__)

#: So many pairs at the same time (proposed). Each one asks two models.
AT_ONCE = 4
#: The log brings an answer a moment after its texts.
_WAIT_FOR_THE_LOG = 15.0

type Take = Callable[[int], Sequence[Mapping[str, Any]]]
"""``GatewayLink.take_shadow_texts``."""


class ShadowScoring:
    def __init__(self, parts: Parts, store: ShadowStore, take: Take) -> None:
        self._parts = parts
        self._store = store
        self._take = take

    def work(self, stopping: threading.Event, cancel: CancelToken) -> None:
        """Score what waits at the gateway. Returns when nothing is left, or at the end."""
        with ThreadPoolExecutor(AT_ONCE, thread_name_prefix="router_scores") as pool:
            while not stopping.is_set() and (texts := self._take(AT_ONCE)):
                list(pool.map(lambda one: self._score(one, stopping, cancel), texts))

    def _score(
        self, texts: Mapping[str, Any], stopping: threading.Event, cancel: CancelToken
    ) -> None:
        try:
            line_id = self._store.get(texts["shadow_id"]).line_id
        except RouterNotFoundError:
            return
        if line_id is None:
            return
        good: tuple[bool | None, ...] = (None, None)
        problem = "The judge could not say for one of the two answers."
        try:
            scores = self._parts.evaluation.score_live_answers(
                line_id,
                [Message(role=m["role"], content=m["content"]) for m in texts["messages"]],
                (texts["real"], texts["shadow"]),
                job_id=job_of(texts["shadow_id"]),
                local_only=texts["local_only"],
                cancel=cancel,
            )
            good = tuple(score.is_good for score in scores)
        except Exception as error:
            # The type is enough to find it. A message of an unknown error could hold text.
            log.warning("Two answers could not be compared: %s", type(error).__name__)
            detail = getattr(error, "detail", None)
            problem = detail if isinstance(detail, str) else "Look at the log file."
        self._keep(texts["id"], good, problem, stopping)

    def _keep(
        self,
        answer_id: str,
        good: tuple[bool | None, ...],
        problem: str,
        stopping: threading.Event,
    ) -> None:
        real, shadow = good
        waited = 0.0
        while waited <= _WAIT_FOR_THE_LOG:
            if real is None or shadow is None:
                kept = self._store.not_scored(answer_id, problem)
            else:
                kept = self._store.scored(answer_id, real=real, shadow=shadow)
            if kept or stopping.wait(0.5):
                return
            waited += 0.5
