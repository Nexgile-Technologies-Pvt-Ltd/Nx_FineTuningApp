"""What the ``monitoring`` module needs from the rest of the app."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, cast

from sqlalchemy.orm import Session

from nx_engine.contracts.evaluation import LiveScore, LiveScorer
from nx_engine.contracts.llm import CancelToken, Message

type OpenSession = Callable[[], AbstractContextManager[Session]]
"""``core.db.session`` to change something, or ``core.db.read_session`` to look at it."""

type Publish = Callable[[str, Mapping[str, object]], None]
"""``core.events.publish(topic, data)``."""

type Clock = Callable[[], datetime]

_MAX_IN_LOG = 300


# Stored traffic, from `traces` (#83). Its contract does not exist yet, so these are the names
# that were proposed there: https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/9


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveTrace:
    """One request that may be stored and used for this, without personal data."""

    id: str
    at: datetime
    task: str | None
    version_id: str | None
    messages: tuple[Message, ...]
    """What the model got. The last one comes from the user."""
    answer: str
    can_be_scored: bool = True
    """False for an answer that was cut off, or with something else than text."""
    local_only: bool = False
    """The texts may not be sent to a hosted model."""

    @property
    def question(self) -> str:
        return next((it.content for it in reversed(self.messages) if it.role == "user"), "")


class LiveTraces(Protocol):
    """Consent, redaction and retention are decided behind this. What is not allowed never
    comes out of it."""

    @property
    def problem(self) -> str | None:
        """Why there are no stored requests at all."""
        ...

    def between(self, line_id: str, since: datetime, until: datetime) -> Iterator[LiveTrace]:
        """``since`` is included, ``until`` is not."""
        ...

    def get(self, trace_id: str) -> LiveTrace | None:
        """None when it may not be read any more."""
        ...


class LiveScoring(Protocol):
    """The two calls of `evaluation` that score an answer to a real user."""

    def live_scorer(self, line_id: str) -> LiveScorer: ...

    def score_live_answer(
        self,
        line_id: str,
        messages: Sequence[Message],
        answer: str,
        *,
        job_id: str,
        local_only: bool = False,
        cancel: CancelToken | None = None,
    ) -> LiveScore: ...


class NoTraces:
    """Until `traces` is there."""

    problem = "This app cannot store live requests yet."

    def between(self, line_id: str, since: datetime, until: datetime) -> Iterator[LiveTrace]:
        return iter(())

    def get(self, trace_id: str) -> LiveTrace | None:
        return None


def amount(count: int, one: str) -> str:
    """For example "1 row" and "1,200 rows"."""
    return f"{count:,} {one}" if count == 1 else f"{count:,} {one}s"


def one_line(text: str) -> str:
    """The activity log takes one short line. The whole text stays in the table."""
    line = " ".join(text.split())
    return line if len(line) <= _MAX_IN_LOG else line[: _MAX_IN_LOG - 1] + "…"


def texts_in(value: object) -> Iterator[str]:
    """Every text in a piece of JSON."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for part in value.values():
            yield from texts_in(part)
    elif isinstance(value, list):
        for part in value:
            yield from texts_in(part)


class _Later:
    def __init__(self, find: Callable[[], object]) -> None:
        self._find = find

    def __getattr__(self, name: str) -> Any:
        return getattr(self._find(), name)


def later[C](find: Callable[[], C]) -> C:
    """Looks another module up at each call. A module that is missing gives its error only
    when it is needed."""
    return cast(C, _Later(find))
