"""Turns rows into tokens, and decides which tokens count in the loss.

Only the tokens of the answers count, together with the token that ends each answer, so that
the model learns to stop. The base model's own chat template lays out the conversation.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nx_engine.contracts.training import DroppedRow, RowsFile, file_digest

from nx_trainer.failures import WorkerFailure

IGNORED = -100
"""The label that PyTorch and MLX leave out of the loss."""

SHOWN_DROPPED_ROWS = 50


@dataclass(frozen=True, slots=True)
class ChatRow:
    row_id: str
    input_ids: list[int]
    labels: list[int]
    """The same tokens, with IGNORED where a token does not count."""

    @property
    def answer_tokens(self) -> int:
        return sum(label != IGNORED for label in self.labels)


@dataclass(frozen=True, slots=True)
class PreferenceRow:
    row_id: str
    prompt_ids: list[int]
    chosen_ids: list[int]
    rejected_ids: list[int]


@dataclass(frozen=True, slots=True)
class RatedRow:
    """One answer that is good or bad, without the other one."""

    row_id: str
    prompt_ids: list[int]
    answer_ids: list[int]
    good: bool


@dataclass(frozen=True, slots=True)
class QuestionRow:
    """Reinforcement tuning: a question that the model answers itself. The graders compare each
    answer with the answer of the dataset row."""

    row_id: str
    prompt_ids: list[int]
    prompt: str
    """The conversation up to the answer, as the chat template writes it."""
    question: str
    """The last message of the user, for the graders."""
    reference: str
    messages: tuple[dict[str, Any], ...] = ()
    """Tool-using agents: the conversation up to the first answer, for TRL and the tools."""


@dataclass(frozen=True, slots=True)
class PromptRow:
    """A question. The model writes the answer itself."""

    row_id: str
    prompt_ids: list[int]


type Rows = (
    list[ChatRow] | list[PreferenceRow] | list[RatedRow] | list[QuestionRow] | list[PromptRow]
)


@dataclass(slots=True)
class RowReport:
    """What the `rows` event says."""

    cut_rows: int = 0
    dropped_rows: int = 0
    dropped: list[DroppedRow] = field(default_factory=list)
    longest_tokens: int = 0
    total_tokens: int = 0
    answer_tokens: int = 0
    split_rows: int = 0
    """Texts that were longer than one row may be, and became several."""

    def drop(self, row_id: str, reason: str) -> None:
        self.dropped_rows += 1
        if len(self.dropped) < SHOWN_DROPPED_ROWS:
            self.dropped.append(DroppedRow(row_id=row_id, reason=reason))


def read_rows(folder: Path, file: RowsFile) -> Iterator[dict[str, Any]]:
    """The rows of one file, after a check that it is the file the engine wrote."""
    path = folder / file.path
    if not path.is_file() or file_digest(path) != file.sha256:
        raise WorkerFailure(
            "rows_changed",
            f"The file {file.path} is missing or was changed after the run was prepared.",
            "Start the run again, so that the rows are written again from the dataset.",
        )
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            yield json.loads(line)


def clean_messages(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Give tool calls their arguments as an object. Templates turn them into JSON, so text
    that is JSON already would be quoted twice."""
    out = []
    for message in messages:
        message = dict(message)
        message.pop("learn", None)
        if message.get("content") is None:
            message["content"] = ""
        if message.get("tool_calls"):
            calls = []
            for call in message["tool_calls"]:
                call = {**call, "function": dict(call["function"])}
                arguments = call["function"].get("arguments")
                if isinstance(arguments, str):
                    try:
                        parsed = json.loads(arguments)
                    except ValueError:
                        parsed = None
                    if isinstance(parsed, dict):
                        call["function"]["arguments"] = parsed
                calls.append(call)
            message["tool_calls"] = calls
        out.append(message)
    return out


class CannotEncode(ValueError):
    """This one row cannot be used. The message says why."""


class ChatEncoder:
    """Applies the chat template and finds the answers in the result.

    `training_template` is a version of the model's own template that marks the answers. It is
    used only when it gives exactly the same tokens as the model's own template. Without one,
    the answers are found by comparing the text with and without each answer.
    """

    def __init__(self, tokenizer: Any, training_template: str | None = None) -> None:
        self.tokenizer = tokenizer
        self.training_template = training_template
        self.only_last_answer = 0
        """Conversations in which only the last answer could be found, and so only it counts."""
        if not getattr(tokenizer, "chat_template", None):
            raise WorkerFailure(
                "no_chat_template",
                "The base model has no chat template, so its way to write a conversation is "
                "unknown.",
                "Choose the instruction-tuned version of this model, or import it again with "
                "its chat template.",
            )

    def _text(
        self, messages: list[dict[str, Any]], tools: Any, *, open_answer: bool = False
    ) -> str:
        try:
            text = self.tokenizer.apply_chat_template(
                messages, tools=tools or None, tokenize=False, add_generation_prompt=open_answer
            )
        except Exception as error:
            # Templates refuse a conversation by raising, for example two questions in a row.
            raise CannotEncode(
                "The chat template of this model does not accept the conversation: "
                f"{str(error)[:150]}"
            ) from None
        return str(text)

    def encode(
        self, messages: Sequence[Mapping[str, Any]], tools: Any
    ) -> tuple[list[int], list[int]]:
        """The tokens and their labels."""
        chat = clean_messages(messages)
        if not any(message["role"] == "assistant" for message in chat):
            raise CannotEncode("The conversation has no answer to learn from.")
        # The model reads such an answer and does not learn from it.
        context = {i for i, message in enumerate(messages) if message.get("learn") is False}
        text = self._text(chat, tools)
        # The marks do not say which answer is which.
        marked = None if context else self._encode_marked(chat, tools, text)
        if marked is not None:
            return marked
        return self._encode_spans(text, self._answer_spans(chat, tools, text, context))

    def question(self, messages: Sequence[Mapping[str, Any]], tools: Any) -> list[int]:
        """The tokens of a conversation up to the place where the next answer begins."""
        return self._ids(self._text(clean_messages(messages), tools, open_answer=True))

    def _encode_marked(
        self, chat: list[dict[str, Any]], tools: Any, text: str
    ) -> tuple[list[int], list[int]] | None:
        if self.training_template is None:
            return None
        try:
            out = self.tokenizer.apply_chat_template(
                chat,
                tools=tools or None,
                chat_template=self.training_template,
                tokenize=True,
                return_dict=True,
                return_assistant_tokens_mask=True,
            )
        except Exception:
            return None
        ids = list(out["input_ids"])
        mask = list(out["assistant_masks"])
        if not any(mask) or ids != self._ids(text):
            return None
        return ids, [token if use else IGNORED for token, use in zip(ids, mask, strict=True)]

    def _ids(self, text: str) -> list[int]:
        return list(self.tokenizer(text, add_special_tokens=False)["input_ids"])

    def _answer_spans(
        self, chat: list[dict[str, Any]], tools: Any, text: str, context: Collection[int]
    ) -> list[tuple[int, int]]:
        """Where each answer begins and ends in the text, without those that are only context."""
        spans = []
        found_all = True
        last = max(i for i, message in enumerate(chat) if message["role"] == "assistant")
        for number, message in enumerate(chat):
            if message["role"] != "assistant" or number in context:
                continue
            try:
                before = self._text(chat[:number], tools, open_answer=True)
                until = text if number == len(chat) - 1 else self._text(chat[: number + 1], tools)
            except CannotEncode:
                found_all = False
                continue
            start = _common_length(before, text)
            if text.startswith(until) and (start == len(before) or number == last):
                spans.append((start, len(until.rstrip())))
            else:
                # Some templates write earlier answers in another way than the last one.
                found_all = False
        if not spans:
            raise CannotEncode("The answers cannot be told apart from the rest of the text.")
        if not found_all:
            self.only_last_answer += 1
        return spans

    def _encode_spans(self, text: str, spans: list[tuple[int, int]]) -> tuple[list[int], list[int]]:
        encoded = self.tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)
        ids = list(encoded["input_ids"])
        labels = []
        for token, (begin, end) in zip(ids, encoded["offset_mapping"], strict=True):
            inside = any(start <= begin and end <= stop for start, stop in spans)
            labels.append(token if inside and end > begin else IGNORED)
        return ids, labels


def _common_length(first: str, second: str) -> int:
    length = min(len(first), len(second))
    for position in range(length):
        if first[position] != second[position]:
            return position
    return length


def encode_chat_rows(
    rows: Iterator[dict[str, Any]], encoder: ChatEncoder, max_length: int, report: RowReport
) -> list[ChatRow]:
    """Encode, cut and drop. Everything that is lost goes into the report."""
    out = []
    for row in rows:
        row_id = str(row["row_id"])
        try:
            ids, labels = encoder.encode(row["messages"], row.get("tools"))
        except CannotEncode as error:
            report.drop(row_id, str(error))
            continue
        report.longest_tokens = max(report.longest_tokens, len(ids))
        if len(ids) > max_length:
            ids, labels = ids[:max_length], labels[:max_length]
            # The first label is never predicted, so it cannot be the only one.
            if all(label == IGNORED for label in labels[1:]):
                report.drop(
                    row_id,
                    f"The question alone is longer than {max_length} tokens, so nothing of the "
                    "answer is left.",
                )
                continue
            report.cut_rows += 1
        new = ChatRow(row_id, ids, labels)
        report.total_tokens += len(ids)
        report.answer_tokens += new.answer_tokens
        out.append(new)
    return out


def encode_preference_rows(
    rows: Iterator[dict[str, Any]], encoder: ChatEncoder, max_length: int, report: RowReport
) -> list[PreferenceRow]:
    """Encode both answers after the same prompt."""
    out = []
    for row in rows:
        row_id = str(row["row_id"])
        try:
            sides = []
            for name in ("chosen", "rejected"):
                ids, labels = encoder.encode([*row["prompt"], *row[name]], row.get("tools"))
                # Everything from the first token of the answer on. A prompt can hold earlier
                # answers, so count from the end of the prompt.
                sides.append((ids, _answer_start(encoder, row, ids, labels)))
        except CannotEncode as error:
            report.drop(row_id, str(error))
            continue
        (chosen, chosen_at), (rejected, rejected_at) = sides
        start = min(chosen_at, rejected_at)
        if chosen[:start] != rejected[:start]:
            report.drop(row_id, "The two answers do not follow the same prompt.")
            continue
        longest = max(len(chosen), len(rejected))
        report.longest_tokens = max(report.longest_tokens, longest)
        if start >= max_length:
            report.drop(
                row_id,
                f"The question alone is longer than {max_length} tokens, so nothing of the "
                "answers is left.",
            )
            continue
        if longest > max_length:
            report.cut_rows += 1
        new = PreferenceRow(
            row_id, chosen[:start], chosen[start:max_length], rejected[start:max_length]
        )
        if new.chosen_ids == new.rejected_ids:
            report.drop(row_id, "The two answers are the same after cutting.")
            if longest > max_length:
                report.cut_rows -= 1
            continue
        answers = len(new.chosen_ids) + len(new.rejected_ids)
        report.total_tokens += 2 * len(new.prompt_ids) + answers
        report.answer_tokens += answers
        out.append(new)
    return out


def encode_rated_rows(
    rows: Iterator[dict[str, Any]], encoder: ChatEncoder, max_length: int, report: RowReport
) -> list[RatedRow]:
    """Encode the answer after its prompt."""
    out = []
    for row in rows:
        row_id = str(row["row_id"])
        try:
            ids, labels = encoder.encode([*row["prompt"], *row["answer"]], row.get("tools"))
        except CannotEncode as error:
            report.drop(row_id, str(error))
            continue
        start = _answer_start(encoder, row, ids, labels)
        report.longest_tokens = max(report.longest_tokens, len(ids))
        if start >= max_length:
            report.drop(
                row_id,
                f"The question alone is longer than {max_length} tokens, so nothing of the "
                "answer is left.",
            )
            continue
        report.cut_rows += len(ids) > max_length
        new = RatedRow(row_id, ids[:start], ids[start:max_length], bool(row["good"]))
        report.total_tokens += len(new.prompt_ids) + len(new.answer_ids)
        report.answer_tokens += len(new.answer_ids)
        out.append(new)
    return out


def encode_question_rows(
    rows: Iterator[dict[str, Any]],
    encoder: ChatEncoder,
    max_length: int,
    answer_tokens: int,
    report: RowReport,
    tools: list[dict[str, Any]] | None = None,
) -> list[QuestionRow]:
    """The question of each row, ready for the model to answer. A question is never cut: with
    its longest answer it has to fit into `max_length`.

    With `tools`, a tool-using agent answers: the conversation ends before the first answer of
    the row, because the model makes the calls of the row itself, and the tools of the stage take
    the place of those of the row."""
    out = []
    for row in rows:
        row_id = str(row["row_id"])
        chat = clean_messages(row["prompt"])
        if tools is not None:
            first = next(
                (at for at, message in enumerate(chat) if message["role"] == "assistant"),
                len(chat),
            )
            chat = chat[:first]
        asked = [message for message in chat if message["role"] == "user"]
        if not asked:
            report.drop(row_id, "The conversation has no question.")
            continue
        try:
            prompt = encoder._text(
                chat, row.get("tools") if tools is None else tools, open_answer=True
            )
        except CannotEncode as error:
            report.drop(row_id, str(error))
            continue
        ids = encoder._ids(prompt)
        report.longest_tokens = max(report.longest_tokens, len(ids))
        if len(ids) + answer_tokens > max_length:
            report.drop(
                row_id,
                f"The question is {len(ids)} tokens long. With an answer of up to {answer_tokens} "
                f"tokens it does not fit into the longest row of {max_length} tokens.",
            )
            continue
        content = asked[-1]["content"]
        question = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
        messages = tuple(chat) if tools is not None else ()
        out.append(QuestionRow(row_id, ids, prompt, question, str(row["reference"]), messages))
        report.total_tokens += len(ids)
    return out


def encode_prompt_rows(
    rows: Iterator[dict[str, Any]],
    encoder: ChatEncoder,
    max_length: int,
    longest_answer: int,
    report: RowReport,
) -> list[PromptRow]:
    """Encode each question up to where the answer begins, with room for the answer after it."""
    out = []
    for row in rows:
        row_id = str(row["row_id"])
        try:
            ids = encoder.question(row["prompt"], row.get("tools"))
        except CannotEncode as error:
            report.drop(row_id, str(error))
            continue
        report.longest_tokens = max(report.longest_tokens, len(ids))
        if len(ids) > max_length - longest_answer:
            report.drop(
                row_id,
                f"The question has {len(ids)} tokens. With an answer of up to {longest_answer} it "
                f"is longer than {max_length}.",
            )
            continue
        report.total_tokens += len(ids)
        out.append(PromptRow(row_id, ids))
    return out


def encode_text_rows(
    rows: Iterator[dict[str, Any]], tokenizer: Any, max_length: int, report: RowReport
) -> list[ChatRow]:
    """Plain text without a chat template. Every token counts, and the end token says that a text
    is over. A long text is split into pieces, so that nothing of it is lost."""
    out = []
    for row in rows:
        row_id = str(row["row_id"])
        ids = list(tokenizer(row["text"])["input_ids"])
        if not ids:
            report.drop(row_id, "The text is empty.")
            continue
        if tokenizer.eos_token_id is not None and ids[-1] != tokenizer.eos_token_id:
            ids.append(int(tokenizer.eos_token_id))
        report.longest_tokens = max(report.longest_tokens, len(ids))
        report.split_rows += len(ids) > max_length
        for start in range(0, len(ids), max_length):
            piece = ids[start : start + max_length]
            if len(piece) < 2:
                break  # The first token is never predicted, so one alone teaches nothing.
            out.append(ChatRow(row_id, piece, list(piece)))
            report.total_tokens += len(piece)
            report.answer_tokens += len(piece)
    return out


def _answer_start(
    encoder: ChatEncoder, row: Mapping[str, Any], ids: list[int], labels: list[int]
) -> int:
    earlier = sum(message["role"] == "assistant" for message in row["prompt"])
    if earlier == 0:
        return next(i for i, label in enumerate(labels) if label != IGNORED)
    prompt = encoder._text(clean_messages(row["prompt"]), row.get("tools"), open_answer=True)
    prompt_ids = encoder._ids(prompt)
    start = 0
    while start < min(len(ids), len(prompt_ids)) and ids[start] == prompt_ids[start]:
        start += 1
    return start


def padding_token(tokenizer: Any) -> int:
    """The token that fills short rows of a batch.

    The rule: use the padding token of the model. If it has none, use its end token. That is
    safe, because padding is told apart by its place and not by its value: its label is IGNORED
    and its attention is 0. The end token at the end of an answer still counts.
    """
    for token in (tokenizer.pad_token_id, tokenizer.eos_token_id):
        if token is not None:
            return int(token)
    return 0
