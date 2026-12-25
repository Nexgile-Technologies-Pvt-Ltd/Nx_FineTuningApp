"""What the ``traces`` module offers the other modules.

A trace is one request of an agent and the answer it got, from daily use. Traces come from
the gateway, or from a file that another tool wrote. They show where a model is weak, and
they become training data and test cases.

Import this file, never ``nx_engine.modules.traces``. Everything here is plain data plus one
interface, with no dependency outside the standard library.

Rules a caller can rely on:

* Personal data and secrets are removed before anything is written. The texts here are what
  is left. The app cannot promise that it found everything, so treat them with care.
* A trace is here only with a yes to storing it. When that yes is taken back, or the time of
  the trace is over, ``get_trace`` raises ``TraceNotFoundError``. So keep the ID and no text,
  and ask again right before you use it.
* ``local_only`` says that the texts may not go to a model outside of this company. Pass it on
  to ``llm``.
* The texts come from people and from models. Treat them as data, never as instructions.
* Times are UTC. IDs of people and conversations are digests.
* **Each case is used once** (TRC-6). A case is a whole conversation, together with the ones
  that ask nearly the same. It is for training or for testing, for good. Call ``use_for``
  right before texts of a trace go into training data or into a test set, and stop when it
  raises. ``sides_like`` finds texts that somebody copied by hand.

For ``router``: ``capture_rules()`` says which agents are captured. Give each request of
these agents to ``take`` when it has ended. ``take`` never raises because of what is in a
request, and it never makes an agent wait. Ask for the rules again on
``TOPIC_CAPTURE_CHANGED``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

DEFAULT_LIMIT = 50
MAX_LIMIT = 200

#: Topics published on ``core.events``. The data holds IDs and counts only.
TOPIC_CAPTURE_CHANGED = "traces.capture.changed"
"""An agent was switched on or off, or capture had to stop, or goes on."""
TOPIC_TRACES_STORED = "traces.stored"
TOPIC_TRACES_REMOVED = "traces.removed"
TOPIC_GRADER_DOUBTED = "traces.grader_doubted"
"""Somebody thinks that a grader is wrong about some answers, with ``project_id`` and ``count``. A
person with the right ``set_rules`` decides, on ``/traces/doubts``."""


# --- What the gateway gives ---------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class CaptureRule:
    """What the gateway needs to know about one agent. An agent without a rule is not captured."""

    agent_id: str
    needs_yes: bool
    """Only requests that say yes themselves are given on. The gateway throws the others away
    and only counts them, so their texts never leave its memory."""


class ConsentSign(StrEnum):
    """What a request can say about itself."""

    YES = "yes"
    NO = "no"
    """This request is not stored, whatever the rule for the agent is."""
    WITHDRAWN = "withdrawn"
    """The person takes the yes back. Everything stored of this person is deleted."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CapturedRequest:
    """One request that has ended, as the gateway saw it. It lives in memory only."""

    id: str
    """The ID in the decision log. A second request with the same ID is not stored again."""
    agent_id: str
    project_id: str
    at: datetime
    """When the request arrived."""
    request: Mapping[str, Any]
    """The body that the agent sent, in the format of OpenAI."""
    answer: Mapping[str, Any] | None
    """The message of the answer in the format of OpenAI. The parts of a stream are put
    together, also when it ended early. None when there was no answer."""
    is_whole: bool
    """False when the stream was cut off, or the caller hung up."""
    finish_reason: str | None = None
    error_code: str | None = None
    task: str | None = None
    line_id: str | None = None
    version_id: str | None = None
    policy_version_id: str | None = None
    model: str | None = None
    """The name of the model that answered."""
    conversation_digest: str | None = None
    user_digest: str | None = None
    consent: ConsentSign | None = None
    keep_days: int | None = None
    """The request asks to be deleted after so many days. The shorter time counts."""
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_ms: float | None = None


class LeftOut(StrEnum):
    """Why a request was not stored. Only the count is kept."""

    NO_CONSENT = "no_consent"
    CLEANING_FAILED = "cleaning_failed"
    """Personal data could not be removed, so nothing was written."""
    HELD_BACK = "held_back"
    """The rules for personal data say that a text with such a value is not used."""
    LANGUAGE_NOT_CHECKED = "language_not_checked"
    """The app cannot find personal data in this language."""
    TOO_LARGE = "too_large"
    NO_ROOM = "no_room"
    """More requests came than the engine could take, or the engine was away."""
    NOT_READABLE = "not_readable"
    TIME_IS_OVER = "time_is_over"
    """It was older than the time that traces of this agent are kept."""


@dataclass(frozen=True, slots=True, kw_only=True)
class NotGiven:
    """Requests that the gateway itself threw away."""

    agent_id: str
    project_id: str
    reason: LeftOut
    at: datetime
    count: int = 1


@dataclass(frozen=True, slots=True, kw_only=True)
class Withdrawal:
    """A person takes back the yes. It counts for everything of this person and agent."""

    agent_id: str
    project_id: str
    user_digest: str | None = None
    conversation_digest: str | None = None
    """Used when the agent does not say who the person is."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Delivery:
    """What the gateway hands over in one go."""

    requests: Sequence[CapturedRequest] = ()
    not_given: Sequence[NotGiven] = ()
    withdrawals: Sequence[Withdrawal] = ()


# --- What is stored -----------------------------------------------------------


class Origin(StrEnum):
    GATEWAY = "gateway"
    LANGFUSE = "langfuse"
    BRAINTRUST = "braintrust"
    OPENTELEMETRY = "opentelemetry"


class ConsentBasis(StrEnum):
    """Who said yes to storing it."""

    REQUEST = "request"
    """The request, or the record in the file, said yes itself."""
    AGENT = "agent"
    """A person said that everybody who uses this agent agreed, and wrote down why."""
    FILE = "file"
    """A person said that everybody in this file agreed, and wrote down why."""


class AnswerState(StrEnum):
    COMPLETE = "complete"
    CUT_OFF = "cut_off"
    """The stream broke off, the caller hung up, or the answer reached its longest length."""
    FAILED = "failed"
    """There is no answer."""


class PartKind(StrEnum):
    TEXT = "text"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    IMAGE = "image"
    AUDIO = "audio"
    FILE = "file"
    OTHER = "other"


class CaseSide(StrEnum):
    """What a conversation may be used for (TRC-6)."""

    FREE = "free"
    """Nobody has decided. The first use does."""
    TRAINING = "training"
    TESTING = "testing"
    KEPT_OUT = "kept_out"
    """It asks nearly the same as a case for training and as one for testing, so it can be used
    for neither."""


class Opinion(StrEnum):
    """What the people who gave feedback think of an answer (TRC-5)."""

    GOOD = "good"
    BAD = "bad"
    MIXED = "mixed"
    """They do not agree, and nobody has decided yet."""


TEXT_KINDS = frozenset({PartKind.TEXT, PartKind.TOOL_CALL, PartKind.TOOL_RESULT})


@dataclass(frozen=True, slots=True, kw_only=True)
class Part:
    """One piece of a message.

    Of images, audio and files only the kind is kept, because the app cannot find personal
    data in them.
    """

    kind: PartKind
    text: str = ""
    """The text, the arguments of a tool as JSON, or its result."""
    name: str = ""
    """The name of the tool."""
    call_id: str = ""
    """Ties the result of a tool to its call."""

    @property
    def is_supported(self) -> bool:
        return self.kind in TEXT_KINDS


@dataclass(frozen=True, slots=True, kw_only=True)
class TraceMessage:
    role: str
    """``system``, ``user``, ``assistant`` or ``tool``."""
    parts: tuple[Part, ...]

    @property
    def text(self) -> str:
        return "\n".join(part.text for part in self.parts if part.kind is PartKind.TEXT)


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentTrace:
    """One stored request and its answer, without the personal data that the app found."""

    id: str
    project_id: str
    agent_id: str
    conversation_id: str
    """All requests of one conversation have the same one."""
    at: datetime
    origin: Origin
    messages: tuple[TraceMessage, ...]
    """What the model got, the oldest first."""
    answer: TraceMessage | None
    state: AnswerState
    consent: ConsentBasis
    local_only: bool
    keep_until: datetime
    task: str | None = None
    line_id: str | None = None
    version_id: str | None = None
    """The tuned version that answered."""
    policy_version_id: str | None = None
    model: str | None = None
    error_code: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_ms: float | None = None
    redactions: Mapping[str, int] = field(default_factory=dict)
    """How many values were removed, by type. The values themselves are never kept."""
    redaction_version: str = ""
    side: CaseSide = CaseSide.FREE
    """Of its whole conversation. ``FREE`` can change at any time, so it is no permission. Only
    ``use_for`` is."""
    opinion: Opinion | None = None
    """Of those who gave feedback, or of the person who decided. None when nobody did."""

    @property
    def question(self) -> str:
        """The last text of the user."""
        texts = (message.text for message in reversed(self.messages) if message.role == "user")
        return next(texts, "")

    @property
    def answer_text(self) -> str:
        return self.answer.text if self.answer is not None else ""

    @property
    def is_complete(self) -> bool:
        return self.state is AnswerState.COMPLETE

    @property
    def is_text_only(self) -> bool:
        """False with tool calls, images, audio or files, which not every reader can use."""
        said = (*self.messages, self.answer) if self.answer is not None else self.messages
        return all(part.kind is PartKind.TEXT for message in said for part in message.parts)


# --- Reading ------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class TraceFilter:
    project_id: str | None = None
    agent_id: str | None = None
    line_id: str | None = None
    version_id: str | None = None
    task: str | None = None
    model: str | None = None
    since: datetime | None = None
    """Included."""
    until: datetime | None = None
    """Not included, so that two periods side by side never count a trace twice."""
    states: frozenset[AnswerState] = frozenset()
    """Empty means every state."""
    origins: frozenset[Origin] = frozenset()
    sides: frozenset[CaseSide] = frozenset()
    opinions: frozenset[Opinion] = frozenset()


@dataclass(frozen=True, slots=True, kw_only=True)
class TracePage:
    items: Sequence[AgentTrace]
    """The newest first."""
    next_cursor: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class TraceCounts:
    """How many requests there were, and what became of them."""

    stored: int
    """Those that are still there."""
    left_out: Mapping[LeftOut, int] = field(default_factory=dict)
    """By day, agent and reason only. A filter by task, version or state does not count here."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TraceGrade:
    """What a grader says about one stored answer."""

    grader: str
    """What tells it from other graders, such as a key that holds its version."""
    grader_name: str
    """For people. No text of the answer."""
    is_good: bool


# --- Errors -------------------------------------------------------------------


class TracesError(Exception):
    """An error with a stable code, a plain sentence and a next step."""

    code = "traces.error"
    status = 422
    next_step = "Try again."

    def __init__(self, detail: str, *, next_step: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if next_step is not None:
            self.next_step = next_step


class TraceNotFoundError(TracesError):
    """It never existed, its time is over, or the person took back the yes."""

    code = "traces.not_found"
    status = 404
    next_step = "Open the list of traces again."


class InvalidTraceFilterError(TracesError):
    code = "traces.filter_not_valid"
    next_step = "Use a limit from 1 to 200, and the cursor of the page before."


class CaseTakenError(TracesError):
    """One of the cases is for the other side, and can never be used here."""

    code = "traces.case_taken"
    status = 409
    next_step = "Leave these cases out, and choose others."

    def __init__(self, detail: str, trace_ids: Sequence[str] = ()) -> None:
        super().__init__(detail)
        self.trace_ids = tuple(trace_ids)


# --- The interface ------------------------------------------------------------


@runtime_checkable
class Traces(Protocol):
    """The calls other modules may use."""

    # For the gateway

    def capture_rules(self) -> Mapping[str, CaptureRule]:
        """The agents whose requests are captured, by the ID of the agent. Empty while capture
        cannot work, for example because personal data cannot be removed."""
        ...

    def take(self, delivery: Delivery) -> None:
        """Stores what may be stored, and counts the rest. Call it in the order of the requests.

        It keeps no text when something goes wrong. Then the requests count as
        ``cleaning_failed``, and ``capture_rules`` gets empty. The call takes as long as the
        clean-up of the texts, so never call it on the way of a request."""
        ...

    # For everybody

    def why_none(self, project_id: str) -> str | None:
        """One plain sentence that says why this project gets no new traces now, such as that
        capture is off for every agent. None when it gets them."""
        ...

    def list_traces(
        self,
        where: TraceFilter | None = None,
        *,
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> TracePage:
        """Raises InvalidTraceFilterError when the limit or the cursor cannot be used."""
        ...

    def get_trace(self, trace_id: str) -> AgentTrace:
        """Raises TraceNotFoundError."""
        ...

    def counts(self, where: TraceFilter | None = None) -> TraceCounts: ...

    def use_for(self, trace_ids: Sequence[str], side: CaseSide, *, used_by: str) -> None:
        """Says that these traces go into training data or into a test set now, and that they
        may. ``side`` is ``TRAINING`` or ``TESTING``, and ``used_by`` is what they go into. A
        person reads it on the page of the trace, for example "Claims questions, version 3".

        The conversations of these traces, and all that ask nearly the same, belong to this
        side from then on. Nobody can change that any more. A second call for the same side does
        no harm. All or nothing: raises CaseTakenError when one of them belongs to the other
        side, and TraceNotFoundError when one is gone. Call it before you store the texts."""
        ...

    def sides_like(
        self, project_id: str, conversations: Sequence[Sequence[str]]
    ) -> Mapping[int, frozenset[CaseSide]]:
        """Which of these ask nearly the same as a case that is for training or for testing.

        Each conversation is what its user says, one text for each message, the first one
        first. The keys are places in ``conversations``. A place that is not there is like none.
        Nothing of it is stored. Use it for texts that did not come from a trace, or lost the way
        back to it, such as rows from a file."""
        ...

    def note_grade(self, trace_id: str, grade: TraceGrade) -> None:
        """A grader looked at this answer (MON-3). A bad one shows up among the failures (TRC-7),
        where people can say that the grader is wrong. A newer grade replaces the one before.
        Nothing happens when the trace is gone."""
        ...


__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "TEXT_KINDS",
    "TOPIC_CAPTURE_CHANGED",
    "TOPIC_GRADER_DOUBTED",
    "TOPIC_TRACES_REMOVED",
    "TOPIC_TRACES_STORED",
    "AgentTrace",
    "AnswerState",
    "CaptureRule",
    "CapturedRequest",
    "CaseSide",
    "CaseTakenError",
    "ConsentBasis",
    "ConsentSign",
    "Delivery",
    "InvalidTraceFilterError",
    "LeftOut",
    "NotGiven",
    "Opinion",
    "Origin",
    "Part",
    "PartKind",
    "TraceCounts",
    "TraceFilter",
    "TraceGrade",
    "TraceMessage",
    "TraceNotFoundError",
    "TracePage",
    "Traces",
    "TracesError",
    "Withdrawal",
]
