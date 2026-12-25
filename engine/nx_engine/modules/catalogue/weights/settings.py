"""Reads `config.json` and the tokenizer files: may the model be used, and what does it say?"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any

from nx_engine.contracts.catalogue import ModelGap
from nx_engine.modules.catalogue.weights.choice import CONFIG, TOKENIZERS
from nx_engine.modules.catalogue.weights.problems import ModelFilesError, NotSafeError

_CONTEXT = ("max_position_embeddings", "seq_length", "n_positions")
_WAYS_TO_COMPUTE = ("attn_implementation", "experts_implementation")


@dataclass(frozen=True, slots=True, kw_only=True)
class Shape:
    """The numbers of `config.json` that the catalogue keeps. None means that it does not say."""

    name: str
    context_length: int | None
    layers: int | None
    hidden_size: int | None
    attention_heads: int | None
    key_value_heads: int | None
    intermediate_size: int | None
    vocabulary_size: int | None
    experts: bool = False
    """A mixture of experts uses only a part of its parameters for each token."""


@dataclass(frozen=True, slots=True)
class KnownTypes:
    """The kinds of model that the training software can load with its own code."""

    transformers: str
    """The version of the library that this list is from."""

    write_text: frozenset[str]
    others: frozenset[str]


@cache
def known_types() -> KnownTypes:
    file = resources.files("nx_engine.modules.catalogue").joinpath("data", "model_types.json")
    data = json.loads(file.read_text("utf-8"))
    return KnownTypes(
        data["transformers"], frozenset(data["write_text"]), frozenset(data["others"])
    )


def check_settings(config: Mapping[str, Any], *, embedding: bool = False) -> Shape:
    """Raise when the model needs code of its own, or when nothing here can load it."""
    if not config:
        raise ModelFilesError(f"The model has no usable “{CONFIG}”, so nothing can load it.")
    kind = config.get("model_type")
    known = known_types()
    if kind in known.others and not embedding:
        raise ModelFilesError(
            f"This model does not write text, so it cannot be tuned here. Its type is “{kind}”.",
            next_step="Choose a language model.",
        )
    if kind not in known.write_text | known.others:
        if "auto_map" in config:
            raise NotSafeError(
                "This model needs its own program code to run, and the app never runs code that "
                "comes with a model.",
                next_step="Choose a model that the Transformers library knows without extra code.",
            )
        named = f"“{str(kind)[:60]}”" if kind else "not named"
        raise ModelFilesError(
            f"The training software does not know this kind of model. Its type is {named}.",
            next_step="Choose another model, or try again after the next update of the app.",
        )
    for name, value in _walk(config):
        # `transformers` loads a package with code from this repository when the name has a slash.
        if name.lstrip("_").startswith(_WAYS_TO_COMPUTE) and "/" in str(value):
            raise NotSafeError(
                f"The settings of this model name program code at another place: {str(value)[:80]}."
            )
    inner = config.get("text_config")
    text: Mapping[str, Any] = inner if isinstance(inner, dict) else config

    def number(*names: str) -> int | None:
        for part in (text, config):
            for name in names:
                if type(part.get(name)) is int and part[name] > 0:
                    return int(part[name])
        return None

    names = config.get("architectures")
    return Shape(
        name=str(names[0]) if isinstance(names, list) and names else str(kind),
        context_length=number(*_CONTEXT),
        layers=number("num_hidden_layers", "n_layer"),
        hidden_size=number("hidden_size", "n_embd"),
        attention_heads=number("num_attention_heads", "n_head"),
        key_value_heads=number("num_key_value_heads", "num_attention_heads", "n_head"),
        intermediate_size=number("intermediate_size", "n_inner"),
        vocabulary_size=number("vocab_size"),
        experts=any("experts" in name and value for name, value in _walk(config)),
    )


def _walk(value: Any, name: str = "") -> Iterator[tuple[str, Any]]:
    """Every setting at every depth. A value inside a group keeps the name of the group too."""
    if isinstance(value, dict):
        for key, inner in value.items():
            implementation = name.lstrip("_").startswith(_WAYS_TO_COMPUTE)
            yield from _walk(inner, name if implementation else str(key))
    elif isinstance(value, list):
        for inner in value:
            yield from _walk(inner, name)
    else:
        yield name, value


def gaps(names: frozenset[str], tokenizer_settings: Mapping[str, Any]) -> tuple[ModelGap, ...]:
    """What the model lacks for training. Without it the text cannot be turned into tokens."""
    found = []
    if not names.intersection(TOKENIZERS) and not {"vocab.json", "merges.txt"} <= names:
        found.append(ModelGap.TOKENIZER)
    has_template = bool(tokenizer_settings.get("chat_template")) or any(
        name.startswith(("chat_template.", "additional_chat_templates/")) for name in names
    )
    if not has_template:
        found.append(ModelGap.CHAT_TEMPLATE)
    return tuple(found)
