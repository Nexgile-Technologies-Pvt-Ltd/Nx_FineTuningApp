"""Keeps complete answers, so that the same question is not paid for twice."""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, func, select

from nx_engine.contracts.llm import GenerateRequest
from nx_engine.core.types import utc_now
from nx_engine.modules.llm.connections import OpenSession
from nx_engine.modules.llm.models import AnswerRow

KEEP_DAYS = 30
"""How long an answer is kept (proposed). A hosted model can change behind the same name, so an
answer must not live for ever."""

_FORMAT = "nx.llm.answer/v1"


@dataclass(frozen=True, slots=True, kw_only=True)
class KeptAnswer:
    model_version: str
    text: str
    reasoning: str | None
    settings_not_used: tuple[str, ...]
    answered_at: datetime


def key_of(request: GenerateRequest, *, target: str) -> str:
    """The digest of everything that shapes the answer.

    `target` names what runs: the digest of local weights, or the connection and the name of
    the model there. Who asks, and for what, does not shape the answer, so it is not part of it.
    """
    parts = {
        "format": _FORMAT,
        "model": request.model_id,
        "version": request.version_id,
        "target": target,
        "messages": [[message.role, message.content] for message in request.messages],
        "max_output_tokens": request.max_output_tokens,
        "max_reasoning_tokens": request.max_reasoning_tokens,
        "temperature": request.temperature,
        "top_p": request.top_p,
        "seed": request.seed,
        "stop": list(request.stop),
        "schema": request.response_schema,
        "sample": request.sample,
    }
    text = json.dumps(parts, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


class Answers:
    def __init__(
        self,
        session: OpenSession,
        read_session: OpenSession,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._session = session
        self._read = read_session
        self._now = now
        self._lock = threading.Lock()
        self.forgotten = 0
        """How often everything was forgotten. A call reads it before it asks, so that an answer
        from before does not come back afterwards."""

    def find(self, key: str) -> KeptAnswer | None:
        with self._read() as session:
            row = session.get(AnswerRow, key)
            if row is None or row.expires_at <= self._now():
                return None
            return KeptAnswer(
                model_version=row.model_version,
                text=row.text,
                reasoning=row.reasoning,
                settings_not_used=tuple(filter(None, row.settings_not_used.split(","))),
                answered_at=row.answered_at,
            )

    def keep(self, key: str, model_id: str, answer: KeptAnswer, *, asked_in: int) -> None:
        """`asked_in` is `forgotten` as it was before the question was sent."""
        now = self._now()
        with self._lock, self._session() as session:
            if asked_in != self.forgotten:
                return
            session.execute(delete(AnswerRow).where(AnswerRow.expires_at <= now))
            session.merge(
                AnswerRow(
                    key=key,
                    model_id=model_id,
                    model_version=answer.model_version,
                    text=answer.text,
                    reasoning=answer.reasoning,
                    settings_not_used=",".join(answer.settings_not_used),
                    answered_at=answer.answered_at,
                    expires_at=now + timedelta(days=KEEP_DAYS),
                )
            )

    def count(self) -> int:
        with self._read() as session:
            return session.scalar(select(func.count()).select_from(AnswerRow)) or 0

    def clear(self) -> int:
        with self._lock, self._session() as session:
            self.forgotten += 1
            count = session.scalar(select(func.count()).select_from(AnswerRow)) or 0
            session.execute(delete(AnswerRow))
        return count
