"""Routes of the test chat. The app adds `/api/v1/serving` in front of each path."""

from __future__ import annotations

from typing import Annotated, Self

from fastapi import APIRouter, Path
from pydantic import Field

from nx_engine.contracts.serving import EndpointState
from nx_engine.core.types import ContractModel, Id
from nx_engine.modules.serving.chats import (
    MOST_TURNS,
    Answer,
    AnswerState,
    Chat,
    Chats,
    Settings,
    Side,
    Turn,
)
from nx_engine.modules.serving.service import service

router = APIRouter()

MAX_TEXT = 200_000


class ChatModel(ContractModel):
    """One of the two models of a chat, and how far it is."""

    name: str
    state: EndpointState
    step: str | None = None
    precision: str | None = None
    reason: str | None = None
    next_step: str | None = None


class ChatAnswer(ContractModel):
    state: AnswerState
    text: str
    step: str | None = Field(None, description="What it is waiting for.")
    reason: str | None = None
    next_step: str | None = None
    first_word_ms: float | None = None
    duration_ms: float | None = None
    output_tokens: int | None = None

    @classmethod
    def of(cls, answer: Answer) -> Self:
        return cls(
            state=answer.state,
            text=answer.text,
            step=answer.step,
            reason=answer.reason,
            next_step=answer.next_step,
            first_word_ms=answer.first_word_ms,
            duration_ms=answer.duration_ms,
            output_tokens=answer.output_tokens,
        )


class ChatTurn(ContractModel):
    question: str
    instruction: str | None = None
    tuned: ChatAnswer
    base: ChatAnswer

    @classmethod
    def of(cls, turn: Turn) -> Self:
        return cls(
            question=turn.question,
            instruction=turn.settings.instruction,
            tuned=ChatAnswer.of(turn.answers[Side.TUNED]),
            base=ChatAnswer.of(turn.answers[Side.BASE]),
        )


class TestChat(ContractModel):
    """A tuned version beside its base model. It is a test, and never a release (DSK-9)."""

    id: Id
    version_id: str
    line_id: str
    project_id: str
    tuned: ChatModel
    base: ChatModel
    one_by_one: bool = Field(
        description="Both models do not fit into memory, so they answer one after the other."
    )
    is_training: bool = Field(description="A training run uses the same memory now.")
    is_writing: bool
    turns: list[ChatTurn]


class NewTestChat(ContractModel):
    version_id: str = Field(max_length=100)


class NewQuestion(ContractModel):
    """The settings are the same for both models."""

    question: str = Field(min_length=1, max_length=MAX_TEXT)
    instruction: str | None = Field(
        None, max_length=MAX_TEXT, description="The system prompt, if there is one."
    )
    longest_answer: int = Field(512, ge=1, le=4096, description="In tokens.")
    temperature: float = Field(0.0, ge=0, le=2)


class NewExample(ContractModel):
    dataset_version_id: str = Field(max_length=100, description="A draft.")
    answer: str = Field(min_length=1, max_length=MAX_TEXT)
    source: Side | None = Field(
        None, description="Whose answer it is, also when it was corrected. Empty: your own."
    )


Number = Annotated[int, Path(ge=0, lt=MOST_TURNS)]


def _model(chats: Chats, chat: Chat, side: Side) -> ChatModel:
    name = chat.version_name if side is Side.TUNED else chat.base_model_name
    if (problem := chat.problems.get(side)) is not None:
        return ChatModel(
            name=name,
            state=EndpointState.FAILED,
            reason=problem.detail,
            next_step=problem.next_step,
        )
    server = chats.server(chat, side)
    if server is None:
        return ChatModel(name=name, state=EndpointState.STOPPED)
    return ChatModel(
        name=name,
        state=server.state,
        step=server.step,
        precision=server.precision,
        reason=server.reason,
        next_step=server.next_step,
    )


def _show(chat_id: str) -> TestChat:
    chats = service().chats
    is_training = chats.is_training()
    return chats.read(
        chat_id,
        lambda chat: TestChat(
            id=chat.id,
            version_id=chat.version_id,
            line_id=chat.line_id,
            project_id=chat.project_id,
            tuned=_model(chats, chat, Side.TUNED),
            base=_model(chats, chat, Side.BASE),
            one_by_one=chat.one_by_one,
            is_training=is_training,
            is_writing=chat.is_writing,
            turns=[ChatTurn.of(turn) for turn in chat.turns],
        ),
    )


@router.post("/chats", status_code=201, openapi_extra={"x-audit": ["serving.model_started"]})
def open_chat(body: NewTestChat) -> TestChat:
    """Load a tuned version and its base model for a test. It returns at once, and the models
    load in the background."""
    return _show(service().chats.open(body.version_id))


@router.get("/chats/{chat_id}")
def get_chat(chat_id: Id) -> TestChat:
    """Return a chat with everything that was written so far. Ask again while it changes. A chat
    that nobody asks for is closed after five minutes."""
    return _show(chat_id)


@router.post(
    "/chats/{chat_id}/questions",
    status_code=202,
    openapi_extra={"x-audit": "Changes nothing. The model client notes both calls."},
)
def ask_both(chat_id: Id, body: NewQuestion) -> TestChat:
    """Ask both models the same question."""
    settings = Settings(
        instruction=(body.instruction or "").strip() or None,
        longest_answer=body.longest_answer,
        temperature=body.temperature,
    )
    service().chats.ask(chat_id, body.question, settings)
    return _show(chat_id)


@router.post(
    "/chats/{chat_id}/stop",
    openapi_extra={"x-audit": "Changes nothing: two answers end earlier."},
)
def stop_answers(chat_id: Id) -> TestChat:
    """Stop both answers. What was written so far stays."""
    service().chats.stop_answers(chat_id)
    return _show(chat_id)


@router.post(
    "/chats/{chat_id}/turns/{number}/example",
    status_code=204,
    openapi_extra={"x-audit": ["serving.example_saved"]},
)
def save_example(chat_id: Id, number: Number, body: NewExample) -> None:
    """Add a question and a good answer to a draft of a dataset."""
    service().chats.save_example(
        chat_id,
        number,
        dataset_version_id=body.dataset_version_id,
        answer=body.answer,
        side=body.source,
    )


@router.delete(
    "/chats/{chat_id}", status_code=204, openapi_extra={"x-audit": ["serving.model_stopped"]}
)
def close_chat(chat_id: Id) -> None:
    """Close a chat and free its memory."""
    service().chats.close(chat_id)
