"""The loss of a step, without the scores of every word for every token at the same time.

For each token, a model gives a score to each word that it knows. Often these are more than
150,000 words. `nn.losses.cross_entropy` of a whole batch keeps them all, and their gradients too.
For small models that is more memory than everything else together. So the worker takes only the
tokens that count, `AT_ONCE` of them, calculates their loss and its gradients right away, and
forgets their scores before the next ones. The numbers stay the same.
"""

# MLX lives only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import mlx.core as mx
import mlx.nn as nn
from mlx.utils import tree_flatten, tree_map
from nx_trainer.rows import IGNORED

AT_ONCE = 256
"""Tokens (proposed). With 150,000 words that is about 0.5 GB."""
_WRAPPER = "language_model"
_BODIES = ("model", "transformer", "backbone")
"""What the types of MLX-LM call the part before the scores."""


def places_that_count(labels: Sequence[Sequence[int]]) -> list[int]:
    """Where the tokens are that have a label, counted through all rows. The first token of a row
    is never predicted. It is filled up with -1 to a multiple of `AT_ONCE`, because MLX compiles
    the step once for each size."""
    width = len(labels[0]) - 1
    places = [
        number * width + place
        for number, row in enumerate(labels)
        for place, label in enumerate(row[1:])
        if label != IGNORED
    ]
    return places + [-1] * (-len(places) % AT_ONCE)


def loss_of_answers(model: Any, ids: Any, labels: Any, share: Any, places: Any = None) -> Any:
    """`share` is the part of the whole step that one token makes up. Without `places`, all
    tokens are looked at."""
    wanted = labels[:, 1:].reshape(-1)
    if places is None:
        places = mx.arange(wanted.size)
    counts = places >= 0
    places = mx.maximum(places, 0)
    wanted = wanted[places]
    counts = counts & (wanted != IGNORED)
    wanted = mx.where(counts, wanted, 0)
    values, scores_of = _read(model, ids[:, :-1])
    values = values.reshape(-1, values.shape[-1])[places]
    tables = _outside_the_layers(model.trainable_parameters())
    known = mx.stop_gradient(values), tree_map(mx.stop_gradient, tables)

    def loss_of(values: Any, tables: Any, some: slice) -> Any:
        guesses = scores_of(tables, values[None])[0].astype(mx.float32)
        return (nn.losses.cross_entropy(guesses, wanted[some]) * counts[some]).sum() * share

    for_values: list[Any] = []
    total, for_tables = mx.array(0.0), tree_map(mx.zeros_like, tables)
    for start in range(0, places.size, AT_ONCE):
        some = slice(start, start + AT_ONCE)
        # MLX would begin with all parts at the same time. So each one waits for the one before.
        before = [total, *for_values[-1:], *_leaves(for_tables)]
        (part,) = mx.depends([known[0][some]], before)
        if not model.training:
            total = total + loss_of(part, known[1], some)
            continue
        loss, (of_values, of_tables) = mx.value_and_grad(loss_of, argnums=(0, 1))(
            part, known[1], some
        )
        total = total + loss
        for_values.append(of_values)
        for_tables = tree_map(mx.add, for_tables, of_tables)
    if model.training:
        # Adds nothing to the loss, and has the gradients that were calculated above.
        ways = [(values, mx.concatenate(for_values))]
        ways += zip(_leaves(tables), _leaves(for_tables), strict=True)
        path = sum(
            (value.astype(mx.float32) * mx.stop_gradient(gradient)).sum()
            for value, gradient in ways
        )
        total = mx.stop_gradient(total) + (path - mx.stop_gradient(path))
    return total


def _leaves(tree: Any) -> list[Any]:
    """The arrays of a tree, always in the same order."""
    return [value for _, value in tree_flatten(tree)]


def _read(model: Any, ids: Any) -> tuple[Any, Callable[[Any, Any], Any]]:
    """The values of the last layer, and the rest of the model, which makes scores of them."""
    text = model
    while _WRAPPER in text:
        text = text[_WRAPPER]
    name = next((name for name in _BODIES if name in text), None)
    call = type(text).__call__
    if name is not None:
        body = _Body(text[name])
        # The scores of this call are never calculated, because nobody asks for them.
        call(_With(text, name, body), ids)
        if body.values is not None:

            def scores_of(tables: Any, values: Any) -> Any:
                model.update(tables)
                return call(_With(text, name, _Body(text[name], values)), ids)

            return body.values, scores_of
    # A type that is built in another way: all scores at once, as MLX-LM does it.
    return model(ids), lambda _tables, scores: scores


class _With:
    """A model with another body. The model itself does not change."""

    def __init__(self, model: Any, name: str, body: Any) -> None:
        self._model = model
        setattr(self, name, body)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._model, name)


class _Body:
    """Remembers what the body gives, or gives these values at once."""

    def __init__(self, body: Any, values: Any = None) -> None:
        self._body = body
        self._is_known = values is not None
        self.values = values

    def __call__(self, *arguments: Any, **named: Any) -> Any:
        if not self._is_known:
            self.values = self._body(*arguments, **named)
        return self.values

    def __getattr__(self, name: str) -> Any:
        return getattr(self._body, name)


def _outside_the_layers(tree: Any) -> Any:
    """Without the lists, because the layers of a model are always in one."""
    if not isinstance(tree, dict):
        return tree
    kept = {
        name: _outside_the_layers(value)
        for name, value in tree.items()
        if not isinstance(value, list)
    }
    return {name: value for name, value in kept.items() if value != {}}


__all__ = ["loss_of_answers", "places_that_count"]
