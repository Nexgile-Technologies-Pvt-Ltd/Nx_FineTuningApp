"""One request on its way from an agent to a model and back."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from nx_gateway.attempt import CHAT, OPERATIONS, Attempt, Message, Reply, Send, count
from nx_gateway.behind import TASK_HEADER, named_agent
from nx_gateway.conversations import Talk
from nx_gateway.decide import (
    BUDGET_REACHED,
    BUDGET_SWITCH,
    USUAL_OUTPUT_TOKENS,
    Book,
    Decision,
    Request,
    TaskNotAllowedError,
    after_failures,
    decide,
)
from nx_gateway.errors import GatewayError, model_error
from nx_gateway.fallback import (
    RULES,
    UNKNOWN_ERROR,
    Permit,
    Step,
    asked_wait,
    service_runs_tools,
    wait_before,
)
from nx_gateway.ids import new_id
from nx_gateway.limits import Admission
from nx_gateway.log import Entry, Result
from nx_gateway.repeats import SharedAnswer
from nx_gateway.runtime import Runtime, key_in
from nx_gateway.settings import Agent, Key, Limits, Policy, Settings, Target, Timeouts
from nx_gateway.timing import Stopwatch

__all__ = ["AUTO", "OPERATIONS", "Exchange", "Message", "Receive", "Reply", "Send"]

logger = logging.getLogger(__name__)

type Receive = Callable[[], Awaitable[Message]]

#: The name to send as ``model``. The router then chooses.
AUTO = "auto"

#: For the price before the model has counted: an estimate, and it is only used to compare.
BYTES_PER_TOKEN = 4

#: How long the caller waits: for the whole answer, or for the next bytes. The OpenAI client
#: sends the second one by itself.
TIME_LIMIT_HEADER = "x-nx-time-limit"
CLIENT_LIMIT_HEADER = "x-stainless-read-timeout"

#: "safe" says that a tool of the model's service may run twice for this request.
REPEAT_HEADER = "x-nx-repeat"
#: The agent's own name for a conversation, which then stays with one model. Without it, the
#: gateway knows a conversation by its texts, see ``conversations.py``.
CONVERSATION_HEADER = "x-nx-conversation"


CHECK_FAILED = "router.check_failed"
_BUDGET_IS_USED = (BUDGET_REACHED, BUDGET_SWITCH)


def _text(header: bytes) -> str:
    """HTTP leaves open how a header writes "ü". Most programs send UTF-8."""
    try:
        return header.decode()
    except UnicodeDecodeError:
        return header.decode("latin-1")


def caller_of(scope: Message) -> str:
    """The address of the computer that asks."""
    client = scope.get("client")
    return str(client[0]) if client else ""


class CallerGoneError(Exception):
    """The caller hung up. Nobody is left to answer."""


class Exchange:
    def __init__(
        self, runtime: Runtime, operation: str, scope: Message, receive: Receive, send: Send
    ) -> None:
        self.runtime = runtime
        self.watch = Stopwatch()
        self.entry = Entry(id=new_id(), at=datetime.now(UTC), operation=operation)
        self.reply = Reply(send, self.entry.id, self.watch, runtime.masker)
        self._admission: Admission | None = None
        self._shared: tuple[bytes, SharedAnswer] | None = None
        """Others may get this answer, too."""
        self._is_repeat = False
        """This request got the answer of an earlier one, which the log has already."""
        self._target: Target | None = None
        self._talk: Talk | None = None
        self._decision: Decision | None = None
        self._failed: dict[str, _Failure] = {}
        self._scope = scope
        self._send = send
        self._receive = receive

    async def run(self, slug: str) -> None:
        headers = {k.decode("latin-1"): _text(v) for k, v in self._scope["headers"]}
        try:
            agent, key = await self.runtime.let_in(
                slug, headers.get("authorization"), caller_of(self._scope)
            )
        except GatewayError as error:
            await self.reply.error(error)
            return
        entry = self.entry
        entry.agent_id, entry.project_id = agent.id, agent.project_id
        entry.key_id, entry.is_test = key.id, key.is_test
        settings = self.runtime.settings
        entry.settings_revision = settings.revision
        if settings.policy is not None:
            entry.policy_version_id = settings.policy.version_id
            entry.policy_number = settings.policy.number
        try:
            await self._handle(agent, key, headers)
        except CallerGoneError:
            entry.result = Result.CANCELLED
        except GatewayError as error:
            await self._fail(error)
        except Exception:
            # The type and the place are enough to find it. A message could hold text.
            logger.exception("Unexpected error in request %s", entry.id)
            await self._fail(
                model_error(
                    "router.internal_error",
                    "The gateway could not handle this request.",
                    "Try again. If it happens again, look at the router screen.",
                    status=500,
                )
            )
        finally:
            entry.status = self.reply.status
            entry.total_ms = self.watch.elapsed_ms()
            entry.added_ms = self.watch.added_ms()
            if self._admission is not None:
                self._admission.end((entry.input_tokens or 0) + (entry.output_tokens or 0))
            if entry.result in (Result.ANSWERED, Result.ANSWERED_BY_FALLBACK):
                self.runtime.added_times.add(entry.added_ms)
            if self._shared is not None:
                whole = entry.result in (Result.ANSWERED, Result.ANSWERED_BY_FALLBACK)
                self.runtime.repeats.end(self._shared[0], is_whole=whole)
            if self._talk is not None and self.reply.status == 200:
                self._keep_conversation(self._talk)
            if not self._is_repeat:
                number = self.runtime.log.add(entry)
                self.runtime.tally.add(entry, self._target, self.runtime.log.instance, number)

    async def _handle(self, agent: Agent, key: Key, headers: dict[str, str]) -> None:
        # One request uses one set of settings, also when new ones arrive meanwhile.
        book = self.runtime.book
        gateway, agent = agent, self._agent_named_by(agent, headers, book)
        body = await self._read_body(headers, book.settings.limits)
        payload = _parse(body)
        if await self._has_an_answer(gateway, key, headers, body):
            return
        self.entry.streamed = payload.get("stream") is True
        if (user := _user(headers, payload)) is not None:
            self.entry.user_digest = self.runtime.digests.user(user)
        if self.entry.operation == CHAT:
            self._talk = self._conversation(book, agent, headers, payload)
        limits = _time_limits(headers, book.settings.timeouts, self.watch)
        input_tokens = len(body) // BYTES_PER_TOKEN
        longest = count(payload.get("max_completion_tokens", payload.get("max_tokens")))
        usual = USUAL_OUTPUT_TOKENS if self.entry.operation == CHAT else 0
        self._admission = self.runtime.limits.admit(
            key,
            input_tokens=input_tokens,
            output_tokens=longest if longest is not None else usual,
        )
        try:
            decision = self._decide(book, agent, key, headers, payload, input_tokens, longest)
        except GatewayError:
            raise
        except Exception:
            # A check that cannot run must not let a request through.
            logger.exception("The rules could not be checked for request %s", self.entry.id)
            raise GatewayError(
                503,
                CHECK_FAILED,
                "The rules for this request could not be checked, so no model got it.",
                "Try again. If it happens again, look at the rules on the router screen.",
                kind="api_error",
            ) from None
        self._decision = decision
        # Before anything else can happen, so that no other request gets the same money.
        self._note_target(book, decision, decision.plan[0])
        self.runtime.log.begin(self.entry)
        repeatable = headers.get(REPEAT_HEADER, "").strip().lower() == "safe"
        await self._until_caller_leaves(
            self._answer(book, decision, payload, limits, repeatable=repeatable)
        )

    def _agent_named_by(self, caller: Agent, headers: dict[str, str], book: Book) -> Agent:
        """Whose request this is when a gateway in front passes it on."""
        agent = named_agent(
            book.settings.agents,
            caller,
            key_in(headers.get("authorization")) or "",
            headers,
            self.entry.at,
        )
        if agent is None:
            return caller
        self.entry.agent_id, self.entry.project_id = agent.id, agent.project_id
        self.entry.details = {"passed_on_by": caller.name}
        return agent

    async def _has_an_answer(
        self, caller: Agent, key: Key, headers: dict[str, str], body: bytes
    ) -> bool:
        """True when this was asked already, and the caller has got the same answer."""
        repeats, entry = self.runtime.repeats, self.entry
        same = (key.id, entry.agent_id or "", entry.operation, headers.get(TASK_HEADER, ""))
        is_gateway = caller.speaks_for is not None
        name = repeats.name_of(headers, *same, body=body, is_gateway=is_gateway)
        if name is None:
            return False
        if (answer := repeats.find(name)) is not None:
            self._is_repeat = True
            await answer.read(self._send, self._receive)
            return True
        self._shared = name, repeats.begin(name)
        self.reply.send_by(self._shared[1].recording(self._send))
        return False

    def _conversation(
        self, book: Book, agent: Agent, headers: dict[str, str], payload: dict[str, Any]
    ) -> Talk | None:
        policy, name = book.settings.policy, headers.get(CONVERSATION_HEADER) or None
        minutes = (policy or Policy(version_id="", number=0)).conversation_minutes
        if name is None and minutes == 0:
            return None
        talk = Talk(
            self.runtime.conversations,
            agent_id=agent.id,
            name=name,
            messages=payload.get("messages"),
            request_id=self.entry.id,
            now=self.entry.at,
            minutes=minutes,
        )
        self.entry.conversation_digest = talk.digest
        self.entry.details["conversation"] = {"by": "name" if talk.named else "text"}
        return talk if minutes else None

    def _decide(
        self,
        book: Book,
        agent: Agent,
        key: Key,
        headers: dict[str, str],
        payload: dict[str, Any],
        input_tokens: int,
        max_output_tokens: int | None,
    ) -> Decision:
        name = headers.get(TASK_HEADER) or payload["model"]
        request = Request(
            agent_id=agent.id,
            at=self.entry.at,
            id=self.entry.id,
            conversation=self._talk.seed
            if self._talk is not None and (self._talk.named or self._talk.link is not None)
            else headers.get(CONVERSATION_HEADER) or None,
            named_task=None if name == AUTO else name,
            data_class=headers.get("x-nx-data-class") or None,
            region=headers.get("x-nx-region") or None,
            user_group=headers.get("x-nx-user-group") or None,
            has_tools=bool(payload.get("tools") or payload.get("functions")),
            input_tokens=input_tokens,
            max_output_tokens=max_output_tokens,
        )
        try:
            decision = decide(
                book,
                request,
                key,
                used=self.runtime.tally.used(request.at),
                bond_for=self._talk.bond_for if self._talk is not None else None,
            )
        except TaskNotAllowedError:
            raise GatewayError(
                403,
                "router.task_not_allowed",
                "The key of this agent is not for this task.",
                "Name a task that the key is for, or allow this task on the router screen.",
                kind="permission_error",
            ) from None
        self.entry.task, self.entry.decision = decision.task, decision.as_dict(book)
        if (moving := decision.moving) is not None:
            self.entry.rollout_id, self.entry.rollout_step = moving.id, moving.step
            self.entry.rollout_new = moving.to_new
        self.entry.details |= {
            **decision.details,
            "has_tools": request.has_tools,
            "request_tokens": request.input_tokens,
            "max_output_tokens": request.max_output_tokens,
        }
        if not decision.candidates:
            raise GatewayError(
                503,
                "router.no_model",
                decision.reason,
                "Choose a model for this agent on the router screen.",
                kind="api_error",
            )
        if not decision.plan:
            if any(c.reason_code in _BUDGET_IS_USED for c in decision.candidates):
                raise _over_budget(book, decision)
            reasons = " ".join(
                f"“{book.targets[c.target_id].name}”: {c.reason}" for c in decision.candidates
            )
            raise GatewayError(
                403,
                "router.no_model_allowed",
                f"{decision.reason} {reasons}".strip(),
                "Look at the rules and the tests on the router screen.",
                kind="permission_error",
            )
        return decision

    def _note_target(self, book: Book, decision: Decision, target_id: str) -> None:
        self._target = target = book.targets[target_id]
        cost = next(c.cost_picos for c in decision.candidates if c.target_id == target_id)
        self.runtime.tally.hold(self.entry, target, cost or 0)
        self.entry.target_id = target.id
        self.entry.line_id, self.entry.version_id = target.line_id, target.version_id
        self.entry.endpoint_id = target.endpoint_id
        self.entry.kind = target.kind.value

    def _keep_conversation(self, talk: Talk) -> None:
        """From now on it is with the model that answered. The log says why it is another one."""
        entry, decision, target = self.entry, self._decision, self._target
        if decision is None or target is None or self._is_repeat:
            return
        details: dict[str, Any] = {**entry.details["conversation"], "state": "new"}
        if (step := decision.step) is not None:
            details["state"] = "kept"
            if target.id != step.from_target_id or step.reason_code == "router.version_switched":
                failure = self._failed.get(step.from_target_id)
                code, reason = step.reason_code, step.reason
                if failure is not None:
                    code, reason = failure.reason()
                details |= {
                    "state": "changed",
                    "from_target_id": step.from_target_id,
                    "reason_code": code,
                    "reason": reason,
                }
        entry.details["conversation"] = details
        moving, used = decision.moving, (entry.input_tokens, entry.output_tokens)
        talk.answered(
            target,
            task=decision.task,
            is_whole=entry.result in (Result.ANSWERED, Result.ANSWERED_BY_FALLBACK),
            now=datetime.now(UTC),
            move_id=moving.id
            if moving is not None and moving.to_new and target.id == decision.plan[0]
            else None,
            tokens=sum(used) if None not in used else None,  # type: ignore[arg-type]
        )

    async def _fail(self, error: GatewayError) -> None:
        self.entry.error_code = error.code
        busy = error.code == "router.model_busy"
        failed = busy or (error.status >= 500 and error.code != CHECK_FAILED)
        self.entry.result = Result.FAILED if failed else Result.REFUSED
        if self.reply.started:
            self.entry.result = Result.INTERRUPTED
        await self.reply.error(error)

    # The request

    async def _read_body(self, headers: dict[str, str], limits: Limits) -> bytes:
        too_large = GatewayError(
            413,
            "router.request_too_large",
            f"This request is larger than the limit of {limits.max_request_bytes:,} bytes.",
            "Send less text or smaller pictures, or raise the limit on the router screen.",
        )
        stated = headers.get("content-length", "")
        if stated.isdigit() and int(stated) > limits.max_request_bytes:
            raise too_large
        body = bytearray()
        try:
            with self.watch.waiting():
                async with asyncio.timeout(limits.receive_seconds):
                    more = True
                    while more:
                        message = await self._receive()
                        if message["type"] == "http.disconnect":
                            raise CallerGoneError
                        body += message.get("body", b"")
                        more = message.get("more_body", False)
                        if len(body) > limits.max_request_bytes:
                            raise too_large
        except TimeoutError:
            raise GatewayError(
                408,
                "router.request_too_slow",
                f"The request did not arrive within {limits.receive_seconds:g} seconds.",
                "Check the network, then send it again.",
            ) from None
        return bytes(body)

    async def _until_caller_leaves(self, work: Awaitable[None]) -> None:
        """Run ``work``, and stop it as soon as the caller hangs up."""

        async def caller_left() -> None:
            while (await self._receive())["type"] != "http.disconnect":
                pass

        answer = asyncio.ensure_future(work)
        left = asyncio.ensure_future(caller_left())
        try:
            await asyncio.wait({answer, left}, return_when=asyncio.FIRST_COMPLETED)
            shared = self._shared[1] if self._shared is not None else None
            if not answer.done() and not (shared and await shared.still_wanted(answer)):
                raise CallerGoneError
            await answer
        finally:
            for task in (answer, left):
                task.cancel()
            # Wait until the connection to the model is really closed.
            await asyncio.gather(answer, left, return_exceptions=True)

    # The models

    async def _answer(
        self,
        book: Book,
        decision: Decision,
        payload: dict[str, Any],
        limits: _TimeLimits,
        *,
        repeatable: bool,
    ) -> None:
        """Go through the allowed models until one answers, all within the time limits."""
        repeatable = repeatable or not service_runs_tools(payload)
        failed = self._failed
        try:
            async with asyncio.timeout_at(limits.start) as clock:
                self.reply.on_start = lambda: clock.reschedule(limits.end)
                for target_id in decision.plan:
                    target = book.targets[target_id]
                    permit = self.runtime.breaker.ask(
                        target_id, last=target_id == decision.plan[-1]
                    )
                    if permit is None:
                        failed[target_id] = _Failure(_paused(target))
                        continue
                    self._note_target(book, decision, target_id)
                    if failed:
                        self._note_failures(book, decision, failed, target_id)
                    work = _Work(book.settings, target, permit, payload, repeatable, limits.start)
                    asked = self.watch.elapsed_ms()
                    with self.runtime.answering(target):
                        failure = await self._try(work)
                    if failure is None:
                        by_fallback = target_id != decision.plan[0]
                        self.entry.result = (
                            Result.ANSWERED_BY_FALLBACK if by_fallback else Result.ANSWERED
                        )
                        return
                    failed[target_id] = failure
                    self.entry.failed_models.append(
                        {
                            "target_id": target.id,
                            "version_id": target.version_id,
                            "endpoint_id": target.endpoint_id,
                            "error_code": failure.error.code,
                            "tries": failure.tries,
                            "total_ms": self.watch.elapsed_ms() - asked,
                        }
                    )
        except TimeoutError:
            raise _out_of_time(limits, failed, started=self.reply.started) from None
        finally:
            self.reply.on_start = None
        self._note_failures(book, decision, failed, None)
        raise _nobody_answered([failure.error for failure in failed.values()])

    async def _try(self, work: _Work) -> _Failure | None:
        """Ask one model, and once more where that makes sense. After a failure that comes
        back, the next model may answer. Any other one is raised."""
        fallback, permit = work.settings.fallback, work.permit
        for tries in itertools.count(1):
            try:
                await self._ask(work)
            except GatewayError as error:
                permit.failed(error.code)
                rule = RULES.get(error.code, UNKNOWN_ERROR)
                if self.reply.started or rule.step is Step.STOP:
                    raise
                if rule.may_have_acted and not work.repeatable:
                    self._note_not_repeated()
                    # The client of OpenAI repeats a request by itself, unless told not to.
                    error.headers["x-should-retry"] = "false"
                    raise
                failure = _Failure(error, tries)
                if rule.step is Step.NEXT or tries > fallback.repeats or permit.once:
                    return failure
                wait = wait_before(tries, fallback, asked_wait(error.headers.get("retry-after")))
                if wait is None or asyncio.get_running_loop().time() + wait >= work.latest:
                    return failure
                with self.watch.waiting():
                    await asyncio.sleep(wait)
            except BaseException:
                permit.dropped()
                raise
            else:
                permit.worked()
                return None
        raise AssertionError("unreachable")

    def _hear(self, part: dict[str, Any]) -> None:
        if self._talk is not None and self._talk.reading is not None:
            self._talk.reading.hear(part)

    async def _ask(self, work: _Work) -> None:
        entry = self.entry
        if self._talk is not None and self._talk.reading is not None:
            self._talk.reading.again()
        # Counts of an answer that broke off are not those of the next one.
        entry.input_tokens = entry.cached_input_tokens = entry.output_tokens = None
        entry.usage_estimated = False
        await Attempt(
            settings=work.settings,
            target=work.target,
            key=self.runtime.service_key(work.target),
            client=self.runtime.client_for(work.target),
            payload=work.payload,
            entry=entry,
            reply=self.reply,
            watch=self.watch,
            hear=self._hear,
        ).run()

    def _note_failures(
        self, book: Book, decision: Decision, failed: dict[str, _Failure], next_one: str | None
    ) -> None:
        reasons = {target_id: failure.reason() for target_id, failure in failed.items()}
        after = after_failures(decision, book, reasons, next_one)
        self.entry.decision = after.as_dict(book)

    def _note_not_repeated(self) -> None:
        if self.entry.decision is not None:
            self.entry.decision["reason"] += (
                " It was not asked again, and no other model was, because its service runs "
                "tools by itself and may already have run one."
            )


@dataclass(frozen=True, slots=True)
class _Work:
    """One model, and what there is to ask it."""

    settings: Settings
    target: Target
    permit: Permit
    payload: dict[str, Any]
    repeatable: bool
    """The request may go out again after a model could have worked on it."""
    latest: float


@dataclass(frozen=True, slots=True)
class _Failure:
    error: GatewayError
    tries: int = 0

    def reason(self) -> tuple[str, str]:
        """The same words for the same failure, because the log keeps them only once."""
        times = f" It was asked {self.tries} times." if self.tries > 1 else ""
        return self.error.code, self.error.message + times


@dataclass(frozen=True, slots=True, kw_only=True)
class _TimeLimits:
    """When the answer must start, and when it must be complete, by the clock of the event
    loop. The seconds are the same, for a person."""

    start: float
    end: float
    start_seconds: float
    end_seconds: float


def _time_limits(headers: dict[str, str], timeouts: Timeouts, watch: Stopwatch) -> _TimeLimits:
    """The limits of the settings, or those of the caller where they are shorter."""
    whole = _seconds(headers.get(TIME_LIMIT_HEADER))
    if whole is None and headers.get(TIME_LIMIT_HEADER):
        raise GatewayError(
            400,
            "router.time_limit_not_valid",
            f"The time limit in the header {TIME_LIMIT_HEADER} is not a number of seconds.",
            "Send a number above zero, for example 60.",
        )
    next_bytes = _seconds(headers.get(CLIENT_LIMIT_HEADER))
    end = min(timeouts.total_seconds, whole or math.inf)
    start = min(end, next_bytes or math.inf)
    arrived = asyncio.get_running_loop().time() - watch.elapsed_ms() / 1000

    def early(seconds: float) -> float:
        """A little earlier, so that a clear error arrives before the caller hangs up."""
        return arrived + seconds - min(0.5, seconds / 10)

    return _TimeLimits(start=early(start), end=early(end), start_seconds=start, end_seconds=end)


def _seconds(text: str | None) -> float | None:
    try:
        seconds = float(text or "")
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds > 0 else None


def _out_of_time(
    limits: _TimeLimits, failed: dict[str, _Failure], *, started: bool
) -> GatewayError:
    seconds = limits.end_seconds if started else limits.start_seconds
    before = " ".join(failure.error.message for failure in failed.values())
    return model_error(
        "router.time_limit",
        f"The answer was not {'complete' if started else 'there'} within {seconds:g} seconds."
        f" {before}".rstrip(),
        "Ask for a shorter answer, or allow more time.",
        status=504,
    )


def _over_budget(book: Book, decision: Decision) -> GatewayError:
    reasons = " ".join(
        f"“{book.targets[c.target_id].name}”: {c.reason}" for c in decision.candidates
    )
    return GatewayError(
        429,
        BUDGET_REACHED,
        f"A budget does not allow this request. {reasons}",
        "Raise the budget, or wait for the next month if it is one for each month.",
        kind="insufficient_quota",
        # The clients of OpenAI repeat a 429 by themselves. Here that would help nobody.
        headers={"x-should-retry": "false"},
    )


def _paused(target: Target) -> GatewayError:
    return model_error(
        "router.model_paused",
        f"The model “{target.name}” is paused, because it failed several times in a row.",
        "Wait a moment. The gateway tries this model again by itself.",
        status=503,
    )


def _nobody_answered(errors: list[GatewayError]) -> GatewayError:
    """One error for the caller, also when several models failed."""
    codes = {error.code for error in errors}
    if len(errors) == 1 or codes == {"router.request_too_long"}:
        return errors[-1]
    busy = codes == {"router.model_busy"}
    return GatewayError(
        429 if busy else 502,
        "router.all_models_failed",
        f"No model could answer. {' '.join(error.message for error in errors)}",
        "Send the request again in a moment. If it happens again, look at the router screen.",
        kind="rate_limit_error" if busy else "api_error",
        headers=errors[-1].headers,
    )


def _parse(body: bytes) -> dict[str, Any]:
    def refuse(name: str) -> None:
        raise ValueError(name)

    try:
        payload = json.loads(body, parse_constant=refuse)
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        raise GatewayError(
            400,
            "router.request_not_readable",
            "The request is not a JSON object.",
            "Send the fields as one JSON object, as the OpenAI API describes.",
        )
    if not isinstance(payload.get("model"), str) or not payload["model"]:
        raise GatewayError(
            400,
            "router.model_missing",
            "The request does not name a model.",
            "Use the model name “auto”.",
            param="model",
        )
    return payload


def _user(headers: dict[str, str], payload: dict[str, Any]) -> str | None:
    """Who uses the agent, if it says so. The log only gets a digest of it."""
    for value in (
        headers.get("x-nx-user"),
        payload.get("safety_identifier"),
        payload.get("user"),
    ):
        if isinstance(value, str) and value:
            return value
    return None
