"""How much memory a model needs, and how exact its weights are on this computer."""

from __future__ import annotations

import io
import json
from dataclasses import replace

import pytest
from nx_engine.contracts.compute import Gpu, GpuVendor, Machine, OperatingSystem
from nx_engine.contracts.serving import NotEnoughMemoryError, NotSupportedError
from nx_engine.modules.serving.conversion import Precision
from nx_engine.modules.serving.sizes import (
    GB,
    choose,
    count_parameters,
    needed,
    read_shape,
)

QWEN3_8B = {
    # From https://huggingface.co/Qwen/Qwen3-8B/blob/main/config.json, see E15.1.md.
    "num_hidden_layers": 36,
    "hidden_size": 4096,
    "num_attention_heads": 32,
    "num_key_value_heads": 8,
    "head_dim": 128,
    "max_position_embeddings": 40_960,
}
SHAPE = read_shape(QWEN3_8B, 8_190_735_360)


def computer(memory: int, gpu: int | None = None) -> tuple[Machine, Gpu | None]:
    card = (
        Gpu(
            id="g",
            vendor=GpuVendor.NVIDIA,
            name="Sample GPU",
            memory_total_bytes=gpu * GB,
            can_serve=True,
        )
        if gpu
        else None
    )
    return Machine(os=OperatingSystem.LINUX, memory_total_bytes=memory * GB), card


@pytest.mark.parametrize(
    ("memory", "gpu", "precision", "context", "on_gpu"),
    [
        (64, 24, Precision.FULL, 8192, True),
        (64, 16, Precision.Q8, 8192, True),
        (64, 12, Precision.Q4, 8192, True),
        (64, 6, Precision.Q8, 8192, False),  # The card is too small, the computer is not.
        (32, None, Precision.Q8, 8192, False),
        (16, None, Precision.Q4, 8192, False),
    ],
)
def test_the_most_exact_weights_that_fit(
    memory: int, gpu: int | None, precision: Precision, context: int, on_gpu: bool
) -> None:
    plan = choose(SHAPE, *computer(memory, gpu))
    assert (plan.precision, plan.context_tokens, plan.on_gpu) == (precision, context, on_gpu)


def test_the_free_memory_does_not_change_the_precision() -> None:
    """Otherwise a version could answer differently in production than in its evaluation."""
    machine, gpu = computer(64, 24)
    assert gpu is not None
    busy = replace(gpu, memory_free_bytes=1 * GB)
    assert choose(SHAPE, machine, busy) == choose(SHAPE, machine, gpu)


def test_a_model_that_is_too_large_for_this_computer() -> None:
    with pytest.raises(NotEnoughMemoryError, match="too much for this computer"):
        choose(SHAPE, *computer(8))


def test_unknown_memory_gets_the_careful_choice() -> None:
    plan = choose(SHAPE, Machine(os=OperatingSystem.OTHER), None)
    assert (plan.precision, plan.on_gpu) == (Precision.Q8, False)


def test_the_parts_of_the_memory() -> None:
    """Checked by hand: 8.19 billion weights in 16 bits, and a cache of 2 × 8192 tokens."""
    weights = 8_190_735_360 * 2
    cache = 2 * 36 * 8 * 128 * 2 * 8192 * 2
    assert needed(SHAPE, Precision.FULL, 8192, 2) == GB // 2 + int((weights + cache) * 1.05)


def test_the_size_is_read_from_the_head_of_the_file() -> None:
    head = json.dumps(
        {
            "__metadata__": {"format": "pt"},
            "a": {"dtype": "F16", "shape": [3, 4], "data_offsets": [0, 24]},
            "b": {"dtype": "F16", "shape": [5], "data_offsets": [24, 34]},
        }
    ).encode()
    assert count_parameters(io.BytesIO(len(head).to_bytes(8, "little") + head)) == 17
    with pytest.raises(NotSupportedError):
        count_parameters(io.BytesIO(b"\xff" * 20))


def test_models_that_see_pictures_describe_their_text_part_inside() -> None:
    assert read_shape({"text_config": QWEN3_8B, "hidden_size": 1}, 10).cache_values == 73_728
    with pytest.raises(NotSupportedError):
        read_shape({"hidden_size": 64}, 10)
