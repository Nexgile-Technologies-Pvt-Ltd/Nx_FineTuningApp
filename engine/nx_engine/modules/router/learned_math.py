"""Trains the small router model of a task with the results of its tests (RTR-15).

For each model a logistic regression says how likely a good answer to a question is. It is
trained several times, each time with another draw of the same cases. Where these votes choose
different models, the cases do not say enough, and the rule decides. The features of a question
are those of ``nx_gateway.learned``, which also uses the result. Nothing here needs a GPU, and a
few thousand cases take seconds.
"""

from __future__ import annotations

import base64
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from nx_gateway.familiar import hashes_of, words_of
from nx_gateway.learned import FACTS, facts_of, numbers_of
from nx_gateway.settings import WORD_NUMBERS
from threadpoolctl import threadpool_limits  # type: ignore[import-untyped]

type Numbers = NDArray[np.float32]

#: More votes would tell the confidence finer, and make each decision slower (proposed).
VOTES = 10
#: How much the weights are held back, for one case. The training cases choose one of them.
HELD_BACK = (0.1, 0.3, 1.0, 3.0, 10.0, 30.0)
_FOLDS = 4
_MOST_STEPS = 400
_SMALL_STEP = 1e-4
#: Never more than this for one question: the words have the length 1, and so has each fact.
_LONGEST_SQUARED = 1 + FACTS + 1
#: More are no faster here. On a busy computer they wait for each other, and then a training
#: of a second takes minutes.
_THREADS = 1


class StoppedError(Exception):
    """Somebody stopped the training."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Weights:
    """What ``nx_gateway.settings.Learned`` wants. The columns are the votes of the first
    model, then those of the second, and so on."""

    words: str
    scales: tuple[float, ...]
    starts: tuple[float, ...]
    facts: tuple[tuple[float, ...], ...]


@dataclass(frozen=True, slots=True)
class _Questions:
    """Each question as a row. Only the word numbers that occur have a column."""

    rows: Numbers
    used: NDArray[np.int64]


def _read(questions: Sequence[str]) -> _Questions:
    """No text leaves this function."""
    numbers, facts = [], []
    for question in questions:
        words = words_of(question)
        numbers.append(numbers_of(hashes_of(words)))
        facts.append(facts_of(question, words))
    used = np.array(sorted({number for each in numbers for number in each}), dtype=np.int64)
    rows = np.zeros((len(questions), len(used) + FACTS + 1), dtype=np.float32)
    for row, each in zip(rows, numbers, strict=True):
        if each:
            row[np.searchsorted(used, each)] = 1 / np.sqrt(len(each))
    rows[:, len(used) : len(used) + FACTS] = np.array(facts, dtype=np.float32)
    rows[:, -1] = 1
    return _Questions(rows, used)


def train(
    questions: Sequence[str],
    passed: NDArray[np.bool_],
    *,
    seed: int,
    votes: int = VOTES,
    on_step: Callable[[float], bool] = lambda share: True,
) -> Weights:
    """``passed`` has a row for each question and a column for each model. ``on_step`` hears
    how much is done, and says whether to go on."""
    with threadpool_limits(_THREADS, user_api="blas"):
        found, right = _read(questions), passed.astype(np.float32)
        held_back = _choose_held_back(found.rows, right, seed, lambda done: on_step(done * 0.6))
        draws = np.random.default_rng(seed).multinomial(
            len(questions), np.full(len(questions), 1 / len(questions)), size=votes
        )
        counts = np.tile(draws.T.astype(np.float32), (1, right.shape[1]))
        learned, starts = _fit(
            found.rows,
            np.repeat(right, votes, axis=1),
            counts,
            np.full(counts.shape[1], held_back, dtype=np.float32),
            lambda done: on_step(0.6 + done * 0.4),
        )
        return _pack(learned, starts, found.used)


def _choose_held_back(
    rows: Numbers, right: Numbers, seed: int, on_step: Callable[[float], bool]
) -> float:
    """By the cases that were left out of each try, for all models together."""
    cases, models = right.shape
    fold = np.random.default_rng(seed + 1).permutation(cases) % _FOLDS
    tries = [(at, value) for value in HELD_BACK for at in range(_FOLDS)]
    counts = np.stack([(fold != at).astype(np.float32) for at, _ in tries], axis=1)
    learned, starts = _fit(
        rows,
        np.tile(right, (1, len(tries))),
        np.repeat(counts, models, axis=1),
        np.repeat(np.array([value for _, value in tries], dtype=np.float32), models),
        on_step,
    )
    said = rows @ learned + starts
    truth = np.tile(right, (1, len(tries)))
    loss = np.logaddexp(0, said) - truth * said
    left_out = np.repeat(1 - counts, models, axis=1)
    each = (loss * left_out).sum(axis=0).reshape(len(HELD_BACK), -1).sum(axis=1)
    return HELD_BACK[int(np.argmin(each))]


def _fit(
    rows: Numbers,
    right: Numbers,
    counts: Numbers,
    held_back: Numbers,
    on_step: Callable[[float], bool],
) -> tuple[Numbers, Numbers]:
    """All columns at once, with Nesterov's accelerated gradient. Each one has its own draw of
    the cases in ``counts``. Without evidence, a question gets the share of good answers that
    the model has overall."""
    total = counts.sum(axis=0)
    share = ((right * counts).sum(axis=0) + 0.5) / (total + 1)
    starts = np.log(share / (1 - share)).astype(np.float32)
    penalty = held_back / total
    # A fourth of the largest eigenvalue is the steepest that this loss can be.
    step = 1 / (_LONGEST_SQUARED / 4 + penalty)
    learned = ahead = np.zeros((rows.shape[1], right.shape[1]), dtype=np.float32)
    speed = 1.0
    for number in range(_MOST_STEPS):
        if number % 10 == 0 and not on_step(number / _MOST_STEPS):
            raise StoppedError
        said = 1 / (1 + np.exp(-np.clip(rows @ ahead + starts, -30, 30)))
        slope = rows.T @ ((said - right) * counts / total) + penalty * ahead
        new = (ahead - step * slope).astype(np.float32)
        next_speed = (1 + np.sqrt(1 + 4 * speed**2)) / 2
        change = new - learned
        ahead = (new + (speed - 1) / next_speed * change).astype(np.float32)
        learned, speed = new, float(next_speed)
        if float(np.abs(change).max()) < _SMALL_STEP:
            break
    return learned, starts


def _pack(learned: Numbers, starts: Numbers, used: NDArray[np.int64]) -> Weights:
    """One byte for each weight is fine enough, and keeps the settings of the gateway small."""
    of_words = learned[: len(used)]
    scales = np.maximum(np.abs(of_words).max(axis=0, initial=0) / 127, 1e-9)
    small = np.zeros((WORD_NUMBERS, learned.shape[1]), dtype=np.int8)
    small[used] = np.rint(of_words / scales).astype(np.int8)
    return Weights(
        words=base64.b64encode(small.tobytes()).decode(),
        scales=tuple(float(value) for value in scales),
        starts=tuple(float(value) for value in starts + learned[-1]),
        facts=tuple(
            tuple(float(value) for value in column) for column in learned[len(used) : -1].T
        ),
    )
