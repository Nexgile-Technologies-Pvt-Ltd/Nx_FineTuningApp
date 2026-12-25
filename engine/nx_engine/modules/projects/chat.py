"""How long a row is for one base model, and where its answer starts (VIS-5).

The model's own chat template lays out the conversation, and its own tokenizer cuts it into
tokens, as in the training worker (`workers/trainer/nx_trainer/rows.py`). The worker cuts a row
that is too long at its end. So two numbers of a row say everything about every limit:

- With a limit below `tokens`, the end of the answer is lost.
- With a limit at or below `answer_at`, the question and its document text alone are too long.
  Nothing of the answer is left, and the worker leaves the row out.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from itertools import batched
from pathlib import Path
from typing import Any

from jinja2 import Template, TemplateError, nodes
from jinja2.ext import Extension, loopcontrols
from jinja2.parser import Parser
from jinja2.sandbox import ImmutableSandboxedEnvironment
from tokenizers import Encoding, Tokenizer

from nx_engine.contracts.datasets import DatasetRow, Message, RowKind
from nx_engine.contracts.projects import ProjectsError
from nx_engine.core.types import utc_now

FILES = ("tokenizer.json", "tokenizer_config.json", "chat_template.jinja")
"""What decides how a row is cut into tokens."""

BATCH = 200


class TokenizerNotUsableError(ProjectsError):
    code = "projects.tokenizer_not_usable"
    status = 409
    next_step = "Choose the instruction-tuned version of this model, or download the model again."


@dataclass(frozen=True, slots=True)
class RowLength:
    """One row in tokens. For a preference row, the longer of its two sides."""

    tokens: int
    answer_at: int
    """How many tokens come before the first answer: the question and its document text."""


@dataclass(frozen=True, slots=True)
class Refused:
    """The chat template does not accept this conversation, so training leaves the row out."""

    reason: str


class ChatTokenizer:
    """The tokenizer and the chat template of a model on this computer."""

    def __init__(self, folder: Path) -> None:
        path = folder / "tokenizer.json"
        if not path.is_file():
            raise TokenizerNotUsableError(
                "The files of this model hold no `tokenizer.json`, so its tokens cannot be counted."
            )
        try:
            self._tokenizer = Tokenizer.from_file(str(path))
            config = _json(folder / "tokenizer_config.json")
        except Exception as error:  # The library raises plain `Exception`.
            raise TokenizerNotUsableError(
                "The tokenizer of this model cannot be read by this version of the app."
            ) from error
        self.is_exact = '"type":"Prepend"' not in self._tokenizer.to_str()
        """False for the tokenizers of the first Llama models. The training library puts them
        together in its own way, and then counts up to 1% fewer tokens."""
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()
        self._templates = _templates(folder, config)
        self._special = _special_tokens(config)

    def measure(
        self, rows: Iterable[DatasetRow]
    ) -> Iterator[tuple[DatasetRow, RowLength | Refused]]:
        """Measure rows in their order."""
        for part in batched(rows, BATCH):
            laid_out = [self._lay_out(row) for row in part]
            texts = [side for one in laid_out if not isinstance(one, Refused) for side in one]
            encoded = iter(
                self._tokenizer.encode_batch([text for text, _ in texts], add_special_tokens=False)
            )
            for row, one in zip(part, laid_out, strict=True):
                if isinstance(one, Refused):
                    yield row, one
                    continue
                sides = [_length(next(encoded), text, start) for text, start in one]
                yield (
                    row,
                    RowLength(
                        tokens=max(side.tokens for side in sides),
                        answer_at=min(side.answer_at for side in sides),
                    ),
                )

    def _lay_out(self, row: DatasetRow) -> list[tuple[str, int]] | Refused:
        """The text of each side, with the place where its first answer starts."""
        prompt = [_message(message) for message in row.messages]
        tools = json.loads(row.tools) if row.tools else None
        try:
            if row.kind is RowKind.PREFERENCE:
                return [
                    self._side([*prompt, *map(_message, side)], tools, len(prompt))
                    for side in (row.chosen, row.rejected)
                ]
            if not any(it["role"] == "assistant" for it in prompt):
                return Refused("The conversation has no answer to learn from.")
            return [self._side(prompt, tools, 0)]
        except TemplateError as error:
            # Templates refuse a conversation by raising, for example two questions in a row.
            return Refused(f"The chat template does not accept it: {str(error)[:150]}")
        except (TypeError, ValueError, LookupError, ArithmeticError):
            return Refused("The chat template does not accept it.")

    def _side(self, chat: Sequence[Mapping[str, Any]], tools: Any, first: int) -> tuple[str, int]:
        """Find the first answer from place `first` on that the training can learn from.

        Some templates write earlier answers in another way than the last one. The training
        cannot find those again in the text, so only the later ones count.
        """
        text = self._render(chat, tools, open_answer=False)
        answers = [at for at in range(first, len(chat)) if chat[at]["role"] == "assistant"]
        for at in answers[:-1]:
            try:
                before = self._render(chat[:at], tools, open_answer=True)
                until = self._render(chat[: at + 1], tools, open_answer=False)
            except TemplateError:
                continue
            if text.startswith(before) and text.startswith(until):
                return text, len(before)
        before = self._render(chat[: answers[-1]], tools, open_answer=True)
        return text, _common_length(before, text)

    def _render(
        self, messages: Sequence[Mapping[str, Any]], tools: Any, *, open_answer: bool
    ) -> str:
        template = self._templates.get("tool_use") if tools else None
        text = (template or self._templates["default"]).render(
            messages=messages,
            tools=tools or None,
            documents=None,
            add_generation_prompt=open_answer,
            **self._special,
        )
        return str(text)


def _length(encoding: Encoding, text: str, start: int) -> RowLength:
    """`start` is the place of the answer in the text."""
    for place in range(start, len(text)):
        token = encoding.char_to_token(place)
        if token is not None:  # Some tokenizers drop spaces.
            chars = encoding.token_to_chars(token)
            return RowLength(len(encoding), token + (chars is not None and chars[0] < start))
    return RowLength(len(encoding), len(encoding))


def _common_length(first: str, second: str) -> int:
    return next(
        (at for at, (one, other) in enumerate(zip(first, second, strict=False)) if one != other),
        min(len(first), len(second)),
    )


def _message(message: Message) -> dict[str, Any]:
    """The shape that chat templates read, as `training` writes it into its files."""
    out: dict[str, Any] = {"role": message.role, "content": message.content or ""}
    if message.name is not None:
        out["name"] = message.name
    if message.tool_calls:
        out["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": _arguments(call.arguments)},
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        out["tool_call_id"] = message.tool_call_id
    return out


def _arguments(text: str) -> Any:
    """As an object. Templates turn it into JSON, so text that is JSON already would be quoted twice."""
    try:
        parsed = json.loads(text)
    except ValueError:
        return text
    return parsed if isinstance(parsed, dict) else text


# --- Chat templates ---------------------------------------------------------------------------------


class _Generation(Extension):
    """`{% generation %}` marks the answers in some templates. It changes nothing in the text."""

    tags = {"generation"}  # noqa: RUF012 - this is how Jinja asks for it

    def parse(self, parser: Parser) -> list[nodes.Node]:
        next(parser.stream)
        return parser.parse_statements(("name:endgeneration",), drop_needle=True)


def _environment() -> ImmutableSandboxedEnvironment:
    """The same surroundings as in `transformers`. The template comes with the model, so it runs in a sandbox."""

    def refuse(message: str) -> None:
        raise TemplateError(message)

    def to_json(value: Any, ensure_ascii: bool = False, **options: Any) -> str:
        return json.dumps(value, ensure_ascii=ensure_ascii, **options)

    environment = ImmutableSandboxedEnvironment(
        trim_blocks=True, lstrip_blocks=True, extensions=[_Generation, loopcontrols]
    )
    environment.filters["tojson"] = to_json
    environment.globals["raise_exception"] = refuse
    environment.globals["strftime_now"] = lambda form: utc_now().astimezone().strftime(form)
    return environment


def _templates(folder: Path, config: Mapping[str, Any]) -> dict[str, Template]:
    file = folder / "chat_template.jinja"
    found = file.read_text("utf-8") if file.is_file() else config.get("chat_template")
    if isinstance(found, list):
        texts = {str(one["name"]): str(one["template"]) for one in found}
    else:
        texts = {"default": found} if isinstance(found, str) else {}
    if "default" not in texts:
        raise TokenizerNotUsableError(
            "This model has no chat template, so its way to write a conversation is unknown."
        )
    environment = _environment()
    try:
        return {name: environment.from_string(text) for name, text in texts.items()}
    except TemplateError as error:
        raise TokenizerNotUsableError("The chat template of this model cannot be read.") from error


def _special_tokens(config: Mapping[str, Any]) -> dict[str, str]:
    """`bos_token` and the like, which templates write into the text."""
    found = {}
    for name, value in config.items():
        text = value.get("content") if isinstance(value, dict) else value
        if name.endswith("_token") and isinstance(text, str):
            found[name] = text
    return found


def _json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    loaded = json.loads(path.read_text("utf-8"))
    return loaded if isinstance(loaded, dict) else {}
