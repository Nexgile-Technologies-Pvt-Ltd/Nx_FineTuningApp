"""A stand-in for the `llm` module. It never calls a model.

EVERY ANSWER FROM THIS FILE IS MADE UP. The same request always gives the same answer, so
tests that use it always give the same result. Results carry `sample_data=True`.

    from nx_engine.fakes.llm import FakeLlm

    llm = FakeLlm()                                   # fixed made-up answers
    llm = FakeLlm(answer=lambda request: "yes")       # your own answers
    llm.next_results(ResultStatus.CUT, ResultStatus.ERROR)   # trouble for the next two calls
    llm.calls[0].purpose                              # what was asked, and for what

It applies the licence gate of `FakeCatalogue`, so a locked teacher is refused here too.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from nx_engine.contracts.catalogue import Catalogue, LicenceDecision, ModelKind, Purpose
from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.llm import (
    CallContext,
    CallRefusedError,
    CancelToken,
    EmbedResult,
    GenerateRequest,
    GenerateResult,
    LicenceRefusedError,
    LocalOnlyError,
    ModelRoute,
    Place,
    Provenance,
    PurposeRequiredError,
    ResultStatus,
    ServiceError,
    StreamPiece,
    TextTooLongError,
    Usage,
    check_request,
)
from nx_engine.fakes.catalogue import FakeCatalogue

#: The model that `embed` uses when the caller names none.
SAMPLE_EMBEDDING_ID = "sample-embedding"
SAMPLE_DIMENSIONS = 32

#: Made-up price: this many millionths of a US dollar for each token.
SAMPLE_MICROS_PER_TOKEN = 1

SAMPLE_TIME = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)

_CHARACTERS_PER_TOKEN = 4


_SAMPLE_TROUBLE = {
    ResultStatus.ERROR: ServiceError(
        code="service_failed",
        detail="The sample service failed on purpose.",
        next_step="Try again.",
        http_status=500,
    ),
    ResultStatus.REFUSED: ServiceError(
        code="answer_refused",
        detail="The sample service declined to answer on purpose.",
        next_step="Change the text, or pick another model.",
    ),
}


@dataclass(frozen=True, slots=True)
class FakeCall:
    """One call that reached the fake."""

    request: GenerateRequest
    purpose: Purpose


def count_tokens(text: str) -> int:
    """A made-up count: one token for every four characters."""
    return math.ceil(len(text) / _CHARACTERS_PER_TOKEN)


def sample_answer(request: GenerateRequest) -> str:
    """The fixed answer. It names no fact, so nobody can mistake it for a real one."""
    if request.response_schema is not None:
        value = sample_for_schema(request.response_schema, seed=_digest(request))
        return json.dumps(value, ensure_ascii=False)
    return f"SAMPLE ANSWER {_digest(request)[:8]}"


def sample_for_schema(schema: Mapping[str, Any], *, seed: str = "") -> Any:
    """The smallest made-up value that fits a JSON schema. Covers the common keywords."""
    return _sample(schema, schema, seed)


def _digest(request: GenerateRequest) -> str:
    parts = [request.model_id, str(request.sample), str(request.seed)]
    parts += [f"{message.role}\x1f{message.content}" for message in request.messages]
    return hashlib.sha256("\x1e".join(parts).encode()).hexdigest()


def _sample(schema: Any, root: Mapping[str, Any], seed: str) -> Any:
    if schema is True or not schema:
        return "sample"
    if "$ref" in schema:
        target: Any = root
        for part in str(schema["$ref"]).removeprefix("#/").split("/"):
            target = target[part]
        return _sample(target, root, seed)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][int(seed or "0", 16) % len(schema["enum"])]
    for keyword in ("anyOf", "oneOf", "allOf"):
        if keyword in schema:
            return _sample(schema[keyword][0], root, seed)
    kind = schema.get("type", "object" if "properties" in schema else "string")
    if isinstance(kind, list):
        kind = kind[0]
    match kind:
        case "object":
            properties = schema.get("properties", {})
            wanted = schema.get("required", list(properties))
            return {key: _sample(properties.get(key, {}), root, seed) for key in wanted}
        case "array":
            count = max(1, schema.get("minItems", 1))
            return [_sample(schema.get("items", {}), root, seed) for _ in range(count)]
        case "integer" | "number":
            if "minimum" in schema:
                return schema["minimum"]
            return schema.get("maximum", 1)
        case "boolean":
            return True
        case "null":
            return None
        case _:
            text = f"sample {seed[:8]}".strip()
            text = text.ljust(schema.get("minLength", 0), ".")
            return text[: schema["maxLength"]] if "maxLength" in schema else text


class FakeLlm:
    """Answers from memory, with the same refusals and result states as the real client."""

    is_fake = True

    def __init__(
        self,
        catalogue: Catalogue | None = None,
        *,
        answer: Callable[[GenerateRequest], str] = sample_answer,
    ) -> None:
        self.catalogue: Catalogue = catalogue or FakeCatalogue()
        self.answer = answer
        self.calls: list[FakeCall] = []
        self.embedded: list[str] = []
        self.routes: dict[str, ModelRoute] = {}
        """What `find_route` says for a model. Others get a made-up route by their kind."""

        self._next: deque[ResultStatus | CallRefusedError] = deque()

    def next_results(self, *outcomes: ResultStatus | CallRefusedError) -> None:
        """Decide how the next calls end. A `CallRefusedError` is raised instead of an answer."""
        self._next.extend(outcomes)

    def generate(
        self,
        request: GenerateRequest,
        purpose: Purpose,
        *,
        cancel: CancelToken | None = None,
    ) -> GenerateResult:
        decision = self._check(request, purpose)
        outcome = self._next.popleft() if self._next else ResultStatus.COMPLETE
        if isinstance(outcome, CallRefusedError):
            raise outcome
        if cancel is not None and cancel.cancelled:
            outcome = ResultStatus.CANCELLED
        self.calls.append(FakeCall(request, decision.purpose))
        return self._result(request, decision, outcome)

    def generate_many(
        self,
        requests: Sequence[GenerateRequest],
        purpose: Purpose,
        *,
        cancel: CancelToken | None = None,
    ) -> Iterator[tuple[int, GenerateResult | CallRefusedError]]:
        for position, request in enumerate(requests):
            try:
                yield position, self.generate(request, purpose, cancel=cancel)
            except CallRefusedError as refusal:
                yield position, refusal

    def stream(
        self,
        request: GenerateRequest,
        purpose: Purpose,
        *,
        cancel: CancelToken | None = None,
    ) -> Iterator[StreamPiece]:
        result = self.generate(request, purpose, cancel=cancel)
        for start in range(0, len(result.text), 8):
            yield StreamPiece(text=result.text[start : start + 8])
        yield StreamPiece(result=result)

    def embed(
        self,
        texts: Sequence[str],
        *,
        model_id: str | None = None,
        context: CallContext | None = None,
        cancel: CancelToken | None = None,
        local_only: bool = False,
    ) -> EmbedResult:
        """Texts that share words get vectors that point the same way."""
        self.embedded.extend(texts)
        tokens = sum(count_tokens(text) for text in texts)
        return EmbedResult(
            vectors=tuple(_vector(text) for text in texts),
            model_id=model_id or SAMPLE_EMBEDDING_ID,
            model_version="sample-1",
            dimensions=SAMPLE_DIMENSIONS,
            usage=Usage(input_tokens=tokens, attempts=1, estimated=True),
            cost_micros=0,
            sample_data=True,
        )

    def forget_answers(self) -> int:
        """It keeps none."""
        return 0

    def find_route(self, model_id: str, version_id: str | None = None) -> ModelRoute:
        """Open models run here, and hosted ones have a made-up connection."""
        model = self.catalogue.get_model(model_id)
        if model_id in self.routes:
            return self.routes[model_id]
        if model.kind is ModelKind.HOSTED:
            return ModelRoute(
                place=Place.CONNECTION,
                detail="The connection “Sample service” answers.",
                price_path="direct:sample-provider",
                parallel=4,
            )
        return ModelRoute(
            place=Place.THIS_COMPUTER,
            detail="A model server on this computer answers.",
            stays_here=True,
            price_path=THIS_COMPUTER,
            parallel=4,
        )

    def _check(self, request: GenerateRequest, purpose: Purpose) -> LicenceDecision:
        if purpose not in tuple(Purpose):
            raise PurposeRequiredError
        check_request(request)
        decision = self.catalogue.licence_check(
            request.model_id,
            Purpose(purpose),
            project_id=request.context.project_id,
            line_id=request.context.line_id,
        )
        if not decision.allowed:
            raise LicenceRefusedError(decision)
        model = self.catalogue.get_model(request.model_id)
        if request.local_only and model.kind is ModelKind.HOSTED:
            raise LocalOnlyError(model.name)
        limit = model.context_length.value
        tokens = _input_tokens(request) + request.max_output_tokens
        if limit is not None and tokens > limit:
            raise TextTooLongError(tokens=tokens, limit=limit, model_name=model.name)
        return decision

    def _result(
        self, request: GenerateRequest, decision: LicenceDecision, status: ResultStatus
    ) -> GenerateResult:
        text = ""
        data = None
        if status in (ResultStatus.COMPLETE, ResultStatus.INVALID):
            text = self.answer(request)
        elif status is ResultStatus.CUT:
            text = self.answer(request)[: request.max_output_tokens * _CHARACTERS_PER_TOKEN]
            text = text[: max(1, len(text) // 2)]
        if status is ResultStatus.COMPLETE and request.response_schema is not None:
            try:
                data = json.loads(text)
            except ValueError:
                status = ResultStatus.INVALID
        usage = Usage(
            input_tokens=_input_tokens(request),
            output_tokens=count_tokens(text),
            attempts=0 if status is ResultStatus.CANCELLED else 1,
        )
        return GenerateResult(
            status=status,
            text=text,
            data=data,
            provenance=Provenance(
                model_id=request.model_id,
                model_version="sample-1",
                provider=decision.provider or "Sample Publisher",
                terms_name=decision.terms_name,
                terms_version=decision.terms_version,
                terms_read_on=decision.terms_read_on,
                purpose=decision.purpose,
                prompt_version=request.context.prompt_version,
                approval_id=decision.approval_id,
                approved_by=decision.approved_by,
            ),
            usage=usage,
            error=_SAMPLE_TROUBLE.get(status),
            cost_micros=(usage.input_tokens + usage.output_tokens) * SAMPLE_MICROS_PER_TOKEN,
            answered_at=SAMPLE_TIME,
            sample_data=True,
        )


def _input_tokens(request: GenerateRequest) -> int:
    return sum(count_tokens(message.content) for message in request.messages)


def _vector(text: str) -> tuple[float, ...]:
    values = [0.0] * SAMPLE_DIMENSIONS
    for word in text.casefold().split() or [""]:
        digest = hashlib.sha256(word.encode()).digest()
        values[digest[0] % SAMPLE_DIMENSIONS] += 1.0 if digest[1] % 2 else -1.0
        values[digest[2] % SAMPLE_DIMENSIONS] += 0.5
    length = math.sqrt(sum(value * value for value in values))
    if length == 0:
        values[0], length = 1.0, 1.0
    return tuple(value / length for value in values)
