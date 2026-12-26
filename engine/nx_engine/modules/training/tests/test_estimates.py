"""Memory, disk and time of the methods that `compute` does not know. The numbers are made up, and
only show what is added and what is taken away."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, cast

import pytest

from nx_engine.contracts.compute import (
    Compute,
    CostEstimate,
    Estimate,
    EstimatePart,
    FitResult,
    TimeEstimate,
)
from nx_engine.contracts.training import (
    Adapter,
    AdapterType,
    DatasetRef,
    Method,
    Precision,
    RunSpec,
    Settings,
    Stage,
)
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.training import sample_spec

from ..estimates import GB, _fit, estimate
from .test_prepare import PAIR, PLAIN, TALK, new_row, said, version_of

PARAMETERS = GB
"""So that one byte for each parameter is one GB."""


class NearCompute:
    """Answers as `compute` does, for the methods that it knows."""

    def __init__(self, limit: int | None = 40 * GB, disk_free: int = 1000 * GB) -> None:
        self.limit, self.disk_free = limit, disk_free
        self.asked: list[Any] = []

    def estimate(self, spec: Mapping[str, Any], target_id: str) -> Estimate:
        self.asked.append(spec)
        assert spec["adapter"]["type"] == "lora"
        assert {stage["method"] for stage in spec["stages"]} <= {"sft", "dpo"}
        bits, stage = spec["precision"]["weights_bits"], spec["stages"][0]
        rows = stage["settings"]["batch_size"] * (2 if stage["method"] == "dpo" else 1)
        sizes = {"weights": PARAMETERS * bits // 8, "adapters": GB // 8, "activations": rows * GB}
        if stage["method"] == "dpo" and (spec["start_from"] or len(spec["stages"]) > 1):
            sizes["reference"] = GB // 8
        sizes["overhead"] = GB // 2
        parts = [part(name, size) for name, size in sizes.items()]
        size = sum(sizes.values())
        return Estimate(
            target_id=target_id,
            fit=_fit(size, self.limit),
            headline="As compute says it.",
            memory=parts,
            memory_bytes=size,
            memory_limit_bytes=self.limit,
            disk=[part("model", 0), part("checkpoints", GB), part("result", GB // 4)],
            disk_bytes=GB + GB // 4,
            disk_free_bytes=self.disk_free,
            time=TimeEstimate(low_seconds=100, high_seconds=1000, basis="From 1 earlier run."),
            cost=CostEstimate(low_micros=100, high_micros=1000, currency="USD"),
        )


def part(name: str, size: int) -> EstimatePart:
    return EstimatePart(name=name, label=name, bytes=size, formula="made up")


def spec_of(
    *methods: Method,
    version: Any = None,
    kind: AdapterType = AdapterType.LORA,
    bits: int = 16,
    **settings: Any,
) -> RunSpec:
    ref = DatasetRef(
        version_id=version.id if version else "missing",
        digest=(version.digest if version else None) or "0" * 64,
    )
    stages = tuple(
        Stage(
            method=method,
            dataset=ref,
            settings=Settings(beta=0.1 if method.compares else None, **settings),
        )
        for method in methods
    )
    return RunSpec.model_validate(
        sample_spec()
        .model_copy(
            update={
                "stages": stages,
                "adapter": Adapter(type=kind),
                "precision": Precision(weights_bits=cast(Any, bits)),
            }
        )
        .model_dump(by_alias=True)
    )


def ask(compute: NearCompute, spec: RunSpec, datasets: FakeDatasets | None = None) -> Estimate:
    return estimate(cast(Compute, compute), datasets or FakeDatasets(), spec, "local")


def parts_of(found: Estimate) -> dict[str, float]:
    return {one.name: one.bytes / GB for one in found.memory}


def test_what_compute_knows_is_left_alone() -> None:
    compute = NearCompute()
    found = ask(compute, spec_of(Method.SFT, Method.DPO))
    assert found.headline == "As compute says it."
    assert len(compute.asked) == 1


def test_full_tuning_needs_16_bytes_for_each_parameter() -> None:
    found = ask(NearCompute(), spec_of(Method.SFT, kind=AdapterType.NONE, batch_size=2))
    sizes = parts_of(found)
    assert (sizes["weights"], sizes["gradients"], sizes["optimiser"]) == (4, 4, 8)
    assert "adapters" not in sizes
    assert sizes["activations"] == 3, "and one more, for the gradients of the word table"
    assert found.memory_bytes == sum(one.bytes for one in found.memory)
    assert found.fit is FitResult.FITS
    # Three kept, the best one and the one that is written, each with 12 bytes.
    disk = {one.name: one.bytes / GB for one in found.disk}
    count = spec_of(Method.SFT).checkpoints.keep + 2
    assert disk == {"model": 0, "checkpoints": 12 * count, "result": 2}


def test_full_tuning_is_refused_when_the_disk_is_too_small() -> None:
    compute = NearCompute(disk_free=20 * GB)
    found = ask(compute, spec_of(Method.SFT, kind=AdapterType.NONE))
    assert found.is_blocked
    assert "disk is too full" in found.headline
    assert "20.0 GB is free" in found.headline


def test_what_does_not_fit_gets_the_smallest_change_that_helps() -> None:
    compute = NearCompute(limit=10 * GB)
    found = ask(compute, spec_of(Method.SFT, kind=AdapterType.NONE, batch_size=2))
    assert found.is_blocked
    assert found.suggestion
    assert found.suggestion.changes == {"adapter.type": "lora"}
    assert "LoRA" in found.suggestion.text
    # In 16 bits even an adapter needs 4.6 GB, and in 8 bits nearly all of it.
    found = ask(NearCompute(limit=4 * GB), spec_of(Method.SFT, kind=AdapterType.NONE, batch_size=2))
    assert found.suggestion
    assert found.suggestion.changes["precision.weights_bits"] == 4
    assert ask(NearCompute(limit=GB), spec_of(Method.SFT, kind=AdapterType.NONE)).suggestion is None


def test_only_methods_with_a_reference_have_one() -> None:
    alone = {method: ask(NearCompute(), spec_of(method)) for method in (Method.KTO, Method.ORPO)}
    assert all("reference" not in parts_of(found) for found in alone.values())
    after = {
        method: ask(NearCompute(), spec_of(Method.SFT, method))
        for method in (Method.KTO, Method.ORPO)
    }
    assert parts_of(after[Method.KTO])["reference"] == 1 / 8
    assert "reference" not in parts_of(after[Method.ORPO])
    # A pair has two answers in the model at the same time, and a rated answer is alone.
    assert (
        parts_of(alone[Method.ORPO])["activations"]
        == 2 * parts_of(alone[Method.KTO])["activations"]
    )


def test_the_largest_stage_counts() -> None:
    found = ask(NearCompute(), spec_of(Method.CONTINUED_PRETRAINING, Method.ORPO, batch_size=3))
    assert parts_of(found)["activations"] == 6


def test_dora_needs_more_than_lora() -> None:
    lora, dora = (
        ask(NearCompute(), spec_of(Method.KTO, kind=kind))
        for kind in (AdapterType.LORA, AdapterType.DORA)
    )
    assert dora.memory_bytes > lora.memory_bytes
    assert (dora.time.high_seconds or 0) > 2 * (lora.time.high_seconds or 0)


def test_the_time_follows_the_rows_that_the_method_gets() -> None:
    datasets = FakeDatasets()
    pairs = version_of(datasets, *[PAIR] * 12)
    found = ask(NearCompute(), spec_of(Method.KTO, version=pairs), datasets)
    # A pair is two answers, and each is read three times more.
    assert (found.time.low_seconds, found.time.high_seconds) == (350, 4000)
    assert found.cost.high_micros == 4000
    assert "factor of 3.5 to 4.0" in found.time.basis
    half = version_of(datasets, *[TALK] * 6, *[PLAIN] * 6)
    found = ask(NearCompute(), spec_of(Method.CONTINUED_PRETRAINING, version=half), datasets)
    assert found.time.high_seconds == 500
    long = version_of(datasets, new_row(said("assistant", "word " * 6000)))
    spec = spec_of(Method.CONTINUED_PRETRAINING, version=long, max_length=1000)
    assert ask(NearCompute(), spec, datasets).time.high_seconds == pytest.approx(10_000, rel=0.02)


def test_a_model_of_unknown_size_stays_unknown() -> None:
    class Nothing(NearCompute):
        def estimate(self, spec: Mapping[str, Any], target_id: str) -> Estimate:
            return replace(super().estimate(spec, target_id), memory=(), fit=FitResult.UNKNOWN)

    assert ask(Nothing(), spec_of(Method.KTO)).fit is FitResult.UNKNOWN
