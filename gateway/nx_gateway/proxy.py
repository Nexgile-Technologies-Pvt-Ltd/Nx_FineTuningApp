"""One request on its way from an agent to a model and back."""

from __future__ import annotations

import asyncio
import itertools
import json
import logging
import math
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from nx_gateway.attempt import (
    CHAT,
    OPERATIONS,
    REFUSES_CONFIDENCE,
    Attempt,
    Message,
    Reply,
    Send,
    asked_way,
    count,
)
from nx_gateway.behind import TASK_HEADER, named_agent
from nx_gateway.budgets import first_answer
from nx_gateway.conversations import Talk
from nx_gateway.copies import Copy
from nx_gateway.decide import (
    BUDGET_REACHED,
    BUDGET_SWITCH,
    BYTES_PER_TOKEN,
    KEY_LIMIT,
    USUAL_OUTPUT_TOKENS,
    Book,
    Decision,
    Request,
    TaskNotAllowedError,
    after_failures,
    decide,
    hard_case_for,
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
from nx_gateway.familiar import last_question
from nx_gateway.ids import new_id
from nx_gateway.learned import Chances, chances_for
from nx_gateway.limits import Admission, too_many_expensive
from nx_gateway.log import Entry, Result
from nx_gateway.repeats import SharedAnswer
from nx_gateway.runtime import Runtime, key_in
from nx_gateway.settings import (
    Agent,
    HardCase,
    Key,
    Learned,
    Limits,
    Policy,
    Settings,
    Target,
    Timeouts,
)
from nx_gateway.shadow import Drawn, Sample
from nx_gateway.signals import (
    Answer,
    Signal,
    SignalKind,
    is_new_question,
    look_at,
    unlike_training,
)
from nx_gateway.timing import Stopwatch

__all__ = ["AUTO", "OPERATIONS", "Exchange", "Message", "Receive", "Reply", "Send"]

logger = logging.getLogger(__name__)

type Receive = Callable[[], Awaitable[Message]]

#: The name to send as ``model``. The router then chooses.
AUTO = "auto"

#: How long the caller waits: for the whole answer, or for the next bytes. The OpenAI client
#: sends the second one by itself.
TIME_LIMIT_HEADER = "x-nx-time-limit"
CLIENT_LIMIT_HEADER = "x-stainless-read-timeout"

#: "safe" says that a tool of the model's service may run twice for this request.
REPEAT_HEADER = "x-nx-repeat"
#: The agent's own name for a conversation, which then stays with one model. Without it, the
#: gateway knows a conversation by its texts, see ``conversations.py``.
CONVERSATION_HEADER = "x-nx-conversation"

#: They tell the agent that a request was a hard case: with a stronger model, or without.
PASSED_UP_HEADER = "x-nx-passed-up"
NOT_PASSED_UP_HEADER = "x-nx-not-passed-up"
#: The answer has begun, or a tool is at work. So the next question goes to the other model.
NEXT_QUESTION = "router.next_question"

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


def _chances(learned: Learned, payload: dict[str, Any]) -> Chances | None:
    """What the router model says about the question. When it cannot be read, the rule decides,
    because only the rules hold the limits."""
    question = last_question(payload.get("messages"))
    if not question.strip():
        return None
    try:
        return chances_for(learned, question)
    except Exception as error:
        # Its message could hold text.
        logger.error("A router model could not read a question: %s", type(error).__name__)
        return None


def _known_by(task: str, request: Request, key: Key) -> str:
    """How the task of a request was found. A replay with another policy needs that. The word
    of the agent itself is not kept when it is no task."""
    if key.tasks is not None and len(key.tasks) == 1:
        return "key"
    if request.named_task is None:
        return "signs"
    return "name" if request.named_task == task else "other_name"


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
        self._copy: tuple[Agent, Copy] | None = None
        """For `traces`, when this agent is captured."""
        self._decision: Decision | None = None
        self._request: Request | None = None
        self._choose: Callable[..., Decision] | None = None
        """Decides again, with a sign of a hard case."""
        self._signal: Signal | None = None
        """A sign of a hard case that was there before any model was asked."""
        self._waiting: Signal | None = None
        """A sign of a hard case for the next question of this conversation."""
        self._question: tuple[str, str | None] | None = None
        """The question of the user and its task, when a rule for hard cases looks at it."""
        self._sign_is_old = False
        """The sign comes from the answer to an earlier question."""
        self._key: Key | None = None
        self._is_counted = False
        """The limit of the key for the expensive models knows about this request."""
        self._first_target: Target | None = None
        """The model whose answer nobody got, because a stronger one answered."""
        self._failed: dict[str, _Failure] = {}
        self._sample: Sample | None = None
        """For the quality limit of a move in steps."""
        self._drawn: Drawn | None = None
        """Another model answers this request too, after the caller has the real answer."""
        self._answered: Answer | None = None
        """The real answer, if somebody looks at it."""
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
        entry.follow(headers.get("traceparent"))
        entry.agent_id, entry.project_id = agent.id, agent.project_id
        entry.key_id, entry.is_test = key.id, key.is_test
        self._key = key
        settings = self.runtime.settings
        entry.settings_revision = settings.revision
        expensive = settings.expensive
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
                first = first_answer(entry.details) or {}
                tokens = (entry.input_tokens, entry.output_tokens)
                thrown_away = (first.get("input_tokens"), first.get("output_tokens"))
                self._admission.end(sum(count or 0 for count in tokens + thrown_away))
            if entry.result in (Result.ANSWERED, Result.ANSWERED_BY_FALLBACK):
                self.runtime.added_times.add(entry.added_ms)
            if self._shared is not None:
                whole = entry.result in (Result.ANSWERED, Result.ANSWERED_BY_FALLBACK)
                self.runtime.repeats.end(self._shared[0], is_whole=whole)
            if self._talk is not None and self.reply.status == 200:
                self._keep_conversation(self._talk)
            if not self._is_repeat:
                if entry.target_id in expensive:
                    entry.details["expensive"] = True
                self._look_for_additions()
                whole = entry.result in (Result.ANSWERED, Result.ANSWERED_BY_FALLBACK)
                if self._sample is not None and whole and entry.target_id == self._sample.target_id:
                    self.runtime.shadows.keep_sample(self._sample, entry, self._answered)
                if self._copy is not None:
                    agent, copy = self._copy
                    model = self._target.name if self._target is not None else None
                    self.runtime.copies.add(copy, agent, entry, model)
                number = self.runtime.log.add(entry)
                self.runtime.tally.add(
                    entry,
                    self._target,
                    self.runtime.log.instance,
                    number,
                    first_target=self._first_target,
                )
                if self._drawn is not None and whole:
                    self.runtime.shadows.begin(self._drawn, entry, self._answered)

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
            copy = self.runtime.copies.begin(agent, headers, payload, len(body))
            self._copy = (agent, copy) if copy is not None else None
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
        if book.settings.shadows and self.entry.operation == CHAT and not self.entry.is_test:
            assert self._request is not None
            self._drawn = self.runtime.shadows.draw(
                book, self._request, decision.task, payload, len(body)
            )
        if decision.moving is not None and self.entry.operation == CHAT and not self.entry.is_test:
            assert self._request is not None
            self._sample = self.runtime.shadows.sample(
                book, self._request, decision.moving, decision.task, payload.get("messages")
            )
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

        self._request = request

        read: dict[str, Chances | None] = {}

        def chances(learned: Learned) -> Chances | None:
            """The question stays the same, however often somebody decides about it."""
            if learned.id not in read:
                read[learned.id] = _chances(learned, payload)
            return read[learned.id]

        def choose(signal: Signal | None, counted_tokens: int | None = None) -> Decision:
            asked = request
            if counted_tokens is not None:
                asked = replace(request, input_tokens=counted_tokens, counted_tokens=counted_tokens)
            return decide(
                book,
                asked,
                key,
                used=self.runtime.tally.used(request.at),
                expensive_later=self.runtime.limits.wait_for_expensive(key) > 0,
                bond_for=self._talk.bond_for if self._talk is not None else None,
                signal=signal.kind if signal is not None else None,
                chances_for=chances,
            )

        self._choose = choose
        signal = self._sign_of_last_answer(payload)
        self._sign_is_old = signal is not None
        try:
            decision = choose(signal)
        except TaskNotAllowedError:
            raise GatewayError(
                403,
                "router.task_not_allowed",
                "The key of this agent is not for this task.",
                "Name a task that the key is for, or allow this task on the router screen.",
                kind="permission_error",
            ) from None
        if signal is None:
            signal = self._is_unfamiliar(book, decision, payload)
            if signal is not None:
                decision = choose(signal)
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
        if decision.task is not None:
            self.entry.details["task_known_by"] = _known_by(decision.task, request, key)
        if decision.advice is not None:
            self.entry.details["router_model"] = decision.advice.as_dict()
        self._signal = signal
        self._note_hard_case(decision, signal)
        words_decide = decision.stronger is not None or decision.advice is not None
        if words_decide and is_new_question(payload.get("messages")):
            self._question = (last_question(payload["messages"]), decision.task)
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
            if any(c.reason_code == KEY_LIMIT for c in decision.candidates):
                wait = self.runtime.limits.wait_for_expensive(key)
                raise too_many_expensive(key.expensive_per_hour or 0, wait)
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

    def _note_target(
        self, book: Book, decision: Decision, target_id: str, *, also: bool = False
    ) -> None:
        self._target = target = book.targets[target_id]
        cost = next(c.cost_picos for c in decision.candidates if c.target_id == target_id)
        self.runtime.tally.hold(self.entry, target, cost or 0, also=also)
        self.entry.target_id = target.id
        self.entry.line_id, self.entry.version_id = target.line_id, target.version_id
        self.entry.endpoint_id = target.endpoint_id
        self.entry.kind = target.kind.value
        if target.id in book.settings.expensive and not self._is_counted:
            self._is_counted = True
            assert self._key is not None
            self.runtime.limits.count_expensive(self._key)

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
        stronger = decision.stronger
        is_raised = stronger is not None and (
            stronger.is_first and stronger.candidate.target_id == target.id
        )
        talk.answered(
            target,
            task=decision.task,
            is_whole=entry.result in (Result.ANSWERED, Result.ANSWERED_BY_FALLBACK),
            now=datetime.now(UTC),
            move_id=moving.id
            if moving is not None and moving.to_new and target.id == decision.plan[0]
            else None,
            tokens=sum(used) if None not in used else None,  # type: ignore[arg-type]
            raised_by=stronger.rule_id if stronger is not None and is_raised else None,
            waiting=self._waiting,
        )

    # Hard cases

    def _sign_of_last_answer(self, payload: dict[str, Any]) -> Signal | None:
        """It waits while a tool is at work, except when the call of the tool was wrong."""
        waiting = self._talk.waiting if self._talk is not None else None
        if waiting is None or waiting.kind is SignalKind.FAILED_CHECK:
            return waiting
        if is_new_question(payload.get("messages")):
            return waiting
        self._waiting = waiting
        return None

    def _is_unfamiliar(
        self, book: Book, decision: Decision, payload: dict[str, Any]
    ) -> Signal | None:
        policy, stronger = book.settings.policy, decision.stronger
        if policy is None or stronger is None or stronger.stays or not decision.plan:
            return None
        rule = hard_case_for(policy, decision.task)
        profile = book.targets[decision.plan[0]].familiar
        messages = payload.get("messages")
        if rule is None or not rule.unfamiliar or profile is None or not is_new_question(messages):
            return None
        return unlike_training(profile, last_question(messages))

    def _look_for_additions(self) -> None:
        """Only now, because the caller has the answer already and does not wait for it."""
        hard = self.entry.details.get("hard_case") or {}
        raised = "signal" in hard and not self._sign_is_old
        advice = self._decision.advice if self._decision is not None else None
        if advice is not None and advice.decided:
            # Words can also make a router model choose an expensive model.
            raised = raised or advice.target_id in self.runtime.settings.expensive
        answered = self.entry.result in (Result.ANSWERED, Result.ANSWERED_BY_FALLBACK)
        if self._question is None or self.entry.is_test or not (raised or answered):
            return
        text, task = self._question
        try:
            found = self.runtime.additions.look(
                text,
                agent_id=self.entry.agent_id or "",
                task=task,
                raised=raised,
                expected=self.runtime.settings.expected_passages,
            )
        except Exception as error:
            # Its message could hold text.
            logger.error("A question could not be compared: %s", type(error).__name__)
            return
        if found is not None:
            self.entry.details["repeated_passage"] = found.as_dict()

    def _note_hard_case(
        self, decision: Decision, signal: Signal | None, *, error: GatewayError | None = None
    ) -> None:
        """For the log and for the agent: which sign there was, and what came of it."""
        stronger, marks = decision.stronger, self.reply.marks
        marks.pop(PASSED_UP_HEADER, None)
        marks.pop(NOT_PASSED_UP_HEADER, None)
        if stronger is None or (signal is None and not stronger.stays):
            return
        failure = {}
        if error is not None:
            failure = {"outcome": "failed", "reason_code": error.code, "reason": error.message}
        hard: dict[str, Any] = {
            "rule_id": stronger.rule_id,
            "to_target_id": stronger.candidate.target_id,
        }
        self.entry.details["hard_case"] = hard
        if signal is None or stronger.stays:
            hard |= {"outcome": "stays" if stronger.may_answer else "not_allowed"} | failure
            return
        values = signal.as_dict()
        hard |= {"signal": values.pop("kind"), **values, "outcome": "passed_up"}
        code, reason = stronger.candidate.reason_code, stronger.candidate.reason
        if self._waiting is signal:
            hard["outcome"], code = "next_question", NEXT_QUESTION
        elif error is not None:
            hard |= failure
            code = error.code
        elif not stronger.may_answer:
            hard |= {"outcome": "not_allowed", "reason_code": code, "reason": reason}
        if hard["outcome"] == "passed_up":
            marks[PASSED_UP_HEADER] = signal.kind
        else:
            marks[NOT_PASSED_UP_HEADER] = f"{signal.kind}; reason={code}"

    async def _pass_up(
        self,
        book: Book,
        work: _Work,
        limits: _TimeLimits,
        signal: Signal,
    ) -> bool:
        """Ask the stronger model, while the answer of the first one waits. True: it has
        answered. In any other case the caller gets the first answer, with a mark."""
        entry, target, first_decision = self.entry, self._target, self._decision
        assert self._choose is not None and target is not None and first_decision is not None
        decision = self._choose(signal, entry.input_tokens)
        self._note_hard_case(decision, signal)
        stronger = decision.stronger
        if stronger is None or not stronger.may_answer:
            return False
        names = ("input_tokens", "cached_input_tokens", "output_tokens", "usage_estimated")
        used = {name: getattr(entry, name) for name in names}
        noted, failed = entry.decision, self._failed
        reading = self._talk.reading if self._talk is not None else None
        heard = reading.kept() if reading is not None else None
        copied = self._copy[1].answer if self._copy is not None else None

        to = book.targets[stronger.candidate.target_id]
        entry.details["hard_case"]["first"] = {
            "target_id": target.id,
            "kind": target.kind,
            "line_id": target.line_id,
            "version_id": target.version_id,
            "endpoint_id": target.endpoint_id,
            "total_ms": self.watch.elapsed_ms(),
            **used,
        }
        self._first_target, self._decision = target, decision
        self._note_target(book, decision, to.id, also=True)
        entry.decision = decision.as_dict(book)
        if failed:
            self._note_failures(book, decision, failed, to.id)
        failure = await self._ask_in_time(replace(work, target=to, rule=None, holds=False), limits)
        if failure is None:
            self._waiting = None
            return True

        failed[to.id] = failure
        self._first_target, self._decision, entry.decision = None, first_decision, noted
        self._note_target(book, first_decision, target.id)
        for name, value in used.items():
            setattr(entry, name, value)
        if reading is not None and heard is not None:
            reading.back_to(heard)
        if self._copy is not None and copied is not None:
            self._copy[1].answer = copied
        self._note_hard_case(decision, signal, error=failure.error)
        return False

    async def _ask_in_time(self, work: _Work, limits: _TimeLimits) -> _Failure | None:
        """Within the time that the caller gives for the whole request. Nothing that goes
        wrong here is an error for the caller, as long as no answer has begun."""
        permit = self.runtime.breaker.ask(work.target.id, last=False)
        if permit is None:
            return _Failure(_paused(work.target))
        asked, on_start = self.watch.elapsed_ms(), self.reply.on_start
        try:
            async with asyncio.timeout_at(limits.start) as clock:
                self.reply.on_start = lambda: clock.reschedule(limits.end)
                with self.runtime.answering(work.target):
                    outcome = await self._try(replace(work, permit=permit))
        except TimeoutError:
            if self.reply.started:
                raise
            outcome = _Failure(_out_of_time(limits, {}, started=False), 1)
        except GatewayError as error:
            if self.reply.started:
                raise
            outcome = _Failure(error, 1)
        finally:
            self.reply.on_start = on_start
        if not isinstance(outcome, _Failure):
            return None
        self._note_failed(work.target, outcome, asked)
        return outcome

    def _note_failed_stronger(self, decision: Decision) -> None:
        """The hard case went to the stronger model at once, and now another one answers."""
        stronger = decision.stronger
        if stronger is not None and stronger.is_first:
            failure = self._failed.get(stronger.candidate.target_id)
            if failure is not None:
                self._note_hard_case(decision, self._signal, error=failure.error)

    def _note_failed(self, target: Target, failure: _Failure, asked_ms: float) -> None:
        self.entry.failed_models.append(
            {
                "target_id": target.id,
                "version_id": target.version_id,
                "endpoint_id": target.endpoint_id,
                "error_code": failure.error.code,
                "tries": failure.tries,
                "total_ms": self.watch.elapsed_ms() - asked_ms,
            }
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
            wanted = self.reply.is_complete or (shared and await shared.still_wanted(answer))
            if not answer.done() and not wanted:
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
        rule = None
        if book.settings.policy is not None and self.entry.operation == CHAT:
            rule = hard_case_for(book.settings.policy, decision.task)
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
                        self._note_failed_stronger(decision)
                    looks = rule is not None and rule.to != target_id and rule.to not in failed
                    work = _Work(
                        settings=book.settings,
                        target=target,
                        permit=permit,
                        payload=payload,
                        repeatable=repeatable,
                        latest=limits.start,
                        rule=rule if looks else None,
                        holds=looks and not self.entry.streamed,
                    )
                    asked = self.watch.elapsed_ms()
                    with self.runtime.answering(target):
                        outcome = await self._try(work)
                    if isinstance(outcome, _Failure):
                        failed[target_id] = outcome
                        self._note_failed(target, outcome, asked)
                        continue
                    if outcome.held is not None:
                        clock.reschedule(None)  # From here on, there is an answer.
                        signal = self._look(work, outcome.answer)
                        if signal is None or not await self._pass_up(book, work, limits, signal):
                            await self.reply.answer(outcome.held)
                    by_fallback = target_id != decision.plan[0]
                    self.entry.result = (
                        Result.ANSWERED_BY_FALLBACK if by_fallback else Result.ANSWERED
                    )
                    return
        except TimeoutError:
            raise _out_of_time(limits, failed, started=self.reply.started) from None
        finally:
            self.reply.on_start = None
        self._note_failures(book, decision, failed, None)
        raise _nobody_answered([failure.error for failure in failed.values()])

    def _look(self, work: _Work, answer: Answer) -> Signal | None:
        """Look for a sign of a hard case. It comes back when the stronger model can answer
        this very question. Else it waits for the next one."""
        rule, details, decision = work.rule, self.entry.details, self._decision
        if rule is None or decision is None:
            return None
        if rule.least_confidence is not None:
            confidence = answer.confidence
            details["confidence"] = round(confidence, 4) if confidence is not None else None
        signal = look_at(rule, work.payload, answer)
        if signal is None or decision.stronger is None or "hard_case" in details:
            return None
        may_change = signal.kind is SignalKind.FAILED_CHECK or is_new_question(
            work.payload.get("messages")
        )
        if work.holds and work.repeatable and may_change:
            return signal
        if decision.stronger.may_answer:
            self._waiting = signal
        self._note_hard_case(decision, signal)
        return None

    def _last_words(self, work: _Work, answer: Answer) -> str | None:
        """A stream has sent its headers long ago, so the mark comes at its end."""
        self._look(work, answer)
        mark = self.reply.marks.get(NOT_PASSED_UP_HEADER)
        return f"{NOT_PASSED_UP_HEADER}: {mark}" if self.entry.streamed and mark else None

    async def _try(self, work: _Work) -> _Failure | _Answered:
        """Ask one model, and once more where that makes sense. After a failure that comes
        back, the next model may answer. Any other one is raised."""
        fallback, permit = work.settings.fallback, work.permit
        for tries in itertools.count(1):
            try:
                answered = await self._ask(work)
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
                return answered
        raise AssertionError("unreachable")

    def _hear(self, part: dict[str, Any]) -> None:
        if self._talk is not None and self._talk.reading is not None:
            self._talk.reading.hear(part)

    async def _ask(self, work: _Work) -> _Answered:
        """Ask for the confidence only where a rule needs it. A service that refuses that gets
        the same request without it, and is not asked for it again."""
        if work.rule is None or work.rule.least_confidence is None:
            return await self._ask_once(work)
        if work.payload.get("logprobs") is True:  # The agent wants to see them itself.
            return await self._ask_once(work)
        target, payload = work.target, work.payload
        way = asked_way(target, streamed=self.entry.streamed, has_tools=bool(payload.get("tools")))
        if way in self.runtime.no_confidence:
            return await self._ask_once(work)
        try:
            return await self._ask_once(work, asks_confidence=True)
        except GatewayError as error:
            if self.reply.started or error.code not in REFUSES_CONFIDENCE:
                raise
        answered = await self._ask_once(work)
        self.runtime.no_confidence.add(way)
        return answered

    async def _ask_once(self, work: _Work, *, asks_confidence: bool = False) -> _Answered:
        entry = self.entry
        if self._talk is not None and self._talk.reading is not None:
            self._talk.reading.again()
        # Counts of an answer that broke off are not those of the next one.
        entry.input_tokens = entry.cached_input_tokens = entry.output_tokens = None
        entry.usage_estimated = False
        if self.runtime.waits_for_keys and work.target.secret is not None:
            with self.watch.waiting():
                await self.runtime.wait_for_keys()
        attempt = Attempt(
            settings=work.settings,
            target=work.target,
            key=self.runtime.service_key(work.target),
            client=self.runtime.client_for(work.target),
            payload=work.payload,
            entry=entry,
            reply=self.reply,
            watch=self.watch,
            hear=self._hear,
            looks=work.rule is not None
            or any(one is not None for one in (self._drawn, self._sample, self._copy)),
            asks_confidence=asks_confidence,
            holds=work.holds,
            last_words=lambda answer: self._last_words(work, answer),
        )
        if self._copy is not None:
            self._copy[1].answer = attempt.answer
        began = self.watch.elapsed_ms()
        asked = {"target_id": work.target.id, "span_id": secrets.token_hex(8), "after_ms": began}
        entry.asked.append(asked)
        try:
            held = await attempt.run()
            self._answered = attempt.answer
            return _Answered(held, attempt.answer)
        except GatewayError as error:
            asked["error_code"] = error.code
            raise
        finally:
            asked["total_ms"] = self.watch.elapsed_ms() - began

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


@dataclass(frozen=True, slots=True, kw_only=True)
class _Work:
    """One model, and what there is to ask it."""

    settings: Settings
    target: Target
    permit: Permit
    payload: dict[str, Any]
    repeatable: bool
    """The request may go out again after a model could have worked on it."""
    latest: float
    rule: HardCase | None = None
    """Look at the answer for signs of a hard case."""
    holds: bool = False
    """The answer waits here until somebody has looked at it."""


@dataclass(frozen=True, slots=True)
class _Answered:
    held: bytes | None
    """The whole answer, when the caller has not got it yet."""
    answer: Answer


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
