"""The memory of a run on a Mac, beside steps that MLX really made. #136.

`measure_mlx_memory.py` wrote both files. `counted_with_mlx.json` holds small models of many forms,
counted on a processor. `measured_on_a_mac.json` holds the sizes of real models on the GPU of a Mac.
All of them have random weights."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.compute import GpuVendor, ModelShape, OperatingSystem, Workload
from nx_engine.contracts.training import AdapterType
from nx_engine.modules.compute import memory, shapes

from .test_estimates import Desk, card, part

HERE = Path(__file__).parent
SMALL = json.loads((HERE / "counted_with_mlx.json").read_text("utf-8"))
REAL = json.loads((HERE / "measured_on_a_mac.json").read_text("utf-8"))


def _parameters(s: Mapping[str, Any]) -> int:
    """Llama and Qwen3 keep a few more for their norms, which are not worth counting here."""
    query = s["num_attention_heads"] * s["head_dim"]
    value = s["num_key_value_heads"] * s["head_dim"]
    layer = s["hidden_size"] * (2 * query + 2 * value + 3 * s["intermediate_size"])
    return int(s["num_hidden_layers"] * layer + s["vocab_size"] * s["hidden_size"])


def _estimate(
    case: Mapping[str, Any],
    shape: Mapping[str, Any],
    *,
    on_processor: bool = False,
    scores_in_parts: bool = True,
) -> dict[str, int]:
    """Without the software and the spare space, which these numbers do not hold either."""
    config = {**shape, "architectures": ["LlamaForCausalLM"]}
    work = Workload(
        model=shapes.from_config(config, _parameters(shape)),
        weight_bits=case.get("bits", 16),
        batch_size=case["rows"],
        longest_tokens=case["tokens"],
        adapter_rank=case.get("rank", 16),
        gradient_checkpointing=case.get("saves", True),
    )
    trains = AdapterType(case.get("type", "lora"))
    parts = memory.training_on_a_mac(
        work, trains=trains, on_processor=on_processor, scores_in_parts=scores_in_parts
    )
    return {p.name: p.bytes for p in parts if p.name != "overhead"}


@pytest.mark.parametrize(
    ("kind", "saves", "low", "high"),
    [
        ("lora", True, -0.15, 0.15),
        ("lora", False, -0.15, 0.15),
        ("dora", True, -0.2, 0.2),
        ("dora", False, -0.15, 0.15),
        ("none", True, -0.15, 0.4),
        ("none", False, -0.15, 0.25),
    ],
)
def test_the_formulas_agree_with_counted_steps(
    kind: str, saves: bool, low: float, high: float
) -> None:
    """Published in docs/decisions/E15.4.md."""
    errors = {}
    for number, case in enumerate(SMALL["cases"]):
        if (case["type"], case["saves"]) == (kind, saves):
            parts, counted = _estimate(case, case["shape"], on_processor=True), case["bytes"]
            if kind == "lora":  # DoRA has one more number for each row of a weight.
                assert parts["adapters"] == counted["adapter_bytes"]
            if kind != "none":
                # The norms, which stay in 16 bits.
                assert parts["weights"] == pytest.approx(counted["weights_bytes"], rel=0.05)
            errors[number] = sum(parts.values()) / counted["total_bytes"] - 1
    assert len(errors) >= 25
    print(f"{kind}, saves {saves}: {min(errors.values()):+.0%} to {max(errors.values()):+.0%}")
    assert low < min(errors.values()) and max(errors.values()) < high, errors


def _name(case: Mapping[str, Any]) -> str:
    return " ".join(
        str(value) for name, value in case.items() if name not in ("bytes", "process", "seconds")
    )


@pytest.mark.parametrize("scores_in_parts", [True, False], ids=["in parts", "at once"])
def test_the_formulas_agree_with_the_gpu_of_a_mac(scores_in_parts: bool) -> None:
    """The worker was measured before and after it takes the scores of the words in parts."""
    errors = {}
    for case in REAL["cases" if scores_in_parts else "cases_with_all_scores_at_once"]:
        shape, measured = REAL["shapes"][case["model"]], case["bytes"]
        parts = _estimate(case, shape, scores_in_parts=scores_in_parts)
        assert parts["weights"] == pytest.approx(measured["weights_bytes"], rel=0.002)
        errors[_name(case)] = sum(parts.values()) / measured["total_bytes"] - 1
    print("\n".join(f"{error:+.0%} {name}" for name, error in errors.items()))
    assert len(errors) >= 25
    assert min(errors.values()) > -0.2 and max(errors.values()) < 0.35, errors


def _mac(free: float = 20.0) -> Desk:
    gpu = card(free, 24.0, id="apple-0", vendor=GpuVendor.APPLE, name="Apple M4 Pro GPU")
    return Desk(gpu, os=OperatingSystem.MACOS)


def test_an_estimate_for_a_mac_uses_the_formulas_for_a_mac() -> None:
    desk = _mac()
    run = desk.spec(desk.rows(2000), max_length=2048, batch_size=1, gradient_accumulation=1)
    estimate = desk.answer(run)
    question = desk.question(run)
    work = question.stages[0].work
    assert estimate.memory_bytes == memory.total(memory.training_on_a_mac(work))
    assert any("on a Mac" in it for it in estimate.warnings)
    assert part(estimate, "adapters") == memory.adapter_parameters(work.model, 16) * 4


@pytest.mark.parametrize(("head", "grows"), [(128, 2.0), (256, 3.0)])
def test_long_texts_take_more_when_the_heads_are_wide(head: int, grows: float) -> None:
    """For these, MLX keeps a value for each pair of tokens and each head."""
    model = ModelShape(
        parameters=2_000_000_000,
        layers=18,
        hidden_size=2048,
        attention_heads=8,
        key_value_heads=1,
        head_size=head,
        intermediate_size=16_384,
        vocabulary_size=1000,
    )

    def step(tokens: int) -> int:
        work = Workload(model=model, longest_tokens=tokens)
        return next(p.bytes for p in memory.training_on_a_mac(work) if p.name == "activations")

    more = (step(16_384) - memory.MAC_AHEAD_BYTES) / (step(8192) - memory.MAC_AHEAD_BYTES)
    assert more == pytest.approx(grows, abs=0.1)
