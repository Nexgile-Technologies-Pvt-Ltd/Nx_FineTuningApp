"""Prompts for a teacher: read them from a file, a dataset or passages, and clean them.

A prompt is a conversation that ends with a message from the user. Answers that a file or a
dataset holds are left away, because the teacher writes its own.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import unicodedata
from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path

from nx_engine.contracts.curation import Chunk
from nx_engine.contracts.datasets import Citation, DatasetRow
from nx_engine.contracts.distill import DistillError
from nx_engine.contracts.llm import Message

MAX_PROMPTS = 50_000
"""In one set (proposed). It keeps the cleaning below half a minute."""
MAX_FILE_BYTES = 50_000_000
MAX_PROBLEMS = 20
"""So many lines of a file are named. All of them are counted."""

BYTES_PER_TOKEN = 4
"""The usual size of a token in English text. Other languages need more tokens."""
_PER_MESSAGE = 8
"""What the template of a chat model adds around each message."""

PASSAGE_MARK = "{passage}"

_ROLES = {"system": "system", "developer": "system", "user": "user", "assistant": "assistant"}
_PROMPT_NAMES = ("prompt", "question", "input", "instruction", "text")
_CATEGORY_NAMES = ("category", "slice")


GENERAL_PROMPTS = Path(__file__).parent / "general_prompts" / "prompts.json"
"""docs/decisions/E13.6.md says where they come from."""


class PromptSource(StrEnum):
    FILE = "file"
    DATASET = "dataset"
    PASSAGES = "passages"
    GENERAL = "general"
    """The general prompts that ship with the app."""


class WhyLeftOut(StrEnum):
    """Why something that was found is not in the set."""

    REPEATED = "repeated"
    IN_TEST_DATA = "in_test_data"
    TEST_ROW = "test_row"
    """A row of the dataset that is kept for testing."""
    USES_TOOLS = "uses_tools"
    NOT_READABLE = "not_readable"


class PromptsError(DistillError):
    code = "distill.prompts_not_usable"
    next_step = "Choose another file, dataset or other passages."


@dataclass(frozen=True, slots=True, kw_only=True)
class Prompt:
    messages: tuple[Message, ...]
    category: str | None = None
    citations: tuple[Citation, ...] = ()
    passage_tokens: int = 0
    """Of the cited passages that are not part of the messages."""

    @property
    def digest(self) -> str:
        """The same for two prompts that differ only in case, spaces or the last full stop."""
        parts = [f"{message.role}\x1f{_plain(message.content)}" for message in self.messages]
        return hashlib.sha256("\x1e".join(parts).encode("utf-8", "surrogatepass")).hexdigest()

    @property
    def tokens(self) -> int:
        return tokens_of(message.content for message in self.messages)

    def for_digest(self) -> str:
        """Everything that changes what the teacher or the student sees."""
        return json.dumps(
            [
                [[message.role, message.content] for message in self.messages],
                self.category,
                [citation.chunk_digest for citation in self.citations],
            ],
            ensure_ascii=False,
        )


@dataclass(slots=True)
class Found:
    """What a source gave, before the cleaning."""

    prompts: list[Prompt] = field(default_factory=list)
    left_out: Counter[WhyLeftOut] = field(default_factory=Counter)
    problems: list[str] = field(default_factory=list)

    def refuse(self, place: str, reason: str) -> None:
        """Names the place and never the text that stands there."""
        self.left_out[WhyLeftOut.NOT_READABLE] += 1
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append(f"{place}: {reason}")

    def add(self, prompt: Prompt) -> None:
        if len(self.prompts) == MAX_PROMPTS:
            raise PromptsError(
                f"There are more than {MAX_PROMPTS:,} prompts, which is too many for one set.",
                code="distill.too_many_prompts",
                next_step="Divide them into several sets, or choose fewer categories.",
            )
        self.prompts.append(prompt)


def guess_tokens(text: str) -> int:
    return -(-len(text.encode("utf-8", "surrogatepass")) // BYTES_PER_TOKEN)


def tokens_of(messages: Iterable[str]) -> int:
    return sum(guess_tokens(content) + _PER_MESSAGE for content in messages)


def _plain(text: str) -> str:
    """Case, spaces and the punctuation at the end do not make another question. Everything else
    can, such as the sign in "a - b"."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split()).rstrip(" .?!。？！")


def without_repeats(prompts: Iterable[Prompt]) -> tuple[list[Prompt], int]:
    """Keep the first of each. The second value says how many were left out."""
    kept: dict[str, Prompt] = {}
    count = 0
    for prompt in prompts:
        count += 1
        kept.setdefault(prompt.digest, prompt)
    return list(kept.values()), count - len(kept)


def digest_of(prompts: Iterable[Prompt]) -> str:
    total = hashlib.sha256()
    for prompt in prompts:
        total.update(prompt.for_digest().encode("utf-8", "surrogatepass") + b"\n")
    return total.hexdigest()


def same_category(name: str) -> str:
    """Two names of a category mean the same when this is equal."""
    return " ".join(name.split()).casefold()


def choose(digests: Sequence[str], count: int, seed: int) -> list[int]:
    """The places of a sample. A larger sample with the same seed contains the smaller one, so
    answers that were paid for stay useful."""
    if count >= len(digests):
        return list(range(len(digests)))

    def lot(place: int) -> bytes:
        return hashlib.sha256(f"{seed}:{digests[place]}".encode()).digest()

    return sorted(sorted(range(len(digests)), key=lot)[:count])


# --- a file ----------------------------------------------------------------


class _LineError(Exception):
    pass


def shipped() -> tuple[Found, str]:
    """The general prompts of the app, and the digest of their file."""
    content = GENERAL_PROMPTS.read_bytes()
    found = Found()
    for one in json.loads(content)["prompts"]:
        found.add(
            Prompt(messages=(Message(role="user", content=one["text"]),), category=one["category"])
        )
    return found, hashlib.sha256(content).hexdigest()


def from_file(name: str, content: bytes) -> Found:
    """The kind of file is taken from its name: .jsonl, .json, .csv, .tsv or .txt."""
    if len(content) > MAX_FILE_BYTES:
        raise PromptsError(
            f"The file is larger than {MAX_FILE_BYTES // 1_000_000} MB.",
            code="distill.file_too_large",
            next_step="Divide it into several files.",
        )
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise PromptsError(
            "The file is not UTF-8 text.",
            code="distill.file_not_utf8",
            next_step="Save it again with the encoding UTF-8.",
        ) from None
    kind = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    readers = {
        "jsonl": _json_lines,
        "ndjson": _json_lines,
        "json": _json_list,
        "csv": _table,
        "tsv": _table,
        "txt": _plain_lines,
    }
    if kind not in readers:
        raise PromptsError(
            "Only .jsonl, .json, .csv, .tsv and .txt files can be read here.",
            code="distill.file_type",
            next_step="Save the prompts in one of these formats, with one prompt for each line.",
        )
    found = Found()
    for place, value in readers[kind](text):
        try:
            found.add(_prompt(value))
        except _LineError as problem:
            found.refuse(place, str(problem))
    return found


def _json_lines(text: str) -> Iterator[tuple[str, object]]:
    # Not `splitlines`: it also ends a line at characters that JSON allows inside a text.
    for number, line in enumerate(text.split("\n"), start=1):
        if line.strip():
            try:
                yield f"Line {number}", json.loads(line)
            except (json.JSONDecodeError, RecursionError):
                yield f"Line {number}", _LineError("this is not valid JSON.")


def _json_list(text: str) -> Iterator[tuple[str, object]]:
    try:
        values = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        values = None
    if not isinstance(values, list):
        raise PromptsError(
            "The file is not a JSON list.",
            code="distill.file_not_valid",
            next_step="Put the prompts between [ and ], or use one JSON object for each line.",
        )
    for number, value in enumerate(values, start=1):
        yield f"Entry {number}", value


def _table(text: str) -> Iterator[tuple[str, object]]:
    head = text.split("\n", 1)[0]
    delimiter = max(",;\t", key=head.count)
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter)
    names = {str(name).strip().lower() for name in reader.fieldnames or ()}
    if not names & set(_PROMPT_NAMES):
        raise PromptsError(
            "The first line of the table names no column with prompts.",
            code="distill.file_without_prompts",
            next_step="Name the column “prompt”. A column “category” is optional.",
        )
    try:
        for row in reader:
            place = f"Line {reader.line_num}"
            if None in row:
                yield (
                    place,
                    _LineError("it has more fields than the first line has names."),
                )
            elif any(value for value in row.values()):
                yield place, dict(row)
    except csv.Error:
        yield (
            f"Line {reader.line_num}",
            _LineError("the quotes or the separators are not valid from here on."),
        )


def _plain_lines(text: str) -> Iterator[tuple[str, object]]:
    for number, line in enumerate(text.splitlines(), start=1):
        if line.strip():
            yield f"Line {number}", line


def _prompt(value: object) -> Prompt:
    if isinstance(value, _LineError):
        raise value
    if isinstance(value, str):
        return _single(value, None)
    if not isinstance(value, Mapping):
        raise _LineError("a text or a JSON object with named fields is needed.")
    lower = {str(name).strip().lower(): entry for name, entry in value.items()}
    category = next(
        (text for name in _CATEGORY_NAMES if isinstance(text := lower.get(name), str)), None
    )
    category = category.strip()[:200] or None if category else None
    if isinstance(turns := lower.get("messages"), list):
        return Prompt(messages=_conversation(turns), category=category)
    question = next(
        (text for name in _PROMPT_NAMES if isinstance(text := lower.get(name), str)), None
    )
    if question is None:
        raise _LineError("there is no field “prompt” or “messages” with a text.")
    return _single(question, category)


def _single(text: str, category: str | None) -> Prompt:
    if not text.strip():
        raise _LineError("the prompt is empty.")
    return Prompt(messages=(Message(role="user", content=text.strip()),), category=category)


def _conversation(turns: Sequence[object]) -> tuple[Message, ...]:
    messages = []
    for turn in turns:
        role = _ROLES.get(str(turn.get("role"))) if isinstance(turn, Mapping) else None
        content = turn.get("content") if isinstance(turn, Mapping) else None
        if role is None or not isinstance(content, str):
            raise _LineError("a message needs a known role and a text.")
        messages.append(Message(role=role, content=content))  # type: ignore[arg-type]
    return _until_the_user(messages)


def _until_the_user(messages: Sequence[Message]) -> tuple[Message, ...]:
    """Without the last answer, which the teacher writes anew."""
    rest = list(messages)
    while rest and rest[-1].role != "user":
        rest.pop()
    if not rest or not rest[-1].content.strip():
        raise _LineError("there is no message from the user to answer.")
    return tuple(rest)


# --- a dataset -------------------------------------------------------------


def from_row(row: DatasetRow) -> Prompt | WhyLeftOut:
    """The question of a row. Its answer is not used."""
    if row.tools or any(m.tool_calls or m.role == "tool" for m in row.messages):
        return WhyLeftOut.USES_TOOLS
    try:
        messages = _conversation([{"role": m.role, "content": m.content} for m in row.messages])
    except _LineError:
        return WhyLeftOut.NOT_READABLE
    return Prompt(messages=messages, category=row.category, citations=row.citations)


# --- passages --------------------------------------------------------------


def from_passage(chunk: Chunk, instruction: str, citation: Citation) -> Prompt:
    """One question about one passage: the instruction with the passage in it, or below it."""
    if PASSAGE_MARK in instruction:
        text = instruction.replace(PASSAGE_MARK, chunk.text)
    else:
        text = f"{instruction.strip()}\n\n{chunk.text}"
    return Prompt(
        messages=(Message(role="user", content=text),),
        category=chunk.category_name,
        citations=(citation,),
    )


# --- for the tables ----------------------------------------------------------


def as_json(prompt: Prompt) -> dict[str, object]:
    return {
        "messages": [{"role": m.role, "content": m.content} for m in prompt.messages],
        "citations": [asdict(citation) for citation in prompt.citations],
    }


def as_line(prompt: Prompt) -> str:
    """One line of a .jsonl file that `from_file` reads."""
    value: dict[str, object] = {
        "messages": [{"role": m.role, "content": m.content} for m in prompt.messages]
    }
    if prompt.category is not None:
        value["category"] = prompt.category
    return json.dumps(value, ensure_ascii=False) + "\n"


def from_json(
    messages: Iterable[Mapping[str, str]],
    citations: Iterable[Mapping[str, object]],
    *,
    category: str | None,
    passage_tokens: int,
) -> Prompt:
    return Prompt(
        messages=tuple(Message(**message) for message in messages),  # type: ignore[arg-type]
        category=category,
        citations=tuple(Citation(**citation) for citation in citations),  # type: ignore[arg-type]
        passage_tokens=passage_tokens,
    )
