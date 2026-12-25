"""Shapes of real models, for when only the number of parameters is known.

Read on 25 December 2026 from the `config.json` of each model on Hugging Face and
from the "safetensors" entry of its page. The links are in docs/decisions/E15.1.md.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from nx_engine.contracts.compute import ModelShape


def _qwen3(
    parameters: int, layers: int, hidden: int, heads: int, intermediate: int, tied: bool
) -> ModelShape:
    return ModelShape(
        parameters=parameters,
        layers=layers,
        hidden_size=hidden,
        attention_heads=heads,
        key_value_heads=8,
        intermediate_size=intermediate,
        vocabulary_size=151_936,
        head_size=128,
        ties_embeddings=tied,
        architecture="Qwen3ForCausalLM",
    )


REFERENCE_SHAPES: tuple[ModelShape, ...] = (
    _qwen3(751_632_384, 28, 1024, 16, 3072, True),
    _qwen3(2_031_739_904, 28, 2048, 16, 6144, True),
    _qwen3(4_022_468_096, 36, 2560, 32, 9728, True),
    _qwen3(8_190_735_360, 36, 4096, 32, 12_288, False),
    _qwen3(14_768_307_200, 40, 5120, 40, 17_408, False),
    _qwen3(32_762_123_264, 64, 5120, 64, 25_600, False),
    ModelShape(
        parameters=72_706_203_648,
        layers=80,
        hidden_size=8192,
        attention_heads=64,
        key_value_heads=8,
        intermediate_size=29_568,
        vocabulary_size=152_064,
        head_size=128,
        ties_embeddings=False,
        architecture="Qwen2ForCausalLM",
    ),
)

SIZE_NAMES: tuple[tuple[str, ModelShape], ...] = tuple(
    zip(("0.6B", "1.7B", "4B", "8B", "14B", "32B", "72B"), REFERENCE_SHAPES, strict=True)
)
"""The sizes in the table of the probe."""


CHECKED_TYPES = frozenset(
    {
        "GraniteForCausalLM",
        "LlamaForCausalLM",
        "Mistral3ForConditionalGeneration",
        "MistralForCausalLM",
        "Phi3ForCausalLM",
        "Qwen2ForCausalLM",
        "Qwen3ForCausalLM",
    }
)
"""Types whose layers have the parts that the formulas count: four tables for attention and
three for the rest. Others, such as mixtures of experts, get a careful estimate."""

HEAD_SIZES = {"Qwen3ForCausalLM": 128, "Mistral3ForConditionalGeneration": 128}
"""Where `head_dim` in the config.json is not hidden_size ÷ num_attention_heads."""


def is_known(shape: ModelShape) -> bool:
    return shape.architecture in CHECKED_TYPES and not missing_fields(shape)


def from_config(config: Mapping[str, object], parameters: int) -> ModelShape:
    """The shape from the config.json of a model. A model that also reads pictures keeps
    the numbers of its text part one level down."""
    inner = config.get("text_config")
    part = inner if isinstance(inner, Mapping) else config

    def number(name: str) -> int | None:
        value = part.get(name)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    names = config.get("architectures")
    ties = part.get("tie_word_embeddings", config.get("tie_word_embeddings"))
    return ModelShape(
        parameters=parameters,
        layers=number("num_hidden_layers"),
        hidden_size=number("hidden_size"),
        attention_heads=number("num_attention_heads"),
        key_value_heads=number("num_key_value_heads"),
        intermediate_size=number("intermediate_size"),
        vocabulary_size=number("vocab_size"),
        head_size=number("head_dim"),
        ties_embeddings=ties if isinstance(ties, bool) else None,
        architecture=str(names[0]) if isinstance(names, list) and names else None,
    )


def nearest(parameters: int) -> ModelShape:
    """The smallest reference that is at least this large, or the largest one.

    Rounding up keeps the estimate on the careful side.
    """
    for shape in REFERENCE_SHAPES:
        if shape.parameters >= parameters:
            return shape
    return REFERENCE_SHAPES[-1]


def missing_fields(shape: ModelShape) -> list[str]:
    needed = ("layers", "hidden_size", "attention_heads", "intermediate_size", "vocabulary_size")
    return [name for name in needed if getattr(shape, name) is None]


def complete(shape: ModelShape) -> ModelShape:
    """Fill what is missing from the nearest reference. Known values stay."""
    known = nearest(shape.parameters)
    heads = shape.attention_heads or known.attention_heads or 1
    hidden = shape.hidden_size or known.hidden_size or 1
    if shape.head_size is not None:
        head = shape.head_size
    elif shape.architecture in HEAD_SIZES:
        head = HEAD_SIZES[shape.architecture]
    elif shape.hidden_size is not None and shape.attention_heads is not None:
        head = shape.hidden_size // shape.attention_heads
    else:
        head = known.head_size or hidden // heads
    return replace(
        shape,
        layers=shape.layers or known.layers,
        hidden_size=hidden,
        attention_heads=heads,
        key_value_heads=shape.key_value_heads or shape.attention_heads or known.key_value_heads,
        intermediate_size=shape.intermediate_size or known.intermediate_size,
        vocabulary_size=shape.vocabulary_size or known.vocabulary_size,
        head_size=head,
        ties_embeddings=False if shape.ties_embeddings is None else shape.ties_embeddings,
    )
