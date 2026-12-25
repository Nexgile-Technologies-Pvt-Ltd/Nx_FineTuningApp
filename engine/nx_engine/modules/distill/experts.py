"""The rows of experts that are mixed with the answers of the teacher (DST-6).

They come from a frozen dataset version of the same project. In the new version they keep their
own mark (`RowOrigin.PERSON`), so they can be told apart from the rows of the teacher in the
table, in every export that has an origin, and in the lineage.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from threading import Lock

from nx_engine.contracts.datasets import (
    DatasetRow,
    Datasets,
    DatasetVersion,
    NewRow,
    ReviewState,
    RowKind,
    RowOrigin,
    Split,
    VersionState,
)
from nx_engine.contracts.distill import DistillError, ExpertRows
from nx_engine.contracts.evaluation import Evaluation
from nx_engine.core import registry

from .prompts import Prompt, from_row, tokens_of

ENOUGH_FOR_A_LENGTH = 20
"""With fewer rows of experts, nobody can say how long a long one is (proposed)."""


class ExpertsError(DistillError):
    code = "distill.experts_not_usable"
    next_step = "Choose another dataset version for the expert rows."


@dataclass(frozen=True, slots=True, kw_only=True)
class ExpertSummary:
    """What the plan, the filters and the screens need to know about the rows."""

    version_id: str
    name: str
    count: int
    prompts: frozenset[str]
    """The digests of the prompts that they answer."""
    typical_characters: int
    """Half of the answers are shorter."""
    long_characters: int
    """90 % of the answers are shorter."""
    longest_tokens: int
    tokens: int
    """Of prompt and answer, a guess."""

    def most_characters(self, times: float | None) -> int | None:
        """The limit for an answer of the teacher. None when there is none."""
        if times is None or self.count < ENOUGH_FOR_A_LENGTH:
            return None
        return max(1, round(self.long_characters * times))


def version_of(choice: ExpertRows, project_id: str) -> DatasetVersion:
    """Raises `DatasetsError` when it is gone, and `ExpertsError` when it cannot be used."""
    version = registry.get(Datasets).get_version(choice.version_id)
    name = f"“{version.dataset_name}, version {version.number}”"
    if version.project_id != project_id:
        raise ExpertsError(
            "The dataset with the expert rows belongs to another project.",
            code="distill.dataset_of_another_project",
        )
    if version.state is not VersionState.FROZEN or version.digest is None:
        raise ExpertsError(
            f"{name} is still a draft, so its rows can change.",
            code="distill.dataset_not_frozen",
            next_step="Freeze the dataset version, then choose it here.",
        )
    if version.digest.removeprefix("sha256:") != choice.digest.removeprefix("sha256:"):
        raise ExpertsError(
            f"{name} does not have the content that this run file names. The digests differ.",
            code="distill.experts_changed",
        )
    return version


def is_by_an_expert(row: DatasetRow, *, every_row: bool) -> bool:
    """Rows for tests, rows that somebody rejected, and pairs for preferences never count."""
    if (
        row.kind is not RowKind.CHAT
        or row.split is Split.TEST
        or row.review is ReviewState.REJECTED
        or not any(message.role == "assistant" for message in row.messages)  # only a question
    ):
        return False
    return (
        every_row
        or row.origin is RowOrigin.PERSON
        or row.written_by is not None
        or row.review in (ReviewState.ACCEPTED, ReviewState.EDITED)
    )


def rows_of(choice: ExpertRows) -> Iterator[DatasetRow]:
    hidden = registry.get(Evaluation).hidden_dataset_rows()
    for row in registry.get(Datasets).iter_rows(choice.version_id):
        if row.row_id not in hidden and is_by_an_expert(row, every_row=choice.every_row):
            yield row


def as_new_row(row: DatasetRow, *, origin: RowOrigin = RowOrigin.PERSON) -> NewRow:
    """The same row for another version. It keeps its passages, and the model that wrote it
    before a person approved it, because the terms of that model still count."""
    return NewRow(
        kind=row.kind,
        messages=row.messages,
        origin=origin,
        tools=row.tools,
        category=row.category,
        split=row.split,
        purpose=row.purpose,
        synthetic=row.synthetic,
        citations=row.citations,
        teacher=row.teacher,
        written_by=row.written_by,
        trace_id=row.trace_id,
    )


def answer_of(row: DatasetRow | NewRow) -> str:
    last = next((m for m in reversed(row.messages) if m.role == "assistant" and m.content), None)
    return (last.content or "") if last is not None else ""


class Experts:
    """Reads a version once. A frozen version never changes, and the plan asks for it often."""

    _KEEP = 8

    def __init__(self) -> None:
        self._known: dict[tuple[str, bool], ExpertSummary] = {}
        self._lock = Lock()

    def summary(self, choice: ExpertRows, project_id: str) -> ExpertSummary:
        version = version_of(choice, project_id)
        key = (choice.version_id, choice.every_row)
        with self._lock:
            found = self._known.get(key)
            if found is None:
                found = _read(choice, f"{version.dataset_name}, version {version.number}")
                while len(self._known) >= self._KEEP:
                    del self._known[next(iter(self._known))]
                self._known[key] = found
        return found


def _read(choice: ExpertRows, name: str) -> ExpertSummary:
    prompts: set[str] = set()
    lengths: list[int] = []
    tokens = longest = 0
    for row in rows_of(choice):
        question = from_row(row)
        if isinstance(question, Prompt):
            prompts.add(question.digest)
        answer = answer_of(row)
        lengths.append(len(answer))
        whole = tokens_of(message.content or "" for message in row.messages)
        tokens += whole
        longest = max(longest, whole)
    lengths.sort()
    return ExpertSummary(
        version_id=choice.version_id,
        name=name,
        count=len(lengths),
        prompts=frozenset(prompts),
        typical_characters=quantile(lengths, 0.5),
        long_characters=quantile(lengths, 0.9),
        longest_tokens=longest,
        tokens=tokens,
    )


def quantile(ordered: list[int], share: float) -> int:
    """The smallest value that this share of the values does not exceed. 0 when there is none."""
    if not ordered:
        return 0
    return ordered[max(0, -(-len(ordered) * round(share * 100) // 100) - 1)]
