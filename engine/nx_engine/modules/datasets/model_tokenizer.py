"""The tokenizer and the chat template of a model on this computer.

The training worker cuts rows into tokens in `workers/trainer/nx_trainer/rows.py`. It gets a
tokenizer of the `transformers` library, which the engine does not have. `ModelTokenizer` has the
methods that the worker calls and gives the same answers, so the same code runs here. A test
compares both.

How `transformers` 5.27 does it is in `docs/decisions/E11.12.md`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Template, TemplateError, nodes, pass_eval_context
from jinja2.environment import Environment
from jinja2.exceptions import SecurityError
from jinja2.ext import Extension, loopcontrols
from jinja2.parser import Parser
from jinja2.sandbox import ImmutableSandboxedEnvironment
from jinja2.utils import Namespace
from tokenizers import Encoding, Tokenizer

from nx_engine.contracts.datasets import DatasetsError

FILES = ("tokenizer.json", "tokenizer_config.json", "chat_template.jinja")
"""What decides how a row is cut into tokens."""

_NAMED = (
    "bos_token",
    "eos_token",
    "unk_token",
    "sep_token",
    "pad_token",
    "cls_token",
    "mask_token",
)
_REASONING = ("reasoning_content", "thinking", "reasoning")

type Span = tuple[int, int]


class TokenizerNotUsableError(DatasetsError):
    code = "datasets.tokenizer_not_usable"
    status = 409

    def __init__(self, detail: str) -> None:
        super().__init__(detail, next_step="Download the model again, or choose another one.")


class ModelTokenizer:
    """The methods of a `transformers` tokenizer that the training worker calls."""

    def __init__(self, folder: Path) -> None:
        path = folder / "tokenizer.json"
        if not path.is_file():
            raise TokenizerNotUsableError(
                "The files of this model hold no `tokenizer.json`, so its tokens cannot be shown."
            )
        try:
            self._tokenizer = Tokenizer.from_file(str(path))
            config = _json(folder / "tokenizer_config.json")
        except Exception as error:  # The library raises plain `Exception`.
            raise TokenizerNotUsableError(
                "The tokenizer of this model cannot be read by this version of the app."
            ) from error
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()
        self.is_exact = '"type":"Prepend"' not in self._tokenizer.to_str()
        """False for the tokenizers of the first Llama models. The training library puts them
        together in its own way, and then counts up to 1% fewer tokens."""
        self._special = _special_tokens(config)
        self.chat_template = _templates(folder, config)
        self._compiled: dict[str, Template] = {}

    # --- What the worker calls ---------------------------------------------------------------

    @property
    def eos_token_id(self) -> int | None:
        return self._id_of("eos_token")

    @property
    def pad_token_id(self) -> int | None:
        return self._id_of("pad_token")

    def apply_chat_template(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        tools: Sequence[Mapping[str, Any]] | None = None,
        chat_template: str | None = None,
        add_generation_prompt: bool = False,
        tokenize: bool = True,
        return_dict: bool = True,
        return_assistant_tokens_mask: bool = False,
    ) -> Any:
        """The text of a conversation. With `tokenize`, its tokens and which of them are answers."""
        template = self._compile(chat_template or self._template_for(tools))
        answers: list[Span] = []
        blocks: list[str] = []
        with template.environment.track_answers(blocks, answers):  # type: ignore[attr-defined]
            for block in template.generate(
                messages=_named_reasoning(messages),
                tools=tools,
                documents=None,
                add_generation_prompt=add_generation_prompt,
                **self._special,
            ):
                blocks.append(block)
        text = "".join(blocks)
        if not tokenize:
            return text
        encoding = self.encode(text)
        if not return_dict:
            return encoding.ids
        out = {"input_ids": encoding.ids}
        if return_assistant_tokens_mask:
            out["assistant_masks"] = _mask(encoding.offsets, answers)
        return out

    def __call__(
        self, text: str, *, add_special_tokens: bool = True, return_offsets_mapping: bool = False
    ) -> dict[str, Any]:
        encoding = self.encode(text, add_special_tokens=add_special_tokens)
        out: dict[str, Any] = {"input_ids": encoding.ids}
        if return_offsets_mapping:
            out["offset_mapping"] = encoding.offsets
        return out

    # --- What the preview needs besides --------------------------------------------------------

    def encode(self, text: str, *, add_special_tokens: bool = False) -> Encoding:
        return self._tokenizer.encode(text, add_special_tokens=add_special_tokens)

    @property
    def default_template(self) -> str | None:
        if isinstance(self.chat_template, dict):
            return self.chat_template.get("default")
        return self.chat_template

    @property
    def marks(self) -> dict[int, str]:
        """The tokens with a meaning of their own, for example the end of an answer."""
        added = self._tokenizer.get_added_tokens_decoder()
        named = {self._id_of(name): text for name, text in self._special.items()}
        return {
            **{number: token.content for number, token in added.items() if token.special},
            **{number: text for number, text in named.items() if number is not None},
        }

    def is_blank(self, token: int) -> bool:
        return not self._tokenizer.decode([token], skip_special_tokens=False).strip()

    @property
    def start_and_end(self) -> frozenset[int]:
        found = (self._id_of("bos_token"), self._id_of("eos_token"))
        return frozenset(number for number in found if number is not None)

    # --- Small parts -----------------------------------------------------------------------------

    def _id_of(self, name: str) -> int | None:
        text = self._special.get(name)
        return None if text is None else self._tokenizer.token_to_id(text)

    def _template_for(self, tools: Any) -> str:
        if isinstance(self.chat_template, dict):
            name = (
                "tool_use" if tools is not None and "tool_use" in self.chat_template else "default"
            )
            return self.chat_template[name]
        if self.chat_template is None:
            raise TemplateError("This model has no chat template.")
        return self.chat_template

    def _compile(self, text: str) -> Template:
        if text not in self._compiled:
            self._compiled[text] = _environment().from_string(text)
        return self._compiled[text]


def _mask(offsets: Sequence[Span], answers: Sequence[Span]) -> list[int]:
    """1 for each token that touches an answer. Both lists are in the order of the text."""
    mask = [0] * len(offsets)
    at = 0
    for number, (begin, end) in enumerate(offsets):
        while at < len(answers) and begin >= answers[at][1]:
            at += 1
        if at == len(answers):
            break
        mask[number] = int(end > answers[at][0])
    return mask


def _named_reasoning(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Templates read the thoughts of a model under more than one name."""
    out = []
    for message in messages:
        said = {key: value for key, value in message.items() if value is not None}
        thoughts = next((said[key] for key in _REASONING if key in said), None)
        if thoughts is not None:
            said = {"thinking": thoughts, **said, "reasoning_content": thoughts}
        out.append(said)
    return out


# --- Chat templates ------------------------------------------------------------------------------


class _Answers(Extension):
    """`{% generation %}` marks the answers in some templates. This notes where they are."""

    tags = {"generation"}  # noqa: RUF012 - this is how Jinja asks for it

    def __init__(self, environment: Environment) -> None:
        super().__init__(environment)
        self._now: tuple[list[str], list[Span]] | None = None
        environment.extend(track_answers=self._track)

    @contextmanager
    def _track(self, blocks: list[str], answers: list[Span]) -> Iterator[None]:
        self._now = (blocks, answers)
        try:
            yield
        finally:
            self._now = None

    def parse(self, parser: Parser) -> nodes.Node:
        line = next(parser.stream).lineno
        body = parser.parse_statements(("name:endgeneration",), drop_needle=True)
        return nodes.CallBlock(self.call_method("_note"), [], [], body).set_lineno(line)

    @pass_eval_context
    def _note(self, context: nodes.EvalContext, caller: Any) -> str:
        text = str(caller())
        if self._now is not None:
            blocks, answers = self._now
            start = sum(map(len, blocks))
            answers.append((start, start + len(text)))
        return text


class _Namespace(Namespace):
    """Without names that lead into the insides of Python."""

    def __init__(*args: Any, **kwargs: Any) -> None:
        self, args = args[0], args[1:]
        values = dict(*args, **kwargs)
        for name in values:
            _refuse_hidden(name)
        Namespace.__init__(self, values)

    def __setitem__(self, name: str, value: Any) -> None:
        _refuse_hidden(name)
        super().__setitem__(name, value)


def _refuse_hidden(name: Any) -> None:
    if isinstance(name, str) and name.startswith("_"):
        raise SecurityError(f"A chat template cannot store the name {name!r}.")


class _Dict:
    """`dict(...)` in a template, and nothing else of the type."""

    def __call__(self, *args: Any, **kwargs: Any) -> dict[Any, Any]:
        return dict(*args, **kwargs)

    def fromkeys(self, *args: Any) -> dict[Any, Any]:
        return dict.fromkeys(*args)


def _environment() -> ImmutableSandboxedEnvironment:
    """The same surroundings as in `transformers`. A template comes with a model, so nobody can
    trust it, and it runs in a sandbox."""

    def refuse(message: str) -> None:
        raise TemplateError(message)

    def to_json(value: Any, ensure_ascii: bool = False, **options: Any) -> str:
        return json.dumps(value, ensure_ascii=ensure_ascii, **options)

    environment = ImmutableSandboxedEnvironment(
        trim_blocks=True, lstrip_blocks=True, extensions=[_Answers, loopcontrols]
    )
    environment.filters["tojson"] = to_json
    environment.globals["raise_exception"] = refuse
    # A few templates write the date of today into the text, as the user's clock shows it.
    environment.globals["strftime_now"] = lambda form: datetime.now().strftime(form)  # noqa: DTZ005
    environment.globals["dict"] = _Dict()
    environment.globals["namespace"] = _Namespace
    return environment


def _templates(folder: Path, config: Mapping[str, Any]) -> str | dict[str, str] | None:
    """The one template, or several by name, or None. A file goes before the settings."""
    files = {
        file.stem: file.read_text("utf-8")
        for file in sorted((folder / "additional_chat_templates").glob("*.jinja"))
    }
    alone = folder / "chat_template.jinja"
    if alone.is_file():
        files["default"] = alone.read_text("utf-8")
    if files:
        return files["default"] if set(files) == {"default"} else files
    found = config.get("chat_template")
    if isinstance(found, list):
        return {str(one["name"]): str(one["template"]) for one in found}
    return found if isinstance(found, str) else None


def _special_tokens(config: Mapping[str, Any]) -> dict[str, str]:
    """`bos_token` and the like, which templates write into the text."""
    found = {}
    for name in _NAMED:
        value = config.get(name)
        text = value.get("content") if isinstance(value, dict) else value
        if isinstance(text, str):
            found[name] = text
    return found


def _json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    loaded = json.loads(path.read_text("utf-8"))
    return loaded if isinstance(loaded, dict) else {}
