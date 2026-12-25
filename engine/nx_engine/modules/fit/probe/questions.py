"""Draw rows from a dataset version, and turn each one into a question with its answer."""

from __future__ import annotations

import hashlib
import heapq
from collections import Counter
from collections.abc import Collection, Iterator
from dataclasses import dataclass

from nx_engine.contracts import llm
from nx_engine.contracts.datasets import DatasetRow, Datasets, RowKind, RowPurpose, Split

TOOLS = "They use tools."
DECLINES = "They teach the model to decline."
TEST_CASES = "They are test cases now."
NO_ANSWER = "They have no question with an answer."

_ROLES = {"system": "system", "developer": "system", "user": "user", "assistant": "assistant"}


@dataclass(frozen=True, slots=True, kw_only=True)
class Question:
    row_id: str
    position: int
    category: str | None
    messages: tuple[llm.Message, ...]
    """Everything before the answer, the way the training would show it."""
    reference: str

    @property
    def text(self) -> str:
        """What the user asked last."""
        return self.messages[-1].content

    @property
    def length(self) -> int:
        return sum(len(one.content) for one in self.messages)


@dataclass(frozen=True, slots=True, kw_only=True)
class Drawn:
    questions: tuple[Question, ...]
    """In the order in which they are asked. Every part from the start is a random sample as well."""
    rows: int
    """All training rows of the version."""
    can_ask: int
    left_out: dict[str, int]
    """Why rows cannot be asked, and how many."""


def draw(datasets: Datasets, version_id: str, count: int, test_cases: Collection[str]) -> Drawn:
    """Draw rows by the digest of their ID. The same version always gives the same rows, and a larger
    sample begins with the smaller one, so that asking more rows never asks one twice."""
    left_out: Counter[str] = Counter()
    rows = can_ask = 0

    def usable() -> Iterator[Question]:
        nonlocal rows, can_ask
        for row in datasets.iter_rows(version_id, split=Split.TRAIN):
            rows += 1
            found = TEST_CASES if row.row_id in test_cases else question_of(row)
            if isinstance(found, str):
                left_out[found] += 1
            else:
                can_ask += 1
                yield found

    chosen = heapq.nsmallest(count, usable(), key=lambda one: _place(one.row_id))
    return Drawn(
        questions=tuple(chosen), rows=rows, can_ask=can_ask, left_out=dict(left_out.most_common())
    )


def _place(row_id: str) -> bytes:
    return hashlib.sha256(f"nx-fit-probe:{row_id}".encode()).digest()


def question_of(row: DatasetRow) -> Question | str:
    """The question of a row, or why it cannot be asked."""
    if row.purpose is not RowPurpose.ANSWER:
        return DECLINES
    turns = row.messages
    if row.kind is RowKind.PREFERENCE:
        before, answers = turns, row.chosen
    else:
        before, answers = turns[:-1], turns[-1:]
    if row.tools or any(turn.tool_calls or turn.role == "tool" for turn in (*before, *answers)):
        return TOOLS
    reference = answers[-1].content if answers and answers[-1].role == "assistant" else None
    if not (reference or "").strip() or not before or before[-1].role != "user":
        return NO_ANSWER
    messages = tuple(
        llm.Message(role=_ROLES[turn.role], content=turn.content or "")  # type: ignore[arg-type]
        for turn in before
        if turn.role in _ROLES
    )
    if not messages[-1].content.strip():
        return NO_ANSWER
    return Question(
        row_id=row.row_id,
        position=row.position,
        category=row.category,
        messages=messages,
        reference=(reference or "").strip(),
    )


def find_again(
    datasets: Datasets, version_id: str, wanted: dict[int, str]
) -> dict[str, tuple[Question, DatasetRow]]:
    """Read rows again by position and ID. A row that has left the version is missing in the result."""
    found: dict[str, tuple[Question, DatasetRow]] = {}
    if not wanted:
        return found
    last = max(wanted)
    for row in datasets.iter_rows(version_id, split=Split.TRAIN, after=min(wanted) - 1):
        if wanted.get(row.position) == row.row_id:
            question = question_of(row)
            if isinstance(question, Question):
                found[row.row_id] = question, row
        if row.position >= last:
            break
    return found
