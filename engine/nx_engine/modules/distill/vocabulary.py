"""Whether two models mean the same words by the same numbers (DST-10).

In on-policy distillation the student writes numbers, and the teacher gives a probability for each
number. Neither of them sees the text. When a number stands for another word in the teacher, the
training goes wrong without any error, so the app compares the words themselves and not only how
many there are.

The trainer compares them once more when it has loaded both models.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from tokenizers import Tokenizer

from nx_engine.contracts.catalogue import Catalogue, LocalModel, ModelEntry

from .money import DistilProblem

TOKENIZER = "tokenizer.json"
CONFIG = "config.json"

INSTEAD = "Learn from written answers instead, which works with every teacher that is allowed. Or "


@dataclass(frozen=True, slots=True)
class Vocabulary:
    """The words of one model. `digest` is over each word with its number."""

    words: Mapping[str, int]
    digest: str
    width: int | None
    """For how many numbers the model gives a probability. It can be more than there are words."""


class VocabularyError(Exception):
    """The files of a model do not say what its words are."""


def shared_problem(
    catalogue: Catalogue, teacher: ModelEntry, student: ModelEntry
) -> DistilProblem | None:
    """Why the teacher cannot score the words of the student. Raises `CatalogueError` when the
    files of one of the two are not on this computer."""
    if teacher.id == student.id:
        return None
    ours, its = (catalogue.local_files(model.id) for model in (student, teacher))
    for model, files in ((student, ours), (teacher, its)):
        try:
            read(files)
        except VocabularyError as error:
            return DistilProblem(
                code="distill.vocabulary_unknown",
                detail=f"The app cannot read the vocabulary of {model.name}. {error}",
                next_step=INSTEAD + "choose another model.",
            )
    return _compare(teacher, read(its), student, read(ours))


def _compare(
    teacher: ModelEntry, its: Vocabulary, student: ModelEntry, ours: Vocabulary
) -> DistilProblem | None:
    if its.digest != ours.digest:
        moved = sum(its.words.get(word) != number for word, number in ours.words.items())
        different = moved + len(its.words.keys() - ours.words.keys())
        size = (
            " Both have the same number of words, and that is not enough."
            if len(its.words) == len(ours.words)
            else ""
        )
        detail = (
            f"{teacher.name} and {student.name} do not share a vocabulary: {different:,} words "
            f"differ.{size} The teacher would score other words than the student wrote."
        )
    elif None not in (its.width, ours.width) and its.width != ours.width:
        detail = (
            f"{teacher.name} calculates with {its.width:,} words and {student.name} with "
            f"{ours.width:,}, so their probabilities cannot be compared."
        )
    else:
        return None
    return DistilProblem(
        code="distill.other_vocabulary",
        detail=detail,
        next_step=INSTEAD + f"choose a teacher of the same model family as {student.name}.",
    )


def read(model: LocalModel) -> Vocabulary:
    """Raises `VocabularyError`. Files that did not change are read once."""
    found = [model.folder / name for name in (TOKENIZER, CONFIG)]
    if not found[0].is_file():
        raise VocabularyError(f"It has no file “{TOKENIZER}”.")
    changes = [file.stat() if file.is_file() else None for file in found]
    return _read(
        model.folder,
        tuple(None if one is None else (one.st_size, one.st_mtime_ns) for one in changes),
    )


@lru_cache(maxsize=16)
def _read(folder: Path, _changes: tuple[tuple[int, int] | None, ...]) -> Vocabulary:
    try:
        words = Tokenizer.from_file(str(folder / TOKENIZER)).get_vocab(with_added_tokens=True)
    except Exception as error:  # The library raises nothing more exact.
        raise VocabularyError(
            f"The file “{TOKENIZER}” is damaged or of a kind that the app does not know."
        ) from error
    text = "\n".join(f"{number}\t{json.dumps(word)}" for word, number in sorted(words.items()))
    return Vocabulary(
        words=words, digest=hashlib.sha256(text.encode()).hexdigest(), width=_width(folder / CONFIG)
    )


def _width(file: Path) -> int | None:
    """Models that also see pictures keep the settings of their text part one level deeper."""
    try:
        config = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(config, dict):
        return None
    text = config.get("text_config")
    for part in (text, config):
        if isinstance(part, dict) and isinstance(width := part.get("vocab_size"), int):
            return width
    return None
