"""What the recommendation looks at, and what a method needs from the data."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from nx_engine.contracts.datasets import RowKind
from nx_engine.contracts.training import Adapter, Method

from .data import Contents, Form

FEWEST_ROWS = 10
TEXT_LENGTH = 2048
"""The longest row for plain text (proposed). Longer texts become several rows."""


class Fixed(BaseModel):
    model_config = ConfigDict(frozen=True)


class Guide(Fixed):
    name: str
    url: str


@dataclass(frozen=True, slots=True)
class DataShape:
    """The training part of one dataset version."""

    version_id: str
    name: str
    kinds: tuple[RowKind, ...]
    """Of all its rows."""
    contents: Contents

    def rows_for(self, method: Method) -> int:
        """Rows that the model sees in one epoch."""
        if method is Method.CONTINUED_PRETRAINING:
            return self.contents.pieces(TEXT_LENGTH)
        return self.contents.rows_for(method)

    def longest_for(self, method: Method) -> int:
        """An estimate from the characters. 0 when there are no rows."""
        longest = self.contents.longest_for(method)
        return min(longest, TEXT_LENGTH) if method is Method.CONTINUED_PRETRAINING else longest


@dataclass(frozen=True, slots=True)
class Part:
    """One stage of the run: a method, and the data for it."""

    method: Method
    data: DataShape | None = None
    """None while nobody has chosen a dataset."""

    @property
    def rows(self) -> int:
        return self.data.rows_for(self.method) if self.data else 0


@dataclass(frozen=True, slots=True)
class ModelShape:
    name: str
    parameters: int | None
    context_length: int | None
    weights_bytes: int | None
    """In 16 bits."""


@dataclass(frozen=True, slots=True)
class Begin:
    """The adapter of an earlier run that the new one goes on from."""

    run_name: str
    adapter: Adapter


class MissingData(Fixed):
    """Why the data does not fit the method, and what to do."""

    code: str
    detail: str
    next_step: str


def first_method(data: DataShape | None) -> Method:
    """The method to begin with: answers when there are any, and else plain text."""
    if data and data.contents.of(Form.TEXT) and not data.contents.of(Form.CONVERSATION):
        return Method.CONTINUED_PRETRAINING
    return Method.SFT


def missing_in(part: Part) -> MissingData | None:
    """None when the method can learn from this data."""
    if part.data is None:
        return MissingData(
            code="training.no_dataset",
            detail="No dataset version is chosen.",
            next_step="Choose a dataset version with "
            + ("preference pairs." if part.method.compares else "conversations."),
        )
    match part.method:
        case Method.SFT | Method.GRPO:
            # Reinforcement tuning asks the questions, and the graders compare with the answers.
            return _no_answers(part.data)
        case Method.CONTINUED_PRETRAINING:
            return _no_texts(part.data)
        case Method.KTO:
            return _no_good_and_bad(part.data)
        case _:
            return _no_pairs(part.data)


def _no_answers(data: DataShape) -> MissingData | None:
    if RowKind.CHAT not in data.kinds:
        if RowKind.PREFERENCE in data.kinds:
            return MissingData(
                code="training.only_preferences",
                detail=f"“{data.name}” has only pairs of a better and a worse answer. A model "
                "learns from answers first, and from pairs after that. Conversations with an "
                "answer are missing.",
                next_step="Choose a dataset version with conversations for the first part, and "
                "this one for the second. Or leave the first part out, and choose ORPO for the "
                "pairs. It learns from pairs alone.",
            )
        return MissingData(
            code="training.nothing_to_learn",
            detail=f"“{data.name}” has no rows that a method can learn from. It needs "
            "conversations with an answer.",
            next_step="Add conversations to the dataset, and freeze a new version.",
        )
    rows = data.rows_for(Method.SFT)
    if rows == 0 and data.contents.of(Form.TEXT):
        return MissingData(
            code="training.only_plain_text",
            detail=f"“{data.name}” has only plain text, and no conversations with an answer.",
            next_step="Choose continued pretraining, or a dataset version with conversations.",
        )
    if rows == 0:
        return MissingData(
            code="training.no_training_rows",
            detail=f"“{data.name}” has no conversations in its training part.",
            next_step="Move rows from the validation or test part into the training part, and "
            "freeze a new version.",
        )
    if rows < FEWEST_ROWS:
        return MissingData(
            code="training.too_few_rows",
            detail=f"“{data.name}” has {rows} rows to train on. That is too few to "
            f"learn from. It needs at least {FEWEST_ROWS}, and 50 to 100 to see an effect.",
            next_step="Add more good examples, and freeze a new version.",
        )
    return None


def _no_texts(data: DataShape) -> MissingData | None:
    rows = data.rows_for(Method.CONTINUED_PRETRAINING)
    if rows == 0:
        return MissingData(
            code="training.no_plain_text",
            detail=f"“{data.name}” has no plain text without a question in its training part.",
            next_step="Choose a dataset version with plain text, or a method that learns from "
            "answers.",
        )
    if rows < FEWEST_ROWS:
        return MissingData(
            code="training.too_little_text",
            detail=f"The plain text of “{data.name}” fills only {rows} rows of {TEXT_LENGTH:,} "
            f"tokens. That is too little to learn from. It needs at least {FEWEST_ROWS}.",
            next_step="Add more text, and freeze a new version.",
        )
    return None


def _no_pairs(data: DataShape) -> MissingData | None:
    rows = data.contents.of(Form.PAIR)
    if RowKind.PREFERENCE not in data.kinds:
        return MissingData(
            code="training.no_pairs",
            detail=f"“{data.name}” has no pairs of a better and a worse answer.",
            next_step="Choose a dataset version with preference pairs.",
        )
    if rows < FEWEST_ROWS:
        return MissingData(
            code="training.too_few_pairs",
            detail=f"“{data.name}” has {rows} pairs to train on. That is too few to "
            f"learn from. It needs at least {FEWEST_ROWS}.",
            next_step="Add more pairs of a better and a worse answer, and freeze a new version.",
        )
    return None


def _no_good_and_bad(data: DataShape) -> MissingData | None:
    rows = data.rows_for(Method.KTO)
    if rows and not data.contents.of(Form.PAIR):
        return MissingData(
            code="training.only_good_answers",
            detail=f"“{data.name}” has only good answers, and no bad ones. This method (KTO) "
            "learns the difference between them.",
            next_step="Add pairs of a better and a worse answer to the dataset, or choose the "
            "method that learns from good answers alone (SFT).",
        )
    if rows < FEWEST_ROWS:
        return MissingData(
            code="training.too_few_answers",
            detail=f"“{data.name}” has {rows} good and bad answers to train on. That is too few "
            f"to learn from. It needs at least {FEWEST_ROWS}.",
            next_step="Add more pairs of a better and a worse answer, and freeze a new version.",
        )
    return None


def listed(names: Sequence[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def size_text(size: int) -> str:
    if size < 100_000_000:
        return f"{max(1, round(size / 1e6))} MB"
    return f"{size / 1e9:.0f} GB" if size >= 10_000_000_000 else f"{size / 1e9:.1f} GB"
