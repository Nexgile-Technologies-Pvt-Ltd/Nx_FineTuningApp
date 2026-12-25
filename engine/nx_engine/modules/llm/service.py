"""The one client for every model call.

Each question goes the same way, and no caller can leave a step out:

1. the purpose, and the form of the request
2. the licence gate
3. the kept answers: the same question again is answered from here, and nothing is sent
4. what runs the model: a connection of the user, or a model server on this computer
5. the rule for outgoing connections, the length of the text, and the budget
6. the activity log, then the question itself, then its cost record and the end in the log
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import datetime

from nx_engine.contracts import security
from nx_engine.contracts.catalogue import Catalogue, LicenceDecision, ModelKind, Purpose
from nx_engine.contracts.compute import Compute
from nx_engine.contracts.cost import (
    THIS_COMPUTER,
    Activity,
    Cost,
    CostEntry,
    CostScope,
    CostSource,
    SourceKind,
)
from nx_engine.contracts.llm import (
    BudgetRefusedError,
    CallContext,
    CallRefusedError,
    CancelToken,
    EgressRefusedError,
    EmbedResult,
    GenerateRequest,
    GenerateResult,
    LicenceRefusedError,
    Llm,
    LlmCallFailedError,
    Message,
    ModelNotAvailableError,
    ModelNotReadyError,
    ModelRoute,
    Place,
    Provenance,
    PurposeRequiredError,
    RequestNotValidError,
    ResultStatus,
    ServiceError,
    StreamPiece,
    TextTooLongError,
    Usage,
    check_request,
)
from nx_engine.contracts.pricing import (
    GpuUsage,
    Money,
    PathKind,
    PriceStatus,
    Pricing,
    PurchasePath,
    TokenUsage,
    gpu_cost,
    token_cost,
)
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.security import Audit, AuditCategory, AuditResult, Egress, Security
from nx_engine.contracts.serving import Serving
from nx_engine.core import db, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now
from nx_engine.modules.llm import schemas, tokens
from nx_engine.modules.llm.answers import Answers, KeptAnswer, key_of
from nx_engine.modules.llm.connections import Connections
from nx_engine.modules.llm.gpu_time import WRITE_EVERY_SECONDS, GpuClock, GpuWork, ThisGpu
from nx_engine.modules.llm.sender import Cancelled, Sender
from nx_engine.modules.llm.services import OpenAiService, embedding_call, read_embeddings
from nx_engine.modules.llm.targets import Plan, Target, Targets
from nx_engine.modules.llm.troubles import explain, service_error
from nx_engine.modules.llm.wire import Answer, Ask, Finish, Trouble, take_out_reasoning

log = logging.getLogger(__name__)

HOSTED_REASONING_TOKENS = 4096
"""Room for the reasoning steps of a hosted model when the caller names none (proposed)."""

DEFAULT_EMBEDDING_ID = "qwen3-embedding-0.6b"
TEXTS_PER_CALL = 64
"""How many texts go into one embedding request (proposed)."""

LOADING_SECONDS = 1800.0
"""How long `generate_many` and `embed` wait while a local model loads (proposed)."""

MOST_AT_ONCE = 32

_FINISH = {
    Finish.LENGTH: ResultStatus.CUT,
    Finish.REFUSED: ResultStatus.REFUSED,
    Finish.BROKEN: ResultStatus.ERROR,
}


def create() -> Llm:
    """Return the implementation of this module's contract. The registry calls this once."""
    catalogue = registry.get(Catalogue)
    parts = registry.get(Security)
    sender = Sender(parts.egress)
    connections = Connections(
        session=db.session,
        read_session=db.read_session,
        catalogue=catalogue,
        audit=parts.audit,
        secrets=parts.secrets,
        egress=parts.egress,
        sender=sender,
    )
    pricing = registry.get(Pricing)
    return LlmService(
        catalogue=catalogue,
        cost=registry.get(Cost),
        pricing=pricing,
        audit=parts.audit,
        egress=parts.egress,
        sender=sender,
        connections=connections,
        targets=Targets(
            catalogue,
            connections,
            get_serving=lambda: registry.get(Serving),
            get_versions=lambda: registry.get(Registry),
            this_gpu=ThisGpu(lambda: registry.get(Compute), pricing).name,
        ),
        answers=Answers(db.session, db.read_session),
    )


@dataclass(slots=True, kw_only=True)
class _Call:
    """One call from its first check to its end, over all its questions and tries."""

    id: str
    model_id: str
    purpose: Purpose
    context: CallContext
    target: Target
    used: Usage = field(default_factory=Usage)
    cost: Money | None = None
    price_missing: bool = False
    questions: int = 0

    @property
    def scope(self) -> CostScope:
        teacher = self.purpose is Purpose.TEACHER
        return CostScope(
            activity=Activity.GENERATION if teacher else Activity.EVALUATION,
            project_id=self.context.project_id,
            line_id=self.context.line_id,
            job_id=self.context.job_id,
            agent_id=self.context.agent,
        )

    @property
    def source(self) -> CostSource:
        if self.context.job_id is not None:
            return CostSource(SourceKind.JOB, self.context.job_id)
        return CostSource(SourceKind.REQUEST, self.id)

    @property
    def gpu_work(self) -> GpuWork | None:
        gpus = self.target.gpus
        return GpuWork(gpus, self.scope, self.source) if gpus else None

    @property
    def cost_micros(self) -> int | None:
        if self.price_missing:
            return None
        return self.cost.rounded().micros if self.cost is not None else 0

    @property
    def currency(self) -> str:
        return self.cost.currency if self.cost is not None else "USD"


@dataclass(frozen=True, slots=True, kw_only=True)
class _Outcome:
    """How the last question of a call ended."""

    status: ResultStatus
    answer: Answer
    data: object = None
    error: ServiceError | None = None
    not_used: tuple[str, ...] = ()


class LlmService:
    """Implements `nx_engine.contracts.llm.Llm`."""

    is_fake = False

    def __init__(
        self,
        *,
        catalogue: Catalogue,
        cost: Cost,
        pricing: Pricing,
        audit: Audit,
        egress: Egress,
        sender: Sender,
        connections: Connections,
        targets: Targets,
        answers: Answers,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        self._catalogue = catalogue
        self._cost = cost
        self._pricing = pricing
        self._audit = audit
        self._egress = egress
        self._sender = sender
        self._targets = targets
        self._now = now
        self._gpu_clock = GpuClock(cost.record, now)
        self.connections = connections
        self.answers = answers
        self._refused_settings: dict[tuple[str, str], frozenset[str]] = {}
        """What each service turned down for each model, so that it is asked only once."""

    # --- the contract ----------------------------------------------------------

    def generate(
        self, request: GenerateRequest, purpose: Purpose, *, cancel: CancelToken | None = None
    ) -> GenerateResult:
        return self._generate(request, purpose, cancel or CancelToken())

    def generate_many(
        self,
        requests: Sequence[GenerateRequest],
        purpose: Purpose,
        *,
        cancel: CancelToken | None = None,
    ) -> Iterator[tuple[int, GenerateResult | CallRefusedError]]:
        requests = tuple(requests)
        own = CancelToken()  # leaving the loop early cancels only these calls
        undo = cancel.on_cancel(own.cancel) if cancel is not None else None

        def one(position: int) -> GenerateResult | CallRefusedError:
            request = requests[position]
            seconds = max(request.wait_for_model_seconds, LOADING_SECONDS)
            try:
                return self._generate(
                    replace(request, wait_for_model_seconds=seconds), purpose, own
                )
            except CallRefusedError as refusal:
                return refusal

        at_once = self._at_once(requests)
        positions = iter(range(len(requests)))
        under_way: dict[Future[GenerateResult | CallRefusedError], int] = {}
        pool = ThreadPoolExecutor(max_workers=at_once, thread_name_prefix="nx-llm")
        try:
            while True:
                while len(under_way) < at_once and (position := next(positions, None)) is not None:
                    under_way[pool.submit(one, position)] = position
                if not under_way:
                    return
                for done in wait(under_way, return_when=FIRST_COMPLETED).done:
                    yield under_way.pop(done), done.result()
        finally:
            own.cancel()
            pool.shutdown(wait=True, cancel_futures=True)
            if undo is not None:
                undo()

    def stream(
        self, request: GenerateRequest, purpose: Purpose, *, cancel: CancelToken | None = None
    ) -> Iterator[StreamPiece]:
        own = CancelToken()  # closing the stream early cancels only this call
        undo = cancel.on_cancel(own.cancel) if cancel is not None else None
        pieces: queue.SimpleQueue[str | GenerateResult | BaseException] = queue.SimpleQueue()

        def work() -> None:
            try:
                pieces.put(self._generate(request, purpose, own, say=pieces.put))
            except BaseException as error:
                pieces.put(error)

        thread = threading.Thread(target=work, name="nx-llm-stream", daemon=True)
        thread.start()
        said = False
        try:
            while True:
                match pieces.get():
                    case str() as text:
                        said = True
                        yield StreamPiece(text=text)
                    case GenerateResult() as result:
                        if result.text and not said:  # it came in one piece
                            yield StreamPiece(text=result.text)
                        yield StreamPiece(result=result)
                        return
                    case error:
                        raise error
        finally:
            own.cancel()
            thread.join()
            if undo is not None:
                undo()

    def embed(
        self,
        texts: Sequence[str],
        *,
        model_id: str | None = None,
        context: CallContext | None = None,
        cancel: CancelToken | None = None,
        local_only: bool = False,
    ) -> EmbedResult:
        cancel = cancel or CancelToken()
        context = context or CallContext()
        model_id = model_id or DEFAULT_EMBEDDING_ID
        started = time.monotonic()
        decision = self._check_licence(model_id, Purpose.BASE, context)
        plan = self._targets.plan(model_id, local_only=local_only)
        if not texts:
            return EmbedResult(
                vectors=(), model_id=model_id, model_version="", dimensions=0, usage=Usage()
            )
        target = self._targets.open(plan, wait_seconds=LOADING_SECONDS, cancel=cancel)
        if not isinstance(target.address.service, OpenAiService):
            raise ModelNotAvailableError(
                f"The app cannot make vectors with {target.title}.",
                "Pick an embedding model that runs on this computer.",
            )
        call = _Call(
            id=new_id(), model_id=model_id, purpose=Purpose.BASE, context=context, target=target
        )
        self._check_egress(target)
        for text in texts:
            self._check_length(plan, target, (Message(role="user", content=text),), 0, cancel)
        vectors: list[tuple[float, ...]] = []
        outcome = _Outcome(status=ResultStatus.COMPLETE, answer=Answer())
        self._say_started(call)
        try:
            for start in range(0, len(texts), TEXTS_PER_CALL):
                batch = list(texts[start : start + TEXTS_PER_CALL])
                found, version = self._embed_batch(call, batch, cancel)
                outcome.answer.model_version = version
                vectors += found
        except Cancelled:
            outcome = replace(outcome, status=ResultStatus.CANCELLED)
        except Trouble as trouble:
            error = explain(trouble, target.title)
            outcome = replace(outcome, status=ResultStatus.ERROR, error=error)
        finally:
            self._say_ended(call, outcome, started)
        if outcome.status is not ResultStatus.COMPLETE:
            provenance = self._provenance(decision, context, self._version(call, outcome.answer))
            raise LlmCallFailedError(
                GenerateResult(
                    status=outcome.status,
                    text="",
                    provenance=provenance,
                    usage=call.used,
                    error=outcome.error,
                    cost_micros=call.cost_micros,
                    currency=call.currency,
                )
            )
        return EmbedResult(
            vectors=tuple(vectors),
            model_id=model_id,
            model_version=self._version(call, outcome.answer),
            dimensions=len(vectors[0]),
            usage=call.used,
            cost_micros=call.cost_micros,
            currency=call.currency,
        )

    def find_route(self, model_id: str, version_id: str | None = None) -> ModelRoute:
        try:
            plan = self._targets.plan(model_id, version_id)
            target = None if plan.ref is not None else self._targets.open(plan)
            if target is not None:
                self._check_egress(target)
        except (ModelNotAvailableError, EgressRefusedError) as refusal:
            return ModelRoute(
                place=Place.NOWHERE, detail=refusal.detail, next_step=refusal.next_step
            )
        return self._targets.describe(plan, target)

    def forget_answers(self) -> int:
        """The next same question is asked and paid for again."""
        self._audit.record("llm.answers_cleared", "llm_answers", "all", {})
        return self.answers.clear()

    # --- one call --------------------------------------------------------------

    def _generate(
        self,
        request: GenerateRequest,
        purpose: Purpose,
        cancel: CancelToken,
        say: Callable[[str], None] | None = None,
    ) -> GenerateResult:
        started = time.monotonic()
        if not isinstance(purpose, str) or purpose not in tuple(Purpose):
            raise PurposeRequiredError
        purpose = Purpose(purpose)
        check_request(request)
        if request.response_schema is not None:
            schemas.check_schema(request.response_schema)
        decision = self._check_licence(request.model_id, purpose, request.context)
        plan = self._targets.plan(
            request.model_id,
            request.version_id,
            local_only=request.local_only,
            endpoint_id=request.endpoint_id,
        )
        request = _with_limits(request, plan)
        key = key_of(request, target=plan.identity) if request.use_cache else None
        asked_in = self.answers.forgotten
        if key is not None and (kept := self.answers.find(key)):
            result = self._from_kept(kept, request, decision, started)
            if result is not None:
                return result
        if cancel.cancelled:
            return self._never_sent(request, decision, plan)
        try:
            target = self._targets.open(
                plan, wait_seconds=request.wait_for_model_seconds, cancel=cancel
            )
        except ModelNotReadyError:
            if cancel.cancelled:
                return self._never_sent(request, decision, plan)
            raise
        call = _Call(
            id=new_id(),
            model_id=request.model_id,
            purpose=purpose,
            context=request.context,
            target=target,
        )
        self._check_egress(target)
        ask = _ask(request, target)
        self._check_length(plan, target, ask.messages, ask.most_tokens, cancel, exactly=False)
        held = self._hold(call, ask)
        try:
            self._say_started(call)
        except BaseException:
            self._cost.release(held)
            raise
        outcome = _Outcome(status=ResultStatus.ERROR, answer=Answer())
        try:
            try:
                self._check_length(plan, target, ask.messages, ask.most_tokens, cancel)
            except BaseException:
                self._cost.release(held)
                raise
            outcome = self._answer(call, plan, request, ask, held, cancel, say)
            answered_at = self._now()
            if key is not None and outcome.status is ResultStatus.COMPLETE:
                self._keep(key, call, outcome, answered_at, asked_in)
        finally:
            self._say_ended(call, outcome, started)
        return GenerateResult(
            status=outcome.status,
            text=outcome.answer.text,
            data=outcome.data,
            reasoning=outcome.answer.reasoning or None,
            provenance=self._provenance(
                decision, request.context, self._version(call, outcome.answer)
            ),
            usage=call.used,
            error=outcome.error,
            cost_micros=call.cost_micros,
            currency=call.currency,
            duration_ms=_since(started),
            answered_at=answered_at,
            settings_not_used=outcome.not_used,
        )

    def _answer(
        self,
        call: _Call,
        plan: Plan,
        request: GenerateRequest,
        ask: Ask,
        held: str,
        cancel: CancelToken,
        say: Callable[[str], None] | None,
    ) -> _Outcome:
        """Ask, and ask again while the answer does not fit the schema."""
        schema = request.response_schema
        name = call.target.title
        silent = call.target.silence(request.timeout_seconds)
        rounds = 1 if schema is None else request.schema_retries + 1
        outcome = _Outcome(status=ResultStatus.INVALID, answer=Answer())
        for round in range(1, rounds + 1):
            if round > 1:
                try:
                    self._check_length(
                        plan, call.target, ask.messages, ask.most_tokens, cancel, exactly=False
                    )
                    held = self._hold(call, ask)
                except CallRefusedError as refusal:
                    error = ServiceError(
                        code=refusal.code, detail=refusal.detail, next_step=refusal.next_step
                    )
                    return replace(outcome, error=error)
            tries: list[Answer] = []
            try:
                answer, not_used = self._send(
                    call, ask, held, silent, cancel, tries, say if schema is None else None
                )
            except Cancelled:
                return _Outcome(status=ResultStatus.CANCELLED, answer=_last(tries))
            except Trouble as trouble:
                error = explain(trouble, name)
                return _Outcome(status=ResultStatus.ERROR, answer=_last(tries), error=error)
            assert answer.finish is not None
            take_out_reasoning(answer)
            if answer.finish in _FINISH:
                status = _FINISH[answer.finish]
                code = {
                    ResultStatus.REFUSED: "answer_refused",
                    ResultStatus.ERROR: "answer_stopped",
                }.get(status)
                known = service_error(code, name, service_code=answer.finish_name) if code else None
                return _Outcome(status=status, answer=answer, error=known, not_used=not_used)
            if schema is None or not answer.text.strip():
                status = ResultStatus.COMPLETE if answer.text.strip() else ResultStatus.EMPTY
                return _Outcome(status=status, answer=answer, not_used=not_used)
            data, problem = schemas.read(answer.text, schema)
            if not problem and answer.finish is Finish.DONE:
                return _Outcome(
                    status=ResultStatus.COMPLETE, answer=answer, data=data, not_used=not_used
                )
            outcome = _Outcome(
                status=ResultStatus.INVALID,
                answer=answer,
                error=service_error("answer_not_in_schema", name, tries=round),
                not_used=not_used,
            )
            again = (
                Message(role="assistant", content=answer.text),
                Message(role="user", content=schemas.correction(schema, problem)),
            )
            ask = replace(ask, messages=(*_ask(request, call.target).messages, *again))
        return outcome

    def _send(
        self,
        call: _Call,
        ask: Ask,
        held: str,
        silent: float,
        cancel: CancelToken,
        tries: list[Answer],
        say: Callable[[str], None] | None,
    ) -> tuple[Answer, tuple[str, ...]]:
        """Send one question. Leave out the settings that this service turns down."""
        address, service = call.target.address, call.target.address.service
        place = (address.id, ask.model_name)
        started_at = self._now()
        try:
            while True:
                without = self._refused_settings.get(place, frozenset())
                question = _with_schema_told(ask, service.enforces(ask.schema or {}, without))
                request = service.ask(question, without)
                try:
                    with self._gpu_clock.working(call.gpu_work):
                        answer = self._sender.ask(
                            address,
                            request,
                            silent_seconds=silent,
                            cancel=cancel,
                            tries=tries,
                            say=say,
                        )
                    return answer, request.not_used
                except Trouble as trouble:
                    setting = trouble.setting
                    if trouble.code != "request_not_accepted":
                        raise
                    if not setting and ask.schema and service.enforces(ask.schema, without):
                        setting = "response_format"  # nothing else is unusual in this request
                    if not setting or setting in without:
                        raise
                    self._refused_settings[place] = without | {setting}
        finally:
            self._settle(call, ask, held, started_at, tries)

    def _embed_batch(
        self, call: _Call, texts: list[str], cancel: CancelToken
    ) -> tuple[list[tuple[float, ...]], str]:
        target = call.target
        ask = Ask(
            model_name=target.model_name,
            messages=tuple(Message(role="user", content=text) for text in texts),
            max_output_tokens=0,
        )
        held = self._hold(call, ask)
        started_at = self._now()
        used = Answer(output_tokens=0)
        try:
            with self._gpu_clock.working(call.gpu_work):
                body = self._sender.fetch(
                    target.address,
                    embedding_call(target.model_name, texts),
                    silent_seconds=target.silence(120),
                    cancel=cancel,
                )
            used.accepted = True
            vectors, version, used.input_tokens = read_embeddings(body, len(texts))
            return vectors, version
        except Cancelled:
            used.accepted = True
            raise
        finally:
            self._settle(call, ask, held, started_at, [used])

    # --- the checks ------------------------------------------------------------

    def _check_licence(
        self, model_id: str, purpose: Purpose, context: CallContext
    ) -> LicenceDecision:
        decision = self._catalogue.licence_check(
            model_id,
            purpose,
            project_id=context.project_id,
            line_id=context.line_id,
            job_id=context.job_id,
        )
        if not decision.allowed:
            raise LicenceRefusedError(decision)
        return decision

    def _check_egress(self, target: Target) -> None:
        try:
            self._egress.check(target.address.url("/"), target.address.purpose)
        except security.EgressRefusedError as error:
            raise EgressRefusedError(error.detail, error.next_step) from error

    def _check_length(
        self,
        plan: Plan,
        target: Target,
        messages: Sequence[Message],
        room: int,
        cancel: CancelToken,
        *,
        exactly: bool = True,
    ) -> None:
        """Refuse a text that is too long. Near the limit, the service itself counts, because
        a guess would refuse texts that fit. With `exactly=False` only a clear case is refused.
        """
        limit = target.context_tokens
        if limit is None or tokens.at_most(messages) + room <= limit:
            return
        count = tokens.guess(message.content for message in messages)
        if tokens.at_least(messages) + room <= limit:
            if not exactly:
                return
            ask = Ask(model_name=target.model_name, messages=tuple(messages), max_output_tokens=1)
            count = self._count(target, ask, cancel) or count
        if count + room > limit:
            raise TextTooLongError(tokens=count + room, limit=limit, model_name=plan.model.name)

    def _count(self, target: Target, ask: Ask, cancel: CancelToken) -> int | None:
        request = target.address.service.count(ask)
        if request is None:
            return None
        try:
            body = self._sender.fetch(
                target.address, request, silent_seconds=target.silence(60), cancel=cancel
            )
            return target.address.service.read_count(body)
        except (Trouble, Cancelled):
            return None  # the question itself will say what is wrong

    # --- money -----------------------------------------------------------------

    def _hold(self, call: _Call, ask: Ask) -> str:
        """Ask every budget, and hold what this question can cost at most."""
        call.questions += 1
        if PurchasePath.parse(call.target.path).kind is PathKind.OWN_GPU:
            amount = self._price_of_time(call.target)
        else:
            answer = self._pricing.price(call.model_id, call.target.path, self._now())
            most = TokenUsage(
                input_tokens=tokens.at_most(ask.messages), output_tokens=ask.most_tokens
            )
            amount = token_cost(answer.price, most).amount if answer.price is not None else None
        reservation = self._cost.reserve(
            call.scope,
            amount,
            key=f"llm:{call.id}:{call.questions}",
            model=call.model_id,
            running=call.questions > 1,
        )
        if not reservation.decision.allowed or reservation.id is None:
            decision = reservation.decision
            raise BudgetRefusedError(decision.reason, decision.next_step)
        return reservation.id

    def _price_of_time(self, target: Target) -> Money | None:
        """What one call holds on GPUs that are paid by the hour: its share of the time until the
        clock writes again. Nobody knows how long the answer takes, so the budget stops the next
        call, and not this one. None means that the price is missing."""
        free, here = Money.zero("USD"), target.path == THIS_COMPUTER
        if target.gpus is None:
            return free if here else None
        found = self._pricing.gpu_price(target.gpus.name, target.path, self._now())
        if found.price is None:
            return free if here and found.status is PriceStatus.UNKNOWN else None
        use = GpuUsage(target.gpus.count, round(WRITE_EVERY_SECONDS))
        whole = gpu_cost(found.price, use).amount
        return Money.from_picos(whole.total_picos // target.address.max_parallel, whole.currency)

    def _settle(
        self, call: _Call, ask: Ask, held: str, started_at: datetime, tries: Sequence[Answer]
    ) -> None:
        """Record what the tries used, also after a failure or a cancel."""
        taken = [answer for answer in tries if answer.accepted]
        attempts = call.used.attempts + len(tries)
        if not taken:
            call.used = replace(call.used, attempts=attempts)
            self._cost.release(held)
            return
        guessed = tokens.guess(message.content for message in ask.messages)
        put_in = got_out = cached = written = 0
        estimated = False
        for answer in taken:
            if answer.input_tokens is None or answer.output_tokens is None:
                estimated = True
            put_in += guessed if answer.input_tokens is None else answer.input_tokens
            got_out += (
                tokens.guess((answer.text, answer.reasoning))
                if answer.output_tokens is None
                else answer.output_tokens
            )
            cached += answer.cached_input_tokens
            written += answer.cache_write_tokens
        call.used = Usage(
            input_tokens=call.used.input_tokens + put_in,
            output_tokens=call.used.output_tokens + got_out,
            cached_input_tokens=call.used.cached_input_tokens + cached,
            attempts=attempts,
            estimated=call.used.estimated or estimated,
        )
        receipt = self._cost.settle(
            held,
            CostEntry(
                key=f"llm:{call.id}:{call.questions}",
                occurred_at=started_at,
                scope=call.scope,
                source=call.source,
                item=call.model_id,
                path=call.target.path,
                usage=TokenUsage(
                    input_tokens=put_in,
                    output_tokens=got_out,
                    cached_input_tokens=cached,
                    cache_write_tokens=written,
                    requests=len(taken),
                ),
                usage_estimated=estimated,
            ),
        )
        if (amount := receipt.entry.amount) is None:
            call.price_missing = True
        else:
            call.cost = amount if call.cost is None else call.cost + amount

    # --- records ---------------------------------------------------------------

    def _say_started(self, call: _Call) -> None:
        self._record(call, "llm.call_started", AuditResult.STARTED, {})

    def _say_ended(self, call: _Call, outcome: _Outcome, started: float) -> None:
        """The model, the size and the time. Never the text."""
        used, took = call.used, _since(started)
        details: dict[str, str | int | bool | None] = {
            "status": outcome.status.value,
            "model_version": self._version(call, outcome.answer)[:200],
            "input_tokens": used.input_tokens,
            "output_tokens": used.output_tokens,
            "attempts": used.attempts,
            "duration_ms": took,
        }
        if outcome.error is not None:
            details["error_code"] = outcome.error.code
        failed = outcome.status in (ResultStatus.ERROR, ResultStatus.INVALID)
        result = AuditResult.FAILED if failed else AuditResult.SUCCEEDED
        self._record(call, "llm.call_ended", result, details)
        log.info(
            "model call %s: %s for %s, %s, %d + %d tokens, %d tries, %d ms",
            call.id,
            call.model_id,
            call.purpose.value,
            outcome.status.value,
            used.input_tokens,
            used.output_tokens,
            used.attempts,
            took,
        )

    def _record(
        self, call: _Call, action: str, result: AuditResult, details: security.Details
    ) -> None:
        about = {
            "call_id": call.id,
            "purpose": call.purpose.value,
            "job_id": call.context.job_id,
            "bought_through": call.target.path,
        }
        self._audit.record(
            action,
            "model",
            call.model_id,
            {**about, **details},
            category=AuditCategory.GENERATION,
            result=result,
            project_id=call.context.project_id,
        )

    @staticmethod
    def _version(call: _Call, answer: Answer) -> str:
        """The exact weights where we know them, otherwise what the service says that it ran."""
        return call.target.version or answer.model_version or call.target.model_name

    @staticmethod
    def _provenance(decision: LicenceDecision, context: CallContext, version: str) -> Provenance:
        return Provenance(
            model_id=decision.model_id,
            model_version=version,
            provider=decision.provider or "unknown",
            terms_name=decision.terms_name,
            terms_version=decision.terms_version,
            terms_read_on=decision.terms_read_on,
            purpose=decision.purpose,
            prompt_version=context.prompt_version,
            approval_id=decision.approval_id,
            approved_by=decision.approved_by,
        )

    # --- kept answers ----------------------------------------------------------

    def _keep(
        self, key: str, call: _Call, outcome: _Outcome, answered_at: datetime, asked_in: int
    ) -> None:
        answer = outcome.answer
        kept = KeptAnswer(
            model_version=self._version(call, answer),
            text=answer.text,
            reasoning=answer.reasoning or None,
            settings_not_used=outcome.not_used,
            answered_at=answered_at,
        )
        self.answers.keep(key, call.model_id, kept, asked_in=asked_in)

    def _from_kept(
        self,
        kept: KeptAnswer,
        request: GenerateRequest,
        decision: LicenceDecision,
        started: float,
    ) -> GenerateResult | None:
        data = None
        if request.response_schema is not None:
            data, problem = schemas.read(kept.text, request.response_schema)
            if problem:
                return None
        return GenerateResult(
            status=ResultStatus.COMPLETE,
            text=kept.text,
            data=data,
            reasoning=kept.reasoning,
            provenance=self._provenance(decision, request.context, kept.model_version),
            usage=Usage(),
            cost_micros=0,
            duration_ms=_since(started),
            from_cache=True,
            answered_at=kept.answered_at,
            settings_not_used=kept.settings_not_used,
        )

    def _never_sent(
        self, request: GenerateRequest, decision: LicenceDecision, plan: Plan
    ) -> GenerateResult:
        version = plan.model.revision or plan.model.id
        return GenerateResult(
            status=ResultStatus.CANCELLED,
            text="",
            provenance=self._provenance(decision, request.context, version),
            usage=Usage(),
            cost_micros=0,
        )

    def _at_once(self, requests: Sequence[GenerateRequest]) -> int:
        models = {
            (it.model_id, it.version_id, it.local_only or it.endpoint_id is not None)
            for it in requests
        }
        wanted = sum(self._targets.parallel(*model) for model in models)
        return max(1, min(wanted, MOST_AT_ONCE))


# --- helpers -------------------------------------------------------------------


def _with_limits(request: GenerateRequest, plan: Plan) -> GenerateRequest:
    """Fill in the room for reasoning steps, and keep to the longest answer of the model."""
    room = request.max_reasoning_tokens
    if room is None:
        room = HOSTED_REASONING_TOKENS if plan.model.kind is ModelKind.HOSTED else 0
    most = plan.model.max_output_tokens.value
    if most is not None:
        if request.max_output_tokens > most:
            raise RequestNotValidError(
                f"{plan.model.name} writes at most {most:,} tokens in one answer.",
                "Lower the length of the answer, or pick another model.",
            )
        room = min(room, most - request.max_output_tokens)
    return replace(request, max_reasoning_tokens=room)


def _ask(request: GenerateRequest, target: Target) -> Ask:
    return Ask(
        model_name=target.model_name,
        messages=request.messages,
        max_output_tokens=request.max_output_tokens,
        max_reasoning_tokens=request.max_reasoning_tokens or 0,
        temperature=request.temperature,
        top_p=request.top_p,
        seed=request.seed,
        stop=request.stop,
        schema=request.response_schema,
    )


def _with_schema_told(ask: Ask, enforced: bool) -> Ask:
    """When the service does not enforce the schema, the first message has to name it."""
    if ask.schema is None or enforced:
        return ask
    told = Message(role="system", content=schemas.instruction(ask.schema))
    own = [message for message in ask.messages if message.role == "system"]
    if own:  # some model templates take only one system message, in the first place
        told = Message(
            role="system", content="\n\n".join([*(m.content for m in own), told.content])
        )
    return replace(ask, messages=(told, *ask.turns))


def _last(tries: Sequence[Answer]) -> Answer:
    return tries[-1] if tries else Answer()


def _since(started: float) -> int:
    return round((time.monotonic() - started) * 1000)
