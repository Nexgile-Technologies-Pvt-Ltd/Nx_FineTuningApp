"""What a model really sees of a row: its tokens, the cut, and which tokens count in the loss.

The training worker decides all of this in `workers/trainer/nx_trainer/rows.py`. This module runs
that same file and only shows what comes out, so the preview cannot say something else than the
training does. Nothing here decides which token counts.
"""

from __future__ import annotations

import importlib
import json
import re
import sys
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from importlib.util import module_from_spec, spec_from_file_location
from itertools import batched, pairwise
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import nx_engine
from nx_engine.contracts.datasets import DatasetRow, DatasetsError, Message, RowKind, Split
from nx_engine.modules.datasets.model_tokenizer import ModelTokenizer

if TYPE_CHECKING:
    from nx_trainer import rows as worker

_ENGINE = Path(nx_engine.__file__).parent
_PLACES = (_ENGINE / "workers" / "trainer", _ENGINE.parents[1] / "workers" / "trainer")
"""In the installed app, and in the repository."""

_NO_LIMIT = 1 << 62
_BATCH = 200
_PROBE = "nx-first-message"
SHOWN_ROWS = 50


class WorkerMissingError(DatasetsError):
    code = "datasets.worker_missing"
    status = 500


class Form(StrEnum):
    """What a row can teach. Each form trains with other methods."""

    CONVERSATION = "conversation"
    PAIR = "pair"
    TEXT = "text"


class Fate(StrEnum):
    """What a length limit does to a row."""

    WHOLE = "whole"
    CUT = "cut"
    """The training reads it without its last tokens."""
    PIECES = "pieces"
    """A plain text that is too long becomes several rows, and nothing is lost."""
    LEFT_OUT = "left_out"


class Finding(StrEnum):
    NOTHING_COUNTS = "nothing_counts"
    """The model would learn nothing from it. The training leaves it out."""
    MARK_TWICE = "mark_twice"
    """The start or the end mark stands twice in a row."""
    ANSWERS_SKIPPED = "answers_skipped"
    """The template writes earlier answers in another way, so only the last one counts."""
    ADDED_BY_TEMPLATE = "added_by_template"
    """The template writes words into the conversation that the row does not have."""


@dataclass(frozen=True, slots=True)
class Token:
    id: int
    text: str
    """Empty when the token is only a part of the character before it."""
    counts: bool
    is_mark: bool


@dataclass(frozen=True, slots=True)
class Side:
    """One text that the model reads. A pair has two of them."""

    name: str
    tokens: tuple[Token, ...]
    parts: tuple[tuple[int, int], ...]
    """Where each stretch of tokens that count begins and ends."""


@dataclass(frozen=True, slots=True)
class Preview:
    form: Form
    fate: Fate
    limit: int
    sides: tuple[Side, ...]
    findings: tuple[Finding, ...] = ()
    reason: str | None = None
    """Why the training leaves the row out, in the words of its log."""
    twice: tuple[str, ...] = ()
    added: str | None = None


@dataclass(slots=True)
class Totals:
    """The same numbers as in the `rows` event of a training log, for the rows of one form."""

    train_rows: int = 0
    validation_rows: int = 0
    cut_rows: int = 0
    dropped_rows: int = 0
    split_rows: int = 0
    longest_tokens: int = 0
    total_tokens: int = 0
    answer_tokens: int = 0
    only_last_answer: int = 0
    marks_twice: int = 0
    dropped: list[tuple[str, str]] = field(default_factory=list)
    """The first 50, each with the reason."""
    twice: list[str] = field(default_factory=list)


def form_of(row: DatasetRow) -> Form:
    if row.kind is RowKind.PREFERENCE:
        return Form.PAIR
    (first, *others) = row.messages
    if not others and first.role == "assistant" and (first.content or "").strip():
        return Form.CONVERSATION if first.tool_calls else Form.TEXT
    return Form.CONVERSATION


def line_of(row: DatasetRow) -> dict[str, Any]:
    """The line that the worker reads, as `training` writes it into the folder of a run."""
    line: dict[str, Any] = {"row_id": row.row_id}
    if row.tools is not None:
        line["tools"] = json.loads(row.tools)
    match form_of(row):
        case Form.TEXT:
            return line | {"text": row.messages[0].content}
        case Form.PAIR:
            return line | {
                "prompt": [_message(message) for message in row.messages],
                "chosen": [_message(message) for message in row.chosen],
                "rejected": [_message(message) for message in row.rejected],
            }
        case Form.CONVERSATION:
            return line | {"messages": [_message(message) for message in row.messages]}


def _message(message: Message) -> dict[str, Any]:
    out: dict[str, Any] = {"role": message.role, "content": message.content or ""}
    if message.name is not None:
        out["name"] = message.name
    if message.tool_calls:
        out["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.arguments},
            }
            for call in message.tool_calls
        ]
    if message.tool_call_id is not None:
        out["tool_call_id"] = message.tool_call_id
    if message.role == "assistant" and not message.learn:
        out["learn"] = False
    return out


class Preparer:
    """Prepares rows for one model as the training does."""

    def __init__(self, tokenizer: ModelTokenizer, marked_template: str | None) -> None:
        self.tokenizer = tokenizer
        self.marked_template = marked_template
        self.worker = worker_rows()
        self._marks = tokenizer.marks
        self._blank: dict[int, bool] = {}

    # --- One row -------------------------------------------------------------------------------

    def look(self, row: DatasetRow, limit: int) -> Preview:
        """Raises `WorkerFailure` when the model has no chat template and the row needs one."""
        form, line = form_of(row), line_of(row)
        encoder = self._encoder(form)
        whole, _ = self._prepare(form, [line], encoder, _NO_LIMIT)
        real, real_report = self._prepare(form, [line], encoder, limit)
        sides = self._sides(form, line, whole[0] if whole else None)
        findings = []
        reason = next((drop.reason for drop in real_report.dropped), None)
        if not real:
            fate = Fate.LEFT_OUT
            findings.append(Finding.NOTHING_COUNTS)
        elif form is Form.TEXT:
            fate = Fate.PIECES if real_report.split_rows else Fate.WHOLE
        else:
            fate = Fate.CUT if real_report.cut_rows else Fate.WHOLE
        twice = tuple(
            {
                self._marks[mark]: None
                for side in sides
                for mark in self._twice(
                    [token.id for token in side.tokens], [token.counts for token in side.tokens]
                )
            }
        )
        if twice:
            findings.append(Finding.MARK_TWICE)
        if encoder is not None and encoder.only_last_answer:
            findings.append(Finding.ANSWERS_SKIPPED)
        added = None if form is Form.TEXT else self._added(line)
        if added:
            findings.append(Finding.ADDED_BY_TEMPLATE)
        return Preview(
            form=form,
            fate=fate,
            limit=limit,
            sides=sides,
            findings=tuple(findings),
            reason=reason if fate is Fate.LEFT_OUT else None,
            twice=twice,
            added=added,
        )

    # --- A whole dataset -------------------------------------------------------------------------

    def count(
        self, rows: Iterable[tuple[Split, DatasetRow]], limit: int
    ) -> Iterator[tuple[int, Mapping[Form, Totals]]]:
        """Count in steps, and say after each one how many rows are done."""
        found: dict[Form, Totals] = {}
        done = 0
        for part in batched(rows, _BATCH):
            groups: dict[tuple[Form, Split], list[dict[str, Any]]] = {}
            for split, row in part:
                groups.setdefault((form_of(row), split), []).append(line_of(row))
            for (form, split), lines in groups.items():
                self._add(found.setdefault(form, Totals()), form, split, lines, limit)
            done += len(part)
            yield done, found

    def _add(
        self, totals: Totals, form: Form, split: Split, lines: list[dict[str, Any]], limit: int
    ) -> None:
        encoder = self._encoder(form)
        made, report = self._prepare(form, lines, encoder, limit)
        if split is Split.TRAIN:
            totals.train_rows += len(made)
        else:
            totals.validation_rows += len(made)
        for name in ("cut_rows", "dropped_rows", "split_rows", "total_tokens", "answer_tokens"):
            setattr(totals, name, getattr(totals, name) + getattr(report, name))
        totals.longest_tokens = max(totals.longest_tokens, report.longest_tokens)
        totals.only_last_answer += encoder.only_last_answer if encoder is not None else 0
        room = SHOWN_ROWS - len(totals.dropped)
        totals.dropped += [(drop.row_id, drop.reason) for drop in report.dropped[:room]]
        twice = {made_row.row_id for made_row in made if self._has_twice(form, made_row)}
        totals.marks_twice += len(twice)
        totals.twice += sorted(twice)[: SHOWN_ROWS - len(totals.twice)]

    # --- The code of the worker -------------------------------------------------------------------

    def _encoder(self, form: Form) -> worker.ChatEncoder | None:
        if form is Form.TEXT:
            return None  # Plain text has no turns, so it needs no chat template.
        encoder: worker.ChatEncoder = self.worker.ChatEncoder(self.tokenizer, self.marked_template)
        return encoder

    def _prepare(
        self,
        form: Form,
        lines: list[dict[str, Any]],
        encoder: worker.ChatEncoder | None,
        limit: int,
    ) -> tuple[Sequence[worker.ChatRow | worker.PreferenceRow], worker.RowReport]:
        report = self.worker.RowReport()
        rows = iter(lines)
        if encoder is None:
            return self.worker.encode_text_rows(rows, self.tokenizer, limit, report), report
        encoder.only_last_answer = 0
        if form is Form.PAIR:
            return self.worker.encode_preference_rows(rows, encoder, limit, report), report
        return self.worker.encode_chat_rows(rows, encoder, limit, report), report

    # --- Tokens for the screen --------------------------------------------------------------------

    def _sides(
        self, form: Form, line: dict[str, Any], made: worker.ChatRow | worker.PreferenceRow | None
    ) -> tuple[Side, ...]:
        if form is Form.TEXT:
            encoding = self.tokenizer.encode(line["text"], add_special_tokens=True)
            ids = encoding.ids if made is None else cast("worker.ChatRow", made).input_ids
            return (self._side("text", line["text"], encoding.offsets, ids, [True] * len(ids)),)
        if form is Form.PAIR:
            pair = cast("worker.PreferenceRow | None", made)
            sides = []
            for name in ("chosen", "rejected"):
                made_side = None
                if pair is not None:
                    made_side = _side_of(pair, name)
                side = self._chat_side(name, [*line["prompt"], *line[name]], line, made_side)
                sides += [side] if side is not None else []
            return tuple(sides)
        row = cast("worker.ChatRow | None", made)
        made_side = None if row is None else (row.input_ids, self._counts(row))
        side = self._chat_side("conversation", line["messages"], line, made_side)
        return (side,) if side is not None else ()

    def _chat_side(
        self,
        name: str,
        messages: list[dict[str, Any]],
        line: dict[str, Any],
        made: tuple[list[int], list[bool]] | None,
    ) -> Side | None:
        """None when the template does not accept the conversation, because then there is no text."""
        text = self._text(messages, line.get("tools"))
        if text is None:
            return None
        encoding = self.tokenizer.encode(text)
        ids, counts = made or (encoding.ids, [False] * len(encoding.ids))
        return self._side(name, text, encoding.offsets, ids, counts)

    def _counts(self, row: worker.ChatRow) -> list[bool]:
        return [label != self.worker.IGNORED for label in row.labels]

    def _side(
        self,
        name: str,
        text: str,
        offsets: Sequence[tuple[int, int]],
        ids: Sequence[int],
        counts: Sequence[bool],
    ) -> Side:
        tokens = []
        shown = 0
        for at, number in enumerate(ids):
            begin, end = offsets[at] if at < len(offsets) else (0, 0)
            mark = self._marks.get(number)
            if mark is not None:
                words = mark
                shown = max(shown, end)
            else:
                # The bytes of one character can lie in several tokens. The first one shows it.
                words = text[max(begin, shown) : end]
                shown = max(shown, end)
            tokens.append(Token(number, words, counts[at], mark is not None))
        return Side(name, tuple(tokens), tuple(_parts(counts)))

    def _text(self, messages: list[dict[str, Any]], tools: Any) -> str | None:
        try:
            return str(
                self.tokenizer.apply_chat_template(
                    self.worker.clean_messages(messages), tools=tools or None, tokenize=False
                )
            )
        except Exception:
            # Templates refuse a conversation by raising. The worker's own reason is shown.
            return None

    # --- What a person should know ----------------------------------------------------------------

    def _twice(self, ids: Sequence[int], counts: Sequence[bool]) -> Iterator[int]:
        """The start and end marks that follow on themselves, also with an empty line between."""
        ends = {
            number
            for at, number in enumerate(ids)
            if number in self._marks and counts[at] and not (at + 1 < len(ids) and counts[at + 1])
        }
        watched = self.tokenizer.start_and_end | ends
        seen = (number for number in ids if not self._is_blank(number))
        return (one for one, other in pairwise(seen) if one == other and one in watched)

    def _is_blank(self, token: int) -> bool:
        if token not in self._blank:
            self._blank[token] = token not in self._marks and self.tokenizer.is_blank(token)
        return self._blank[token]

    def _has_twice(self, form: Form, row: worker.ChatRow | worker.PreferenceRow) -> bool:
        if form is Form.PAIR:
            pair = cast("worker.PreferenceRow", row)
            sides = [_side_of(pair, "chosen"), _side_of(pair, "rejected")]
        else:
            chat = cast("worker.ChatRow", row)
            sides = [(chat.input_ids, self._counts(chat))]
        return any(True for ids, counts in sides for _ in self._twice(ids, counts))

    def _added(self, line: dict[str, Any]) -> str | None:
        """What the template writes before the first message by itself, for example a system
        message with the name of the model. The tools of a row are not shown as added."""
        messages = [dict(it) for it in line.get("messages") or [*line["prompt"], *line["chosen"]]]
        messages[0]["content"] = _PROBE
        text = self._text(messages, None)
        if text is None or (at := text.find(_PROBE)) <= 0:
            return None
        lead = text[:at]
        for mark in sorted(set(self._marks.values()), key=len, reverse=True):
            lead = lead.replace(mark, " ")
        words = re.findall(r"\w+", lead)
        if len(words) < 4:  # The name of a role or a bracket only frames the first message.
            return None
        lead = re.sub(r"^\W*(system|developer)\s+", "", re.sub(r"\s+", " ", lead).strip())
        return lead.removesuffix(str(messages[0]["role"])).strip()


def _side_of(pair: worker.PreferenceRow, name: str) -> tuple[list[int], list[bool]]:
    """The tokens of one side of a pair, and which of them belong to its answer."""
    answer = pair.chosen_ids if name == "chosen" else pair.rejected_ids
    return [*pair.prompt_ids, *answer], [False] * len(pair.prompt_ids) + [True] * len(answer)


def _parts(counts: Sequence[bool]) -> Iterator[tuple[int, int]]:
    start = None
    for at, does in enumerate((*counts, False)):
        if does and start is None:
            start = at
        elif not does and start is not None:
            yield start, at
            start = None


def worker_rows() -> Any:
    """`nx_trainer/rows.py`. Its imports need nothing that the engine does not have."""
    if "nx_trainer" not in sys.modules:
        folder = next((it / "nx_trainer" for it in _PLACES if it.is_dir()), None)
        file = folder / "__init__.py" if folder is not None else None
        if folder is None or file is None or not file.is_file():
            raise WorkerMissingError(
                "The training worker is missing in this installation.",
                next_step="Install the app again. Your data stays.",
            )
        spec = spec_from_file_location("nx_trainer", file, submodule_search_locations=[str(folder)])
        assert spec is not None and spec.loader is not None
        module = module_from_spec(spec)
        sys.modules["nx_trainer"] = module
        spec.loader.exec_module(module)
    return importlib.import_module("nx_trainer.rows")
