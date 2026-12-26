"""What the `serving` module offers the other modules.

Other modules mostly need these calls:

    serving.start(ModelRef.version(id), Purpose.EVALUATION)   start a model server
    serving.wait_until_ready(endpoint_id)                     wait for the model to load
    serving.stop(endpoint_id)                                 stop it and free the memory
    serving.switch(line_id, version_id)                       move a line to another version
    serving.route(line_id)                                    where the gateway sends requests
    serving.take_down(line_id)                                stop answering real users

A model server listens only on 127.0.0.1 and asks for a key. Its admin routes are
closed: only this module loads and removes adapters (SRV-3).

Each change of a route is published on the topic `serving.route_changed` with the
line's ID, so that the gateway can ask for the new route.

Times are UTC. A figure that is not known is None, never zero.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol, runtime_checkable

ROUTE_CHANGED_TOPIC = "serving.route_changed"
ENDPOINT_CHANGED_TOPIC = "serving.endpoint_changed"
OUTSIDE_CHANGED_TOPIC = "serving.outside_changed"
"""With the `line_id` whose copies at other places have changed: ask `outside_copies` again."""
SCALING_TOPIC = "serving.scaling"
"""Data: `line_id`, `project_id`, `state`, `blocked_by`, `servers`. The `state` is `added`,
`removed`, `lost`, `blocked` or `enough`. With `blocked`, the live model needs one more server and
cannot get it, because of `no_gpu`, `at_most`, `budget` or `failed`. A person should know that."""


class Purpose(StrEnum):
    TEST_CHAT = "test_chat"
    """A person tries a model. Always marked "test, not released" (DSK-9)."""
    EVALUATION = "evaluation"
    PRODUCTION = "production"
    """Only for versions that have passed the gate (EVL-8)."""
    GUARDRAIL = "guardrail"
    """A small base model that checks questions and answers of live versions (SRV-7).
    `serving` starts and stops it by itself."""


class Engine(StrEnum):
    LLAMA_CPP = "llama_cpp"
    MLX_LM = "mlx_lm"
    VLLM = "vllm"
    OTHER = "other"
    """Another place runs it with a server of its own, and does not say which one."""


class EndpointState(StrEnum):
    STARTING = "starting"
    READY = "ready"
    DRAINING = "draining"
    """Takes no new requests and finishes the ones that are running."""
    SLEEPING = "sleeping"
    """Nobody used it for a while, so its memory is free again. `start` or the next request to
    its address starts it. A model that answers real users never sleeps."""
    STOPPED = "stopped"
    FAILED = "failed"


class PlaceKind(StrEnum):
    """Where a copy of a version can run, beside this app (SRV-9)."""

    BEDROCK = "bedrock"
    SAGEMAKER = "sagemaker"
    KUBERNETES = "kubernetes"
    """A cluster of the customer."""


class SwitchState(StrEnum):
    WAITING = "waiting"
    """Another switch of the same line is running."""
    NEEDS_CONSENT = "needs_consent"
    """There is no room for both versions, so there would be a short break. Call
    again with `allow_break=True`. Nothing has changed yet."""
    STARTING = "starting"
    CHECKING = "checking"
    DONE = "done"
    FAILED = "failed"
    """The traffic stayed on the version that was there before."""


class RequestOutcome(StrEnum):
    OK = "ok"
    ERROR = "error"
    CANCELLED = "cancelled"
    """The caller hung up. Counted apart from errors."""
    REFUSED = "refused"
    """The model server did not accept the request itself: a wrong field, too long, or stopped by
    a guardrail. This says nothing against the version, so it is no error of it."""


class ServingError(Exception):
    """Every error names a stable code, a plain sentence and a next step."""

    code = "serving.error"
    status = 409
    next_step = "Try again. If it happens again, look at the list of model servers."

    def __init__(self, detail: str, *, next_step: str | None = None) -> None:
        super().__init__(detail)
        self.detail = detail
        if next_step is not None:
            self.next_step = next_step


class EndpointNotFoundError(ServingError):
    code = "serving.endpoint_not_found"
    status = 404
    next_step = "Go back to the list of model servers and choose one that is there."


class SwitchNotFoundError(ServingError):
    code = "serving.switch_not_found"
    status = 404
    next_step = "Go back to the model line and look at its log."


class NotReleasedError(ServingError):
    """The version has not passed the gate, so it cannot serve in production."""

    code = "serving.not_released"
    next_step = "Run the evaluation. The report names each rule that has not passed."


class NotTrustedError(ServingError):
    """A signature or a digest is wrong, or the adapter belongs to another base model."""

    code = "serving.not_trusted"
    status = 403
    next_step = "Do not use this file. Restore it from a backup, or train it again."


class LicenceRefusedError(ServingError):
    """The licence gate of the catalogue does not allow this model."""

    code = "serving.licence_refused"
    status = 403
    next_step = "Look at the licence of this model in the catalogue."


class ModelNotFoundError(ServingError):
    """There is no such version or model, or its files are not on this computer."""

    code = "serving.model_not_found"
    status = 404
    next_step = "Load the model in the catalogue, then try again."


class NotEnoughMemoryError(ServingError):
    code = "serving.not_enough_memory"
    next_step = "Stop another model first, or choose a smaller one."

    def __init__(
        self, detail: str, *, next_step: str | None = None, missing_bytes: int | None = None
    ) -> None:
        super().__init__(detail, next_step=next_step)
        self.missing_bytes = missing_bytes
        """How much more must be free. None means that it never fits on this computer."""


class NotSupportedError(ServingError):
    """This model type cannot run on the model server of this computer."""

    code = "serving.not_supported"
    next_step = "Use a GPU server for this model."


class StartFailedError(ServingError):
    code = "serving.start_failed"
    next_step = "Read the reason, then try again. The version that was live keeps running."


class NoRollbackError(ServingError):
    """There is no earlier version that could take over."""

    code = "serving.no_rollback"
    next_step = "Choose a version that has passed the gate and switch to it."

    def __init__(
        self, detail: str, *, next_step: str | None = None, version_id: str | None = None
    ) -> None:
        super().__init__(detail, next_step=next_step)
        self.version_id = version_id
        """The next possible version, when the one before the live one was removed."""


class SwitchRunningError(ServingError):
    """Only `rollback` and `take_down` say this. A second `switch` waits for the first."""

    code = "serving.switch_running"
    next_step = "Wait until the switch has ended. It takes as long as the model needs to load."


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelRef:
    """Exactly one of the two is set."""

    version_id: str | None = None
    """A tuned version in the registry."""
    base_model_id: str | None = None
    """An untuned model in the catalogue."""

    def __post_init__(self) -> None:
        if (self.version_id is None) == (self.base_model_id is None):
            raise ValueError("A model reference names either a version or a base model.")

    @classmethod
    def version(cls, version_id: str) -> ModelRef:
        return cls(version_id=version_id)

    @classmethod
    def base(cls, base_model_id: str) -> ModelRef:
        return cls(base_model_id=base_model_id)

    @property
    def id(self) -> str:
        return self.version_id or self.base_model_id or ""


@dataclass(frozen=True, slots=True, kw_only=True)
class Endpoint:
    """One model that answers at one address. Several can share one server."""

    id: str
    model: ModelRef
    purpose: Purpose
    engine: Engine
    state: EndpointState
    base_url: str
    """The OpenAI-compatible address, for example "http://127.0.0.1:51234/v1".
    It can change after a restart, so do not store it."""
    model_name: str
    """What to send as `model` in a request."""
    api_key: str = field(repr=False)
    """Only for the caller's own requests. Never log it or show it."""
    created_at: datetime
    ready_at: datetime | None = None
    line_id: str | None = None
    context_tokens: int | None = None
    memory_bytes: int | None = None
    """What the server needs, by our own calculation. Several endpoints can share it."""
    precision: str | None = None
    """How exact the weights are: "16 bit", "8 bit" or "4 bit". It is the same each time
    on one computer, so an evaluation and the release measure the same model."""
    step: str | None = None
    """What it is doing while it starts, for example "Preparing the model"."""
    restarts: int = 0
    servers: int = 1
    """So many answer at this address now, each on a GPU of its own (SRV-6)."""
    reason: str | None = None
    """Why it failed or stopped, in words a user can act on."""
    next_step: str | None = None

    @property
    def is_test(self) -> bool:
        """The screen and copied text must say "test, not released"."""
        return self.purpose not in (Purpose.PRODUCTION, Purpose.GUARDRAIL)


@dataclass(frozen=True, slots=True, kw_only=True)
class Route:
    """Where the requests of one model line go now."""

    line_id: str
    version_id: str
    endpoint: Endpoint
    changed_at: datetime
    revision: int
    """Counts up with each change of this line. A higher one is newer."""
    previous_version_id: str | None = None
    previous_ready_until: datetime | None = None
    """Until then a rollback needs no loading."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Switch:
    id: str
    line_id: str
    from_version_id: str | None
    to_version_id: str
    is_rollback: bool
    state: SwitchState
    started_at: datetime
    ended_at: datetime | None = None
    had_break: bool = False
    reason: str | None = None
    next_step: str | None = None
    job_id: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class OutsideCopy:
    """A released version that also answers at another place (SRV-9).

    Its questions go to `endpoint.base_url` like those of every model server here, so the
    guardrails of the line count, and no key of the place leaves this module. But the text of a
    question then goes to `region`, and that costs money there."""

    id: str
    """The same as `endpoint.id`. It stays the same after a restart of the app."""
    endpoint: Endpoint
    """With the state `ready`, or `stopped` with the reason in `reason`."""
    place: PlaceKind
    place_name: str
    """As a person has called it."""
    region: str
    """Such as "eu-central-1". For a cluster, what a person has entered."""
    gpu: str
    """What stands in the price book for an hour, such as "ml.g6.2xlarge"."""
    price_path: str
    """The way of buying in the price book, such as "own_gpu:aws-sagemaker:eu-central-1"."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RequestRecord:
    """One finished request. It never holds the text of a question or an answer."""

    endpoint_id: str
    at: datetime
    """When the request arrived."""
    agent: str | None
    """The ID of the agent in `router`, never its key."""
    first_token_ms: float | None
    """None when the caller got the answer in one piece."""
    total_ms: float
    input_tokens: int | None = None
    output_tokens: int | None = None
    outcome: RequestOutcome


@dataclass(frozen=True, slots=True, kw_only=True)
class Percentiles:
    """By nearest rank: p95 is the smallest measured value that covers 95 % of them."""

    p50_ms: float
    p95_ms: float
    requests: int
    """How many were measured. With fewer than 20, p95 is just the slowest one."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentUse:
    agent: str | None
    """The ID of the agent in `router`."""
    requests: int
    errors: int
    cancelled: int = 0


@dataclass(frozen=True, slots=True, kw_only=True)
class ServingStats:
    """The figures of one version in one period, from the raw values."""

    version_id: str
    since: datetime
    until: datetime
    requests: int
    """All of them, also errors, cancelled and refused ones."""
    errors: int
    cancelled: int
    first_token: Percentiles | None
    """Only complete answers count here and in `total`. None means that there was none to
    measure, and never zero."""
    total: Percentiles | None
    output_tokens_per_second: float | None
    """All tokens that were written, over the whole period. None when none were counted."""
    requests_per_minute: float
    """Over the whole period."""
    gpu_use_percent: float | None
    """How busy its GPU was on average while it answered real users, with all programs on
    that GPU. None means "not available"."""
    agents: Sequence[AgentUse] = ()
    """The one with the most requests first."""
    guardrails_first: Percentiles | None = None
    """The time that the guardrails of the line added to `first_token`, and the part of it that
    is not the model's. None when no complete answer was checked."""
    guardrails_total: Percentiles | None = None
    """The same for `total`."""
    refused: int = 0
    """See `RequestOutcome.REFUSED`."""


@runtime_checkable
class Serving(Protocol):
    def start(self, model_ref: ModelRef, purpose: Purpose) -> Endpoint:
        """Start a model, or return the endpoint that already serves it for this
        purpose. It returns at once, in the state `starting`. Raises
        NotReleasedError, NotTrustedError, NotEnoughMemoryError and
        NotSupportedError, all before anything is loaded."""
        ...

    def wait_until_ready(self, endpoint_id: str, timeout: timedelta | None = None) -> Endpoint:
        """Blocks until the model answers. Raises StartFailedError."""
        ...

    def stop(self, endpoint_id: str) -> Endpoint:
        """Stop it and free the memory. A live endpoint is refused: switch the
        line first. Stopping it twice does nothing. Raises EndpointNotFoundError."""
        ...

    def get(self, endpoint_id: str) -> Endpoint:
        """Raises EndpointNotFoundError."""
        ...

    def endpoints(self, *, line_id: str | None = None) -> Sequence[Endpoint]:
        """All that are not stopped, newest first. One that failed stays on the list with
        its reason, until `stop` takes it off or the same model starts again."""
        ...

    def switch(
        self,
        line_id: str,
        version_id: str,
        *,
        allow_break: bool = False,
        reason: str | None = None,
    ) -> Switch:
        """Start the new version beside the old one, check it, move the traffic,
        then keep the old one ready for a while. It returns at once: ask `get_switch` how
        it goes. A version that is live but does not run starts again. Raises
        NotReleasedError, ModelNotFoundError and ServingError before anything starts."""
        ...

    def rollback(self, line_id: str, *, reason: str | None = None) -> Switch:
        """Back to the version before this one, in one call. It asks nothing: when there is
        no room for both, there is a short break. Raises NoRollbackError and
        SwitchRunningError."""
        ...

    def take_down(self, line_id: str, *, reason: str | None = None) -> None:
        """Answer real users of this line no longer, and free the memory. The version can
        come back with `rollback`. Does nothing when nothing serves the line. Raises
        SwitchRunningError."""
        ...

    def get_switch(self, switch_id: str) -> Switch:
        """Raises SwitchNotFoundError."""
        ...

    def route(self, line_id: str) -> Route | None:
        """None when nothing serves this line."""
        ...

    def routes(self) -> Sequence[Route]:
        """The routes of all lines that are served now."""
        ...

    def outside_copies(self, *, line_id: str | None = None) -> Sequence[OutsideCopy]:
        """The copies at other places that a person has sent there and not removed. They are not
        in `routes` or `endpoints`, because they are not on this computer: whoever uses one looks
        at its region and its price."""
        ...

    def record_request(self, record: RequestRecord) -> None:
        """Called by the engine for each request that the gateway reports. It returns at
        once. A record of a model server that nobody knows is left out."""
        ...

    def stats(self, version_id: str, since: datetime, until: datetime) -> ServingStats:
        """Speed, errors and use of one version, for screens, alerts and costs. `since` is
        included and `until` is not, so two periods side by side never count a request twice.
        The figures are kept for 90 days. The copies of the version at other places count too."""
        ...
