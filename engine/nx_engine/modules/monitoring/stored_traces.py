"""Reads the stored live requests for the sample and for the words of the questions (MON-3).

`traces` decides what may be stored, removes personal data before it writes anything, and forgets a
request when the yes is taken back or its time is over. So this file keeps nothing: each request is
asked for again right before it is used.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import datetime
from typing import Literal, cast

from nx_engine.contracts.evaluation import LiveScore
from nx_engine.contracts.llm import Message
from nx_engine.contracts.traces import (
    MAX_LIMIT,
    AgentTrace,
    Origin,
    TraceFilter,
    TraceGrade,
    TraceNotFoundError,
    Traces,
)
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.modules.monitoring.ports import LiveTrace

_NOT_THERE = "This app cannot store live requests yet."
_ROLES = ("system", "user", "assistant")


class StoredTraces:
    def __init__(self, find: Callable[[], Traces]) -> None:
        self._find = find

    def problem(self, project_id: str) -> str | None:
        try:
            return self._find().why_none(project_id)
        except ModuleNotAvailableError:
            return _NOT_THERE

    def between(self, line_id: str, since: datetime, until: datetime) -> Iterator[LiveTrace]:
        """Only from the gateway. Imported ones come from other tools and other models."""
        try:
            traces = self._find()
        except ModuleNotAvailableError:
            return
        where = TraceFilter(
            line_id=line_id, since=since, until=until, origins=frozenset({Origin.GATEWAY})
        )
        cursor = None
        while True:
            page = traces.list_traces(where, cursor=cursor, limit=MAX_LIMIT)
            yield from (to_live(it) for it in page.items)
            cursor = page.next_cursor
            if cursor is None:
                return

    def get(self, trace_id: str) -> LiveTrace | None:
        try:
            return to_live(self._find().get_trace(trace_id))
        except (TraceNotFoundError, ModuleNotAvailableError):
            return None

    def count(self, project_id: str) -> int:
        try:
            return self._find().counts(TraceFilter(project_id=project_id)).stored
        except ModuleNotAvailableError:
            return 0

    def note_grade(self, trace_id: str, score: LiveScore) -> None:
        """Without the reason, because it may quote the user."""
        if score.is_good is None:
            return
        grade = TraceGrade(
            grader=score.judge_key or "",
            grader_name=score.judge_name or "",
            is_good=score.is_good,
        )
        with suppress(ModuleNotAvailableError):
            self._find().note_grade(trace_id, grade)


def to_live(trace: AgentTrace) -> LiveTrace:
    messages = tuple(
        Message(role=cast(Literal["system", "user", "assistant"], it.role), content=it.text)
        for it in trace.messages
        if it.role in _ROLES
    )
    return LiveTrace(
        id=trace.id,
        at=trace.at,
        task=trace.task,
        version_id=trace.version_id,
        messages=messages,
        answer=trace.answer_text,
        can_be_scored=trace.is_complete
        and trace.is_text_only
        and len(messages) == len(trace.messages)
        and messages[-1:] != ()
        and messages[-1].role == "user"
        and bool(trace.question.strip() and trace.answer_text.strip()),
        local_only=trace.local_only,
    )
