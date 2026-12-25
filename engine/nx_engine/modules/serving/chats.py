"""The test chat: a tuned version beside its base model, on this computer (DSK-9).

A chat lives in memory only. Its questions and answers are never written to the disk, unless
the person saves one as a test case or as a training example.

Every question goes through the `llm` module, with its licence gate and its cost record. This
file only sees to it that the two models are in memory, and that they leave it again.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Protocol

from nx_engine.contracts import catalogue as models
from nx_engine.contracts import llm as calls
from nx_engine.contracts.catalogue import Catalogue
from nx_engine.contracts.compute import Compute, ComputeError
from nx_engine.contracts.datasets import (
    Datasets,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    TeacherRecord,
)
from nx_engine.contracts.llm import CallContext, CallRefusedError, CancelToken, Llm, ResultStatus
from nx_engine.contracts.registry import Registry, RegistryError
from nx_engine.contracts.security import Security
from nx_engine.contracts.serving import (
    Endpoint,
    EndpointNotFoundError,
    EndpointState,
    LicenceRefusedError,
    ModelNotFoundError,
    ModelRef,
    NotEnoughMemoryError,
    Purpose,
    ServingError,
    StartFailedError,
)
from nx_engine.core.errors import AppError
from nx_engine.core.ids import new_id

log = logging.getLogger(__name__)

AWAY_SECONDS = 300.0
"""A chat whose window has not asked for news for so long is closed (proposed). A window in the
background may ask only once a minute."""
MOST_TURNS = 50
"""Questions in one chat (proposed). The context of the model is full long before."""
JOIN_SECONDS = 10.0
_LOOK_EVERY = 0.1


class Side(StrEnum):
    TUNED = "tuned"
    BASE = "base"

    @property
    def other(self) -> Side:
        return Side.BASE if self is Side.TUNED else Side.TUNED


class AnswerState(StrEnum):
    WAITING = "waiting"
    """For its model to load, or for the other answer to end."""
    WRITING = "writing"
    COMPLETE = "complete"
    CUT = "cut"
    """The length limit was reached."""
    STOPPED = "stopped"
    """By the person."""
    FAILED = "failed"


class ChatNotFoundError(ServingError):
    code = "serving.chat_not_found"
    status = 404
    next_step = "Start a new chat."


class ChatBusyError(ServingError):
    code = "serving.chat_busy"
    next_step = "Wait until both answers have ended, or stop them."


class ExampleNotValidError(ServingError):
    code = "serving.example_not_valid"
    status = 422


@dataclass(slots=True, kw_only=True)
class Answer:
    state: AnswerState = AnswerState.WAITING
    text: str = ""
    step: str | None = None
    """What it is waiting for."""
    reason: str | None = None
    next_step: str | None = None
    first_word_ms: float | None = None
    duration_ms: float | None = None
    output_tokens: int | None = None
    provenance: calls.Provenance | None = None

    @property
    def is_open(self) -> bool:
        return self.state in (AnswerState.WAITING, AnswerState.WRITING)


@dataclass(frozen=True, slots=True, kw_only=True)
class Settings:
    """The same for both models, or the comparison would say nothing."""

    instruction: str | None = None
    """The system prompt."""
    longest_answer: int = 512
    """In tokens."""
    temperature: float = 0.0


@dataclass(slots=True, kw_only=True)
class Turn:
    question: str
    settings: Settings
    answers: dict[Side, Answer] = field(
        default_factory=lambda: {side: Answer() for side in Side},
    )


@dataclass(slots=True, kw_only=True, eq=False)
class Chat:
    id: str
    version_id: str
    version_name: str
    line_id: str
    project_id: str
    base_model_id: str
    base_model_name: str
    refs: dict[Side, ModelRef]
    endpoints: dict[Side, str] = field(default_factory=dict)
    problems: dict[Side, ServingError] = field(default_factory=dict)
    """Why a model could not even begin to load."""
    one_by_one: bool = False
    """Both models do not fit into memory. Each is loaded when it is its turn."""
    asking: set[Side] = field(default_factory=set)
    turns: list[Turn] = field(default_factory=list)
    cancel: CancelToken = field(default_factory=CancelToken)
    worker: threading.Thread | None = None
    is_closed: bool = False
    last_seen: float = field(default_factory=time.monotonic)

    @property
    def is_writing(self) -> bool:
        return bool(self.turns) and any(a.is_open for a in self.turns[-1].answers.values())


class Servers(Protocol):
    """The part of `ServingService` that a chat needs."""

    def start(self, model_ref: ModelRef, purpose: Purpose) -> Endpoint: ...
    def get(self, endpoint_id: str) -> Endpoint: ...
    def stop(self, endpoint_id: str) -> Endpoint: ...


class _Stopped(Exception):
    """The person does not want this answer any more."""


class Chats:
    def __init__(
        self,
        servers: Servers,
        *,
        llm: Callable[[], Llm],
        versions: Callable[[], Registry],
        catalogue: Callable[[], Catalogue],
        compute: Callable[[], Compute],
        datasets: Callable[[], Datasets],
        security: Callable[[], Security],
        away_seconds: float = AWAY_SECONDS,
    ) -> None:
        self._servers = servers
        self._llm = llm
        self._versions = versions
        self._catalogue = catalogue
        self._compute = compute
        self._datasets = datasets
        self._security = security
        self._away = away_seconds
        self._chats: dict[str, Chat] = {}
        self._lock = threading.Condition()
        """Guards the chats and what is in them. Nothing slow happens while it is held."""
        self._moving = threading.Lock()
        """Held while models are started and stopped, so that chats do not cross."""
        self._watcher: threading.Thread | None = None

    # --- open, look, close ---

    def open(self, version_id: str) -> str:
        """Begin to load the version and its base model. Returns the ID of the chat."""
        try:
            version = self._versions().get(version_id)
        except RegistryError as error:
            raise ModelNotFoundError(error.detail, next_step=error.next_step) from None
        chat = Chat(
            id=new_id(),
            version_id=version.id,
            version_name=version.name,
            line_id=version.line_id,
            project_id=version.project_id,
            base_model_id=version.base.model_id,
            base_model_name=version.base.name,
            refs={
                Side.TUNED: ModelRef.version(version.id),
                Side.BASE: ModelRef.base(version.base.model_id),
            },
        )
        # From here on, closing another chat leaves the servers of this one alone.
        with self._lock:
            self._chats[chat.id] = chat
            if self._watcher is None:
                self._watcher = threading.Thread(target=self._watch, name="chats", daemon=True)
                self._watcher.start()
        try:
            # The tuned version first. The base model then joins its server, if they share one.
            self._load(chat, Side.TUNED)
            self._load_both(chat)
        except Exception:
            self.close(chat.id)
            raise
        return chat.id

    def read[T](self, chat_id: str, make: Callable[[Chat], T]) -> T:
        """What `make` takes from the chat, at one moment. It also says that somebody is there."""
        with self._lock:
            chat = self._find(chat_id)
            chat.last_seen = time.monotonic()
            return make(chat)

    def server(self, chat: Chat, side: Side) -> Endpoint | None:
        found = chat.endpoints.get(side)
        try:
            return self._servers.get(found) if found else None
        except EndpointNotFoundError:
            return None  # It was stopped long ago.

    def is_training(self) -> bool:
        """A training run needs the same memory as this chat."""
        try:
            return self._compute().run_at_work() is not None
        except (ComputeError, AppError):
            return False

    def close(self, chat_id: str) -> None:
        """Stop its answers and free its memory. Closing twice does nothing."""
        with self._lock:
            chat = self._chats.pop(chat_id, None)
            if chat is None:
                return
            chat.is_closed = True
        chat.cancel.cancel()
        if chat.worker:
            chat.worker.join(JOIN_SECONDS)
        with self._moving:
            for endpoint_id in set(chat.endpoints.values()):
                if not self._used_by_others(chat, endpoint_id):
                    self._servers.stop(endpoint_id)

    def end(self) -> None:
        """The app is closing. The controller ends the servers."""
        with self._lock:
            chats, self._chats = list(self._chats.values()), {}
            self._lock.notify_all()
        for chat in chats:
            chat.cancel.cancel()

    def _find(self, chat_id: str) -> Chat:
        try:
            return self._chats[chat_id]
        except KeyError:
            raise ChatNotFoundError("This chat is closed, and its memory is free again.") from None

    def _watch(self) -> None:
        """Closes the chats of windows that went away without a word."""
        while True:
            with self._lock:
                if not self._chats:
                    self._watcher = None
                    return
                self._lock.wait(min(self._away / 4, 5))
                limit = time.monotonic() - self._away
                gone = [chat.id for chat in self._chats.values() if chat.last_seen < limit]
            for chat_id in gone:
                try:
                    self.close(chat_id)
                except Exception:
                    log.exception("A chat could not be closed.")

    # --- questions ---

    def ask(self, chat_id: str, question: str, settings: Settings) -> None:
        """Both models get the same question with the same settings. Returns at once."""
        with self._lock:
            chat = self._find(chat_id)
            if chat.is_writing:
                raise ChatBusyError("The models are still answering the last question.")
            if len(chat.turns) >= MOST_TURNS:
                raise ChatBusyError(
                    f"This chat has {MOST_TURNS} questions, which is the limit.",
                    next_step="Start a new chat.",
                )
            turn = Turn(question=question, settings=settings)
            chat.turns.append(turn)
            chat.cancel = CancelToken()
            chat.worker = threading.Thread(
                target=self._answer_both, args=(chat, turn, chat.cancel), name="chat", daemon=True
            )
            chat.worker.start()

    def stop_answers(self, chat_id: str) -> None:
        """What was written so far stays."""
        with self._lock:
            chat = self._find(chat_id)
        chat.cancel.cancel()

    def _answer_both(self, chat: Chat, turn: Turn, cancel: CancelToken) -> None:
        try:
            order = self._load_both(chat)
            if chat.one_by_one:
                for side in order:
                    self._answer(chat, turn, side, cancel)
                return
            threads = [
                threading.Thread(
                    target=self._answer, args=(chat, turn, side, cancel), name="chat", daemon=True
                )
                for side in order
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        except Exception:
            log.exception("A question of the test chat broke off.")
        finally:
            for answer in turn.answers.values():
                if answer.is_open:
                    self._end(answer, AnswerState.FAILED, ServingError("Something went wrong."))

    def _answer(self, chat: Chat, turn: Turn, side: Side, cancel: CancelToken) -> None:
        answer = turn.answers[side]
        try:
            if cancel.cancelled:
                raise _Stopped
            if (problem := chat.problems.get(side)) is not None:
                raise problem
            endpoint_id = self._load(chat, side, may_swap=chat.one_by_one)
            self._wait(endpoint_id, answer, cancel)
            self._write(chat, turn, side, answer, cancel)
        except _Stopped:
            self._end(answer, AnswerState.STOPPED)
        except (ServingError, CallRefusedError, AppError) as error:
            self._end(answer, AnswerState.FAILED, error)
        except Exception:
            log.exception("An answer of the test chat broke off.")
            self._end(answer, AnswerState.FAILED, ServingError("Something went wrong."))

    def _wait(self, endpoint_id: str, answer: Answer, cancel: CancelToken) -> None:
        while True:
            endpoint = self._servers.get(endpoint_id)
            if endpoint.state is EndpointState.READY:
                answer.step = None
                return
            if endpoint.state is not EndpointState.STARTING:
                raise StartFailedError(
                    endpoint.reason or "The model server was stopped.",
                    next_step=endpoint.next_step,
                )
            answer.step = endpoint.step
            if cancel.wait(_LOOK_EVERY):
                raise _Stopped

    def _write(
        self, chat: Chat, turn: Turn, side: Side, answer: Answer, cancel: CancelToken
    ) -> None:
        request = calls.GenerateRequest(
            model_id=chat.base_model_id,
            version_id=chat.version_id if side is Side.TUNED else None,
            messages=self._messages(chat, turn, side),
            context=CallContext(project_id=chat.project_id, line_id=chat.line_id),
            max_output_tokens=turn.settings.longest_answer,
            temperature=turn.settings.temperature,
            use_cache=False,  # A person who asks again wants a new answer.
            local_only=True,
        )
        with self._lock:
            chat.asking.add(side)
        started = time.monotonic()
        try:
            for piece in self._llm().stream(request, models.Purpose.BASE, cancel=cancel):
                with self._lock:
                    if piece.text:
                        if answer.first_word_ms is None:
                            answer.first_word_ms = (time.monotonic() - started) * 1000
                        answer.state = AnswerState.WRITING
                        answer.text += piece.text
                    if piece.result is not None:
                        self._take(answer, piece.result)
        finally:
            with self._lock:
                chat.asking.discard(side)

    def _take(self, answer: Answer, result: calls.GenerateResult) -> None:
        answer.text = result.text or answer.text
        answer.duration_ms = result.duration_ms
        answer.output_tokens = result.usage.output_tokens or None
        answer.provenance = result.provenance
        match result.status:
            case ResultStatus.COMPLETE:
                answer.state = AnswerState.COMPLETE
            case ResultStatus.CUT:
                answer.state = AnswerState.CUT
                answer.reason = "The answer reached the length limit."
            case ResultStatus.EMPTY:
                answer.state = AnswerState.COMPLETE
                answer.reason = "The model answered without any text."
            case ResultStatus.CANCELLED:
                answer.state = AnswerState.STOPPED
            case _:
                answer.state = AnswerState.FAILED
                error = result.error
                answer.reason = error.detail if error else "The model did not answer."
                answer.next_step = error.next_step if error else "Ask again."

    def _end(
        self,
        answer: Answer,
        state: AnswerState,
        error: ServingError | CallRefusedError | AppError | None = None,
    ) -> None:
        with self._lock:
            answer.state, answer.step = state, None
            if error is not None:
                answer.reason, answer.next_step = error.detail, error.next_step

    def _messages(self, chat: Chat, turn: Turn, side: Side) -> tuple[calls.Message, ...]:
        """Each model sees its own earlier answers. A question without an answer is left out."""
        found: list[calls.Message] = []
        if turn.settings.instruction:
            found.append(calls.Message(role="system", content=turn.settings.instruction))
        for earlier in chat.turns:
            if earlier is turn:
                break
            if text := earlier.answers[side].text:
                found.append(calls.Message(role="user", content=earlier.question))
                found.append(calls.Message(role="assistant", content=text))
        found.append(calls.Message(role="user", content=turn.question))
        return tuple(found)

    def server_for(self, ref: ModelRef) -> str | None:
        """The server of a chat that asks this model now. `llm` starts what it asks, and this
        leads it to the server that is there, so that nothing stays when the chat closes."""
        with self._lock:
            for chat in self._chats.values():
                for side in chat.asking:
                    if chat.refs[side] == ref:
                        return chat.endpoints.get(side)
        return None

    # --- models ---

    def _load_both(self, chat: Chat) -> list[Side]:
        """Try to have both in memory. Returns the sides, first the one that is loaded."""
        order = sorted(Side, key=lambda side: (not self._is_loaded(chat, side), side.value))
        if not self._is_loaded(chat, order[0]):
            order = [Side.TUNED, Side.BASE]
        chat.problems.clear()
        chat.one_by_one = False
        for side in order:
            try:
                self._load(chat, side)
            except ServingError as error:
                if isinstance(error, NotEnoughMemoryError) and self._is_loaded(chat, side.other):
                    chat.one_by_one = True
                else:
                    chat.problems[side] = error
        return order

    def _load(self, chat: Chat, side: Side, *, may_swap: bool = False) -> str:
        """Starts the model when it does not run. This also brings back one that was stopped
        because nobody used it. With `may_swap`, the other model makes room."""
        ref = chat.refs[side]
        with self._moving:
            try:
                endpoint = self._servers.start(ref, Purpose.TEST_CHAT)
            except NotEnoughMemoryError:
                other = chat.endpoints.get(side.other)
                if not may_swap or other is None or self._used_by_others(chat, other):
                    raise
                self._servers.stop(other)
                endpoint = self._servers.start(ref, Purpose.TEST_CHAT)
            chat.endpoints[side] = endpoint.id
            if chat.is_closed and not self._used_by_others(chat, endpoint.id):
                self._servers.stop(endpoint.id)
                raise _Stopped
            return endpoint.id

    def _is_loaded(self, chat: Chat, side: Side) -> bool:
        found = self.server(chat, side)
        return found is not None and found.state in (EndpointState.STARTING, EndpointState.READY)

    def _used_by_others(self, chat: Chat, endpoint_id: str) -> bool:
        with self._lock:
            return any(
                endpoint_id in other.endpoints.values()
                for other in self._chats.values()
                if other is not chat
            )

    # --- save ---

    def save_example(
        self, chat_id: str, number: int, *, dataset_version_id: str, answer: str, side: Side | None
    ) -> None:
        """Add a question with a good answer to a draft of a dataset. `side` says whose answer
        it is, also when the person has corrected it. None means that the person wrote it."""
        with self._lock:
            chat = self._find(chat_id)
            if not 0 <= number < len(chat.turns):
                raise ExampleNotValidError(
                    "This question is not in the chat.", next_step="Load the chat again."
                )
            turn = chat.turns[number]
            given = replace(turn.answers[side]) if side else None
            asked = self._messages(chat, turn, side or Side.TUNED)
        if not answer.strip():
            raise ExampleNotValidError(
                "A training example needs an answer.", next_step="Write the answer."
            )
        datasets = self._datasets()
        if datasets.get_version(dataset_version_id).project_id != chat.project_id:
            raise ExampleNotValidError(
                "This dataset belongs to another project.",
                next_step="Choose a dataset of the project of this version.",
            )
        teacher = None
        if side is not None and given is not None:
            teacher = self._teacher(chat, side, given)
        is_own = given is None or answer.strip() != given.text.strip()
        security = self._security()
        row = NewRow(
            kind=RowKind.CHAT,
            messages=(
                # A model learns only from the last answer. The earlier ones are context.
                *(
                    Message(role=m.role, content=m.content, learn=m.role != "assistant")
                    for m in asked
                ),
                Message(role="assistant", content=answer),
            ),
            origin=RowOrigin.TEACHER if teacher else RowOrigin.PERSON,
            teacher=teacher,
            written_by=security.identity.current().name if is_own else None,
        )
        datasets.add_rows(dataset_version_id, [row])
        security.audit.record(
            "serving.example_saved",
            "dataset_version",
            dataset_version_id,
            {"version_id": chat.version_id, "written_by_a_model": teacher is not None},
            project_id=chat.project_id,
        )

    def _teacher(self, chat: Chat, side: Side, given: Answer) -> TeacherRecord:
        """Training on the answer of a model is another use of it, so the gate is asked again."""
        source = given.provenance
        if source is None or not given.text:
            raise ExampleNotValidError(
                "This model gave no answer.", next_step="Write the answer yourself."
            )
        decision = self._catalogue().licence_check(
            chat.refs[side].id,
            models.Purpose.TEACHER,
            project_id=chat.project_id,
            line_id=chat.line_id,
        )
        if not decision.allowed:
            raise LicenceRefusedError(
                decision.reason, next_step=f"{decision.next_step} Or write the answer yourself."
            )
        return TeacherRecord(
            model_id=source.model_id,
            provider=source.provider,
            terms_version=decision.terms_version,
            terms_name=decision.terms_name,
            prompt_version=None,
            model_version=source.model_version,
            approver=decision.approved_by,
            approval_id=decision.approval_id,
        )
