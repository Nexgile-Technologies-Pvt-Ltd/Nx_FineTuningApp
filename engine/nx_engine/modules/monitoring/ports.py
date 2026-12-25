"""What the ``monitoring`` module needs from the rest of the app."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, cast

from sqlalchemy.orm import Session

type OpenSession = Callable[[], AbstractContextManager[Session]]
"""``core.db.session`` to change something, or ``core.db.read_session`` to look at it."""

type Publish = Callable[[str, Mapping[str, object]], None]
"""``core.events.publish(topic, data)``."""

type Clock = Callable[[], datetime]

_MAX_IN_LOG = 300


# Stored traffic, from `traces` (#83). Its contract does not exist yet, so these are the names
# that were proposed there: https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/9


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveMessage:
    role: str
    content: str


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveTrace:
    """One request that may be stored and used for this, without personal data."""

    id: str
    at: datetime
    task: str | None
    version_id: str | None
    messages: tuple[LiveMessage, ...]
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


# Scores for live answers, from `evaluation`. Asked for in
# https://github.com/Nexgile-Technologies-Pvt-Ltd/Nx_FineTuningApp/issues/16


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveScorer:
    """Who would score now. It costs nothing to ask this."""

    problem: str | None = None
    """Why nothing can be scored, for example because nobody checked the judge."""
    next_step: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveScore:
    is_good: bool | None
    """As good as the answer of the reference. None: the judge gave no result."""
    reference_key: str
    """Changes when the model, its version or its prompt changes."""
    reference_name: str
    judge_key: str
    judge_name: str


class LiveScoring(Protocol):
    """Asks the reference the same question, and then a checked judge about both answers."""

    def scorer(self, line_id: str) -> LiveScorer: ...

    def score(
        self, line_id: str, trace: LiveTrace, *, job_id: str, is_closing: Callable[[], bool]
    ) -> LiveScore:
        """Raises when it cannot go on, for example because the budget is used up."""
        ...


class NoTraces:
    """Until `traces` is there."""

    problem = "This app cannot store live requests yet."

    def between(self, line_id: str, since: datetime, until: datetime) -> Iterator[LiveTrace]:
        return iter(())

    def get(self, trace_id: str) -> LiveTrace | None:
        return None


class NoScoring:
    """Until `evaluation` can score answers that were already given."""

    def scorer(self, line_id: str) -> LiveScorer:
        return LiveScorer(
            problem="This app cannot score live answers yet.",
            next_step="Update the app. Until then, the checks on the schedule test the model.",
        )

    def score(
        self, line_id: str, trace: LiveTrace, *, job_id: str, is_closing: Callable[[], bool]
    ) -> LiveScore:
        raise NotImplementedError


def one_line(text: str) -> str:
    """The activity log takes one short line. The whole text stays in the table."""
    line = " ".join(text.split())
    return line if len(line) <= _MAX_IN_LOG else line[: _MAX_IN_LOG - 1] + "…"


class _Later:
    def __init__(self, find: Callable[[], object]) -> None:
        self._find = find

    def __getattr__(self, name: str) -> Any:
        return getattr(self._find(), name)


def later[C](find: Callable[[], C]) -> C:
    """Looks another module up at each call. A module that is missing gives its error only
    when it is needed."""
    return cast(C, _Later(find))
