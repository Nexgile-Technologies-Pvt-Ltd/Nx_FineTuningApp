"""The one client for every model call. No other module may call a model directly.

Owner: dev12 (E12.4). Plain Python on purpose, like `contracts/catalogue.py`.

    result = llm.generate(
        GenerateRequest(
            model_id="qwen3.8-27b",
            messages=(Message(role="user", content=prompt),),
            context=CallContext(project_id=project_id, line_id=line_id, job_id=job_id),
        ),
        Purpose.TEACHER,
    )
    if result.status is ResultStatus.COMPLETE:
        save(result.text, result.provenance)

Two kinds of trouble, kept apart:

* **Refused before the call.** Nothing was sent. `generate` raises a `CallRefusedError`: the
  licence, the budget or the outgoing data rule said no, or the text is too long for the model.
* **The service did something else than answer.** `generate` returns a result whose `status` is
  `CUT`, `EMPTY`, `INVALID`, `REFUSED`, `ERROR` or `CANCELLED`. What was used is recorded in each
  case.

The calls block. From async code use `asyncio.to_thread`, and for many prompts use
`generate_many`, which keeps the limit on parallel calls.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Literal, Protocol, runtime_checkable

from nx_engine.contracts.catalogue import LicenceDecision, Purpose

__all__ = [
    "BudgetRefusedError",
    "CallContext",
    "CallRefusedError",
    "CancelToken",
    "EgressRefusedError",
    "EmbedResult",
    "GenerateRequest",
    "GenerateResult",
    "LicenceRefusedError",
    "Llm",
    "LlmCallFailedError",
    "Message",
    "ModelNotAvailableError",
    "ModelNotReadyError",
    "ModelRoute",
    "Place",
    "Provenance",
    "Purpose",
    "PurposeRequiredError",
    "RequestNotValidError",
    "ResultStatus",
    "ServiceError",
    "StreamPiece",
    "TextTooLongError",
    "Usage",
    "check_request",
]


@dataclass(frozen=True, slots=True, kw_only=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True, kw_only=True)
class CallContext:
    """Who the call is for. It goes to the licence gate, the budget and the cost record."""

    project_id: str | None = None
    line_id: str | None = None
    job_id: str | None = None
    agent: str | None = None
    prompt_version: str | None = None
    """The version of your prompt template. Stored in the provenance (DAT-11)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GenerateRequest:
    model_id: str
    """The ID in the catalogue. The licence gate decides on this model."""

    messages: tuple[Message, ...]
    """At least one. The last one comes from the user."""

    context: CallContext = CallContext()
    version_id: str | None = None
    """A tuned version in the registry, built on `model_id`. It answers in place of its base."""

    endpoint_id: str | None = None
    """A model server that `serving` already runs for the caller, such as that of a test chat.
    Nothing else is started, and no connection is used. It has to run exactly this model or
    version. The caller stops it."""

    max_output_tokens: int = 1024
    """The longest answer, without reasoning steps."""

    max_reasoning_tokens: int | None = None
    """Room for reasoning steps on top of the answer, because most services count both together.
    None gives a hosted model 4,096 tokens and an open model none."""

    temperature: float = 0.0
    top_p: float | None = None
    seed: int | None = None
    stop: tuple[str, ...] = ()
    """Some services do not take each of these settings. `GenerateResult.settings_not_used`
    names those that were left out."""

    response_schema: Mapping[str, Any] | None = None
    """A JSON schema. The answer is checked against it and arrives in `GenerateResult.data`."""

    schema_retries: int = 2
    """How often to ask again when the answer does not fit the schema."""

    sample: int = 0
    """Number of the sample when you want several answers to one prompt. Part of the cache key."""

    use_cache: bool = True
    local_only: bool = False
    """Keep the texts on this computer, for documents that nobody has released yet. A connection
    of the user then counts only when its address is on this computer, and a hosted model is
    refused before anything is sent."""

    timeout_seconds: float = 120.0
    """How long the service may stay silent. A long answer that keeps coming is not cut off."""

    wait_for_model_seconds: float = 0.0
    """How long to wait while a local model loads. With 0 you get a `ModelNotReadyError` at once,
    and the model goes on loading. `generate_many` always waits."""


class ResultStatus(StrEnum):
    COMPLETE = "complete"
    CUT = "cut"
    """The answer stopped at the output limit. `text` holds the part that arrived."""

    EMPTY = "empty"
    """The service answered without any text."""

    INVALID = "invalid"
    """The answer still did not fit the schema after all retries."""

    REFUSED = "refused"
    """The model or a filter of the service declined to answer this text. Asking again seldom
    helps. See `error`."""

    ERROR = "error"
    """The service failed after all retries. See `error`."""

    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True, kw_only=True)
class Usage:
    """Tokens over all attempts of one call."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    attempts: int = 0
    estimated: bool = False
    """True when the service did not report its numbers and we counted ourselves."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ServiceError:
    code: str
    detail: str
    next_step: str
    http_status: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Provenance:
    """What has to be stored with every generated row (DAT-11)."""

    model_id: str
    model_version: str
    """What the service says that it ran, or the digest of a local model."""

    provider: str
    terms_name: str | None
    terms_version: str | None
    terms_read_on: date | None
    purpose: Purpose
    prompt_version: str | None = None
    approval_id: str | None = None
    approved_by: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class GenerateResult:
    status: ResultStatus
    text: str
    provenance: Provenance
    usage: Usage
    data: Any = None
    """The parsed answer when the request had a schema and the status is `COMPLETE`."""

    reasoning: str | None = None
    """Reasoning steps, when the model shows them. Never mixed into `text`."""

    error: ServiceError | None = None
    cost_micros: int | None = None
    """Millionths of `currency`. None when the price is not known."""

    currency: str = "USD"
    duration_ms: int = 0
    from_cache: bool = False
    """The same question was answered before, so nothing was sent and nothing was paid."""

    answered_at: datetime | None = None
    """When the model gave this answer. Older than the call when it comes from the cache."""

    settings_not_used: tuple[str, ...] = ()
    """Settings of the request that this service does not take, such as "temperature"."""

    sample_data: bool = False
    """True when the answer comes from the fake."""

    def require_complete(self) -> GenerateResult:
        """Return this result, or raise `LlmCallFailedError` when it is not complete."""
        if self.status is not ResultStatus.COMPLETE:
            raise LlmCallFailedError(self)
        return self


@dataclass(frozen=True, slots=True, kw_only=True)
class StreamPiece:
    """A part of a streamed answer. The last piece carries the final result."""

    text: str = ""
    result: GenerateResult | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class EmbedResult:
    vectors: tuple[tuple[float, ...], ...]
    """One vector for each text, in the same order."""

    model_id: str
    model_version: str
    dimensions: int
    usage: Usage
    cost_micros: int | None = None
    currency: str = "USD"
    sample_data: bool = False


class Place(StrEnum):
    THIS_COMPUTER = "this_computer"
    """A model server that the app starts here. Whether it fits is a question for
    `Catalogue.runs_here`."""

    CONNECTION = "connection"
    """A service that the user added, such as a provider or an own GPU server."""

    NOWHERE = "nowhere"


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelRoute:
    """Where the questions to a model would go."""

    place: Place
    detail: str
    next_step: str = ""
    """What to do when the place is `NOWHERE`."""

    stays_here: bool = False
    """The texts do not leave this computer."""

    price_path: str | None = None
    """The way of buying, for `Pricing.price`. `cost.THIS_COMPUTER` for a model that runs here."""

    gpu: str | None = None
    """The GPU that answers, for `Pricing.gpu_price`, when the path is one of the user's own GPUs.
    None when nobody knows it, or when a processor does the work."""

    gpu_count: int = 1
    parallel: int = 1
    """How many questions `generate_many` asks at the same time."""


class CancelToken:
    """Pass one token to all calls of a job. `cancel()` closes the open ones."""

    __slots__ = ("_callbacks", "_event", "_lock")

    def __init__(self) -> None:
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[], None]] = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        with self._lock:
            if self._event.is_set():
                return
            self._event.set()
            callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            callback()

    def on_cancel(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Run `callback` on cancel, or at once if that already happened. Returns an undo call."""
        with self._lock:
            run_now = self._event.is_set()
            if not run_now:
                self._callbacks.append(callback)
        if run_now:
            callback()

        def undo() -> None:
            with self._lock:
                if callback in self._callbacks:
                    self._callbacks.remove(callback)

        return undo

    def wait(self, seconds: float) -> bool:
        """Sleep, but wake up on cancel. Returns True when cancelled."""
        return self._event.wait(seconds)


class CallRefusedError(Exception):
    """The call was stopped before anything was sent. `code` is stable."""

    code = "llm.refused"

    def __init__(self, detail: str, next_step: str) -> None:
        self.detail = detail
        self.next_step = next_step
        super().__init__(f"{detail} {next_step}".strip())


class PurposeRequiredError(CallRefusedError):
    code = "llm.purpose_required"

    def __init__(self) -> None:
        super().__init__(
            "This model call does not say what it is for.",
            "Pass one of the four purposes: base, teacher, judge_shaping or judge_reporting.",
        )


class LicenceRefusedError(CallRefusedError):
    code = "llm.licence_refused"

    def __init__(self, decision: LicenceDecision) -> None:
        self.decision = decision
        super().__init__(decision.reason, decision.next_step)


class BudgetRefusedError(CallRefusedError):
    code = "llm.budget_refused"


class EgressRefusedError(CallRefusedError):
    code = "llm.egress_refused"


class TextTooLongError(CallRefusedError):
    code = "llm.text_too_long"

    def __init__(self, *, tokens: int, limit: int, model_name: str) -> None:
        self.tokens = tokens
        self.limit = limit
        super().__init__(
            f"This text needs about {tokens:,} tokens with the answer, "
            f"and {model_name} takes {limit:,}.",
            "Shorten the text, lower the answer length, or pick a model with a longer context.",
        )


class ModelNotReadyError(CallRefusedError):
    """A local model is still loading. Try again after `retry_after_seconds`."""

    code = "llm.model_loading"

    def __init__(self, detail: str, *, retry_after_seconds: float) -> None:
        self.retry_after_seconds = retry_after_seconds
        super().__init__(detail, "Wait until the model has loaded, then try again.")


class ModelNotAvailableError(CallRefusedError):
    """Nothing here can run this model: no connection offers it, or it cannot start."""

    code = "llm.model_not_available"


class LocalOnlyError(ModelNotAvailableError):
    """The texts have to stay on this computer, and this model runs only somewhere else."""

    code = "llm.local_only"

    def __init__(self, model_name: str) -> None:
        super().__init__(
            f"{model_name} runs only at its provider, and this step keeps the texts here.",
            "Pick a model with open weights, which can run on this computer.",
        )


class RequestNotValidError(CallRefusedError):
    """The request itself is wrong, for example without a message from the user."""

    code = "llm.request_not_valid"


class LlmCallFailedError(Exception):
    """Raised by `GenerateResult.require_complete`. The message never holds prompt or answer."""

    code = "llm.call_failed"

    def __init__(self, result: GenerateResult) -> None:
        self.result = result
        error = result.error
        self.detail = error.detail if error else f"The model's answer was {result.status.value}."
        self.next_step = error.next_step if error else "Try again, or pick another model."
        super().__init__(self.detail)


def check_request(request: GenerateRequest) -> None:
    """Refuse a request that no service could answer. The client and the fake both call this."""
    said = [message for message in request.messages if message.role != "system"]
    if not said or said[-1].role != "user" or not said[-1].content.strip():
        raise RequestNotValidError(
            "This request does not end with a message from the user.",
            "Add the question as the last message, with the role “user”.",
        )
    limits = (request.max_output_tokens, request.timeout_seconds)
    if min(limits) <= 0 or min(request.schema_retries, request.max_reasoning_tokens or 0) < 0:
        raise RequestNotValidError(
            "A limit of this request is zero or below zero.",
            "Allow at least one token and one second.",
        )


@runtime_checkable
class Llm(Protocol):
    """The interface. `nx_engine.fakes.llm.FakeLlm` is a working stand-in."""

    def generate(
        self,
        request: GenerateRequest,
        purpose: Purpose,
        *,
        cancel: CancelToken | None = None,
    ) -> GenerateResult:
        """Ask a model once. Raises `CallRefusedError` when nothing may be sent."""
        ...

    def generate_many(
        self,
        requests: Sequence[GenerateRequest],
        purpose: Purpose,
        *,
        cancel: CancelToken | None = None,
    ) -> Iterator[tuple[int, GenerateResult | CallRefusedError]]:
        """Ask many times in parallel. Yields `(position, outcome)` as soon as each one is ready.

        A refusal is handed over as a value, so that one refused prompt does not lose the others.
        """
        ...

    def stream(
        self,
        request: GenerateRequest,
        purpose: Purpose,
        *,
        cancel: CancelToken | None = None,
    ) -> Iterator[StreamPiece]:
        """Like `generate`, in pieces. The last piece always carries the final result."""
        ...

    def embed(
        self,
        texts: Sequence[str],
        *,
        model_id: str | None = None,
        context: CallContext | None = None,
        cancel: CancelToken | None = None,
        local_only: bool = False,
    ) -> EmbedResult:
        """Turn texts into vectors. Uses the default local embedding model without `model_id`.
        `local_only` means the same as in `GenerateRequest`."""
        ...

    def find_route(self, model_id: str, version_id: str | None = None) -> ModelRoute:
        """Say where questions to this model would go. Nothing is sent and nothing starts, so a
        plan can ask this for every model. The licence gate is not asked."""
        ...

    def forget_answers(self) -> int:
        """Delete every kept answer, because something that they can hold was withdrawn, such as a
        document or the data of a person (MON-9). An answer that is on its way now is not kept
        either. The next same question is asked and paid for again. Returns how many there were."""
        ...
