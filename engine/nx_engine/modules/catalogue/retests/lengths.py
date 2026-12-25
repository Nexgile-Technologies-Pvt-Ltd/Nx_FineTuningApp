"""How long the training rows are for another tokenizer.

The same text is more tokens for one model and fewer for another. A length limit that was right for
the live version could then cut the ends of answers, and the time and the cost would be wrong.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from itertools import batched, islice
from pathlib import Path

from tokenizers import Tokenizer

from nx_engine.contracts.catalogue import LocalModel
from nx_engine.contracts.datasets import DatasetRow, Message

from .records import RetestTokens

ROWS_READ = 2_000
"""More rows are not counted, because the limit needs the long ones and the cost an average
(proposed)."""

FOR_A_TURN = 16
"""Tokens that a chat format adds around one message, at most (proposed)."""

FULL = 64
"""A new limit is a multiple of this."""

FILE = "tokenizer.json"


class NotCountedError(Exception):
    """The rows cannot be counted with this tokenizer. The text says why."""


def count(
    rows: Iterable[DatasetRow], *, new: LocalModel, old: LocalModel | None, limit: int
) -> RetestTokens:
    """`old` is the base model of the live version. None when its files are not here any more."""
    texts = [_text(row) for row in islice(rows, ROWS_READ)]
    after = list(_lengths(new, texts))
    if old is not None and old.files.get(FILE) == new.files.get(FILE):
        return _found(after, after, limit, same=True)
    before = None if old is None else list(_lengths(old, texts))
    return _found(before, after, limit, same=False)


def _found(before: list[int] | None, after: list[int], limit: int, *, same: bool) -> RetestTokens:
    # What was cut before may be cut again. What was whole has to stay whole.
    whole = [now for at, now in enumerate(after) if before is None or before[at] <= limit]
    longest = max(whole, default=0)
    needed = limit if same or longest <= limit else -(-longest // FULL) * FULL
    return RetestTokens(
        same_tokenizer=same,
        rows=len(after),
        before=None if before is None else sum(before),
        after=sum(after),
        longest=max(after, default=0),
        limit_before=limit,
        limit=needed,
    )


def _text(row: DatasetRow) -> tuple[str, int]:
    """One conversation as text, with its turns. For a preference row, the longer of its sides."""
    sides = [row.chosen, row.rejected] if row.chosen or row.rejected else [()]
    side = max(sides, key=lambda one: sum(len(part) for part in _parts(one)))
    turns = (*row.messages, *side)
    parts = [*_parts(turns), row.tools or ""]
    return "\n".join(part for part in parts if part), len(turns)


def _parts(messages: Iterable[Message]) -> Iterator[str]:
    for message in messages:
        yield message.content or ""
        for call in message.tool_calls:
            yield f"{call.name} {call.arguments}"


def _lengths(model: LocalModel, texts: list[tuple[str, int]]) -> Iterator[int]:
    tokenizer = _load(model.folder / FILE)
    for part in batched(texts, 200):
        found = tokenizer.encode_batch([text for text, _ in part], add_special_tokens=False)
        for one, (_, turns) in zip(found, part, strict=True):
            yield len(one.ids) + turns * FOR_A_TURN


def _load(path: Path) -> Tokenizer:
    if not path.is_file():
        raise NotCountedError(
            "Its files hold no `tokenizer.json`, so its tokens cannot be counted."
        )
    try:
        tokenizer = Tokenizer.from_file(str(path))
    except Exception as error:  # The library raises plain `Exception`.
        raise NotCountedError("Its tokenizer cannot be read by this version of the app.") from error
    tokenizer.no_truncation()
    tokenizer.no_padding()
    return tokenizer
