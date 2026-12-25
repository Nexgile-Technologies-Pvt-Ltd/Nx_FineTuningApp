"""Whether two models share their words (DST-10). ALL MODELS HERE ARE MADE UP."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from tokenizers import Tokenizer, models

from nx_engine.contracts.catalogue import ModelNotOnThisComputerError
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID, FakeCatalogue
from nx_engine.modules.distill.money import DistilProblem
from nx_engine.modules.distill.vocabulary import shared_problem

from .stand_ins import catalogue_with_files

WORDS = ("[UNK]", "a", "claim", "is", "paid", "in", "days")


def give_words(
    catalogue: FakeCatalogue,
    model_id: str,
    words: Sequence[str] = WORDS,
    *,
    width: int | None = None,
    added: Sequence[str] = ("<|end|>",),
    nested: bool = False,
) -> Path:
    """Write the two files that say what the words of a model are."""
    folder = catalogue.local_files(model_id).folder
    tokenizer = Tokenizer(
        models.WordLevel({word: number for number, word in enumerate(words)}, unk_token="[UNK]")
    )
    tokenizer.add_special_tokens(list(added))
    tokenizer.save(str(folder / "tokenizer.json"))
    size = {"vocab_size": width or len(words) + len(added)}
    config = {"model_type": "sample", **({"text_config": size} if nested else size)}
    (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
    return folder


@pytest.fixture
def catalogue(tmp_path: Path) -> FakeCatalogue:
    found = catalogue_with_files(tmp_path)
    give_words(found, OPEN_TEACHER_ID)
    give_words(found, OPEN_STUDENT_ID)
    return found


def problem(catalogue: FakeCatalogue) -> DistilProblem | None:
    return shared_problem(
        catalogue, catalogue.get_model(OPEN_TEACHER_ID), catalogue.get_model(OPEN_STUDENT_ID)
    )


def test_the_same_words_with_the_same_numbers(catalogue: FakeCatalogue) -> None:
    assert problem(catalogue) is None
    # A model that also sees pictures keeps the size of its text part one level deeper.
    give_words(catalogue, OPEN_TEACHER_ID, nested=True)
    assert problem(catalogue) is None


def test_the_same_number_of_words_is_not_enough(catalogue: FakeCatalogue) -> None:
    give_words(catalogue, OPEN_TEACHER_ID, ("[UNK]", "a", "claim", "is", "paid", "days", "in"))
    found = problem(catalogue)
    assert found is not None
    assert found.code == "distill.other_vocabulary"
    assert "2 words differ. Both have the same number of words" in found.detail
    assert found.next_step.startswith("Learn from written answers instead")


@pytest.mark.parametrize(
    ("words", "added", "count"),
    [
        ((*WORDS, "more"), ("<|end|>",), 2),  # the word at the end of a turn has moved too
        (WORDS, ("<|stop|>",), 2),
        (WORDS, ("<|end|>", "<|tool|>"), 1),
    ],
)
def test_other_words(
    catalogue: FakeCatalogue, words: Sequence[str], added: Sequence[str], count: int
) -> None:
    give_words(catalogue, OPEN_TEACHER_ID, words, added=added)
    found = problem(catalogue)
    assert found is not None
    assert (found.code, f" {count} words differ" in found.detail) == (
        "distill.other_vocabulary",
        True,
    ), found.detail


def test_the_same_words_and_another_number_of_probabilities(catalogue: FakeCatalogue) -> None:
    """Some model families fill their last layer up to another round number for each size."""
    give_words(catalogue, OPEN_TEACHER_ID, width=64)
    found = problem(catalogue)
    assert found is not None
    assert found.code == "distill.other_vocabulary"
    assert "calculates with 64 words and" in found.detail


def test_files_that_say_nothing(catalogue: FakeCatalogue) -> None:
    folder = give_words(catalogue, OPEN_TEACHER_ID)
    (folder / "tokenizer.json").write_text("{", encoding="utf-8")
    found = problem(catalogue)
    assert found is not None
    assert (found.code, "is damaged" in found.detail) == ("distill.vocabulary_unknown", True)
    (folder / "tokenizer.json").unlink()
    found = problem(catalogue)
    assert found is not None
    assert "It has no file “tokenizer.json”." in found.detail


def test_a_changed_file_is_read_again(catalogue: FakeCatalogue) -> None:
    assert problem(catalogue) is None
    give_words(catalogue, OPEN_STUDENT_ID, ("[UNK]", "other", "words", "here"))
    assert problem(catalogue) is not None


def test_a_model_that_is_not_here_cannot_be_compared(tmp_path: Path) -> None:
    with pytest.raises(ModelNotOnThisComputerError):
        problem(FakeCatalogue())
