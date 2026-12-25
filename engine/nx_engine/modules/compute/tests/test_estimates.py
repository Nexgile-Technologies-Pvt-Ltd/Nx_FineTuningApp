"""TRN-4: memory, disk, time and cost before a run, and the block. #136.

Models, rows and speeds here are made up. The counted memory is in counted_memory.json,
made with count_training_memory.py."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.catalogue import Fact, ModelArchitecture, ModelEntry
from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    Estimate,
    FitResult,
    Gpu,
    GpuVendor,
    Machine,
    Method,
    ModelShape,
    OperatingSystem,
    Workload,
    price_name,
)
from nx_engine.contracts.datasets import Message, NewRow, RowKind, RowOrigin, Split
from nx_engine.contracts.pricing import GpuPrice, PurchasePath
from nx_engine.contracts.training import (
    BaseModelRef,
    Checkpoints,
    DatasetRef,
    Precision,
    RunSpec,
    Settings,
    Stage,
    Target,
    TargetKind,
    Teacher,
    parse_run_spec,
)
from nx_engine.contracts.training import Method as StageMethod
from nx_engine.fakes.catalogue import FakeCatalogue, make_model
from nx_engine.fakes.datasets import FakeDatasets
from nx_engine.fakes.pricing import SAMPLE_NOW, FakePricing
from nx_engine.modules.compute import memory, shapes
from nx_engine.modules.compute.estimates.calculate import Calculator, Computer
from nx_engine.modules.compute.estimates.measured import Speed
from nx_engine.modules.compute.estimates.questions import Question, Reader
from nx_engine.modules.compute.estimates.texts import count

GIB = 1024**3
COUNTED = json.loads((Path(__file__).parent / "counted_memory.json").read_text("utf-8"))
MODEL = "sample-8b"
QWEN_8B = ModelArchitecture(
    name="Qwen3ForCausalLM",
    layers=36,
    hidden_size=4096,
    attention_heads=32,
    key_value_heads=8,
    intermediate_size=12_288,
    vocabulary_size=151_936,
    source_url="https://example.com/sample",
    read_on=date(2026, 12, 25),
)


def card(free: float | None = 22.0, total: float = 24.0, **values: Any) -> Gpu:
    usual: dict[str, Any] = {
        "id": "GPU-sample",
        "vendor": GpuVendor.NVIDIA,
        "name": "NVIDIA GeForce RTX 4090",
        "memory_total_bytes": int(total * GIB),
        "memory_free_bytes": None if free is None else int(free * GIB),
        "can_train": True,
        "can_serve": True,
    }
    return Gpu(**(usual | values))


class Desk:
    """A computer with a sample model and a sample dataset."""

    def __init__(self, gpu: Gpu | None = None, **machine: Any) -> None:
        values: dict[str, Any] = {
            "os": OperatingSystem.LINUX,
            "memory_total_bytes": 64 * GIB,
            "memory_free_bytes": 48 * GIB,
            "disk_free_bytes": 500 * GIB,
        }
        self.gpu = gpu or card()
        self.machine = Machine(**(values | machine))
        self.catalogue = FakeCatalogue([self.model()])
        self.datasets = FakeDatasets()
        self.pricing = FakePricing()
        self.speed: Speed | None = None
        self.reader = Reader(lambda: self.catalogue, lambda: self.datasets)

    @staticmethod
    def model(**values: Any) -> ModelEntry:
        entry = make_model(MODEL, parameters=8_190_735_360)
        changes: dict[str, Any] = {"architecture": QWEN_8B} | values
        return replace(entry, **changes)

    def rows(self, *lengths: int, kind: RowKind = RowKind.CHAT) -> str:
        """A version whose answers have about this many tokens."""
        version = self.datasets.create_draft(project_id="sample", name=f"Sample {lengths[:3]}")
        self.datasets.add_rows(version.id, [_row(n, size, kind) for n, size in enumerate(lengths)])
        return self.datasets.freeze(version.id).id

    def spec(self, version_id: str, **changes: Any) -> dict[str, Any]:
        settings = Settings(**({"max_length": 4096} | changes))
        stage = Stage(
            method=StageMethod.SFT,
            dataset=DatasetRef(version_id=version_id, digest="0" * 64),
            settings=settings,
        )
        return self.file(stage)

    @staticmethod
    def file(*stages: Stage, **values: Any) -> dict[str, Any]:
        spec = RunSpec(
            name="Sample run",
            base_model=BaseModelRef(id=MODEL, commit="0" * 40),
            stages=stages,
            **({"target": Target(kind=TargetKind.LOCAL_NVIDIA)} | values),
        )
        return spec.model_dump(mode="json", by_alias=True)

    def question(self, file: Mapping[str, Any], folder: Path | None = None) -> Question:
        found = self.reader.of_run(parse_run_spec(dict(file)), folder)
        assert found is not None
        return found

    def answer(self, asked: Mapping[str, Any] | Workload) -> Estimate:
        question = (
            self.reader.of_workload(asked) if isinstance(asked, Workload) else self.question(asked)
        )
        calculator = Calculator(
            lambda: self.pricing, lambda question, device: self.speed, lambda: SAMPLE_NOW
        )
        computer = Computer(target_id=LOCAL_TARGET_ID, machine=self.machine, gpu=self.gpu)
        return calculator.estimate(question, computer)


def _row(number: int, tokens: int, kind: RowKind) -> NewRow:
    # The high count is 2.5 letters for one token.
    answer = Message(role="assistant", content=f"{number} ".ljust(int(tokens * 2.5), "x"))
    is_chat = kind is RowKind.CHAT
    ask = Message(role="user", content=f"Sample question {number}")
    return NewRow(
        kind=kind,
        origin=RowOrigin.IMPORT,
        split=Split.TRAIN,
        messages=(ask, answer) if is_chat else (ask,),
        chosen=() if is_chat else (answer,),
        rejected=() if is_chat else (Message(role="assistant", content="Sample"),),
    )


def part(estimate: Estimate, name: str) -> int:
    return next(p.bytes for p in estimate.memory if p.name == name)


# --- the formulas ----------------------------------------------------------


@pytest.mark.parametrize("case", COUNTED["counts"], ids=lambda case: f"{case['model']}-{case}")
def test_the_formulas_agree_with_counted_steps(case: Mapping[str, Any]) -> None:
    """Published in docs/decisions/E15.4.md: the largest error is 6 %."""
    config = COUNTED["shapes"][case["model"]] | {"architectures": ["LlamaForCausalLM"]}
    shape = shapes.from_config(config, case["weights"] // 2)
    work = Workload(
        model=shape,
        batch_size=case["rows"],
        longest_tokens=case["tokens"],
        adapter_rank=case.get("rank", 16),
        gradient_checkpointing=case.get("checkpointing", True),
    )
    parts = {p.name: p.bytes for p in memory.training(work, small_scores=case.get("triton", True))}
    assert parts["weights"] == pytest.approx(case["weights"], rel=0.001)
    assert parts["adapters"] == case["adapters"]
    assert parts["activations"] == pytest.approx(case["activations"], rel=0.06)


def test_every_part_has_a_formula_with_numbers() -> None:
    estimate = Desk().answer(Workload(model=shapes.REFERENCE_SHAPES[3], weight_bits=4))
    assert {p.name for p in estimate.memory} == {
        "weights",
        "adapters",
        "gradients",
        "optimiser",
        "activations",
        "overhead",
    }
    for one in (*estimate.memory, *estimate.disk):
        assert one.label and one.formula
    assert estimate.memory_bytes == sum(p.bytes for p in estimate.memory)
    formula = next(p.formula for p in estimate.memory if p.name == "weights")
    assert "4.125 bits ÷ 8" in formula


# --- fits, may not fit, does not fit ---------------------------------------


def test_a_word_table_that_is_twice_in_the_files_is_loaded_once() -> None:
    """Found on a real Mac: Qwen3-0.6B took 1.1 GB, and the estimate said 1.4 GB."""
    smallest, larger = shapes.REFERENCE_SHAPES[0], shapes.REFERENCE_SHAPES[2]
    table = 151_936 * 1024
    for bits in (16, 4):
        twice = memory.weights(smallest, bits, label="Weights").bytes
        once = replace(smallest, parameters=smallest.parameters - table)
        assert twice == memory.weights(once, bits, label="Weights").bytes
    # Qwen3-4B has one table too, and its files have it once.
    assert memory.weights(larger, 16, label="Weights").bytes == larger.parameters * 2
    # llama.cpp gets both, because the conversion copies them (conversion/qwen.py).
    assert "0.75 billion" in memory.chat(smallest)[0].formula


def test_within_ten_per_cent_of_the_limit_it_may_not_fit() -> None:
    work = Workload(model=shapes.REFERENCE_SHAPES[3], weight_bits=4)
    size = Desk().answer(work).memory_bytes

    def fit(free: float) -> FitResult:
        return Desk(card(free / GIB)).answer(work).fit

    assert fit(size / 0.89) is FitResult.FITS
    assert fit(size / 0.91) is FitResult.MAY_NOT_FIT
    assert fit(size + GIB / 100) is FitResult.MAY_NOT_FIT
    assert fit(size - GIB / 100) is FitResult.DOES_NOT_FIT


def test_free_memory_counts_and_not_the_total() -> None:
    work = Workload(model=shapes.REFERENCE_SHAPES[3])
    assert Desk(card(23.5)).answer(work).fit is FitResult.FITS
    shared = Desk(card(6.0)).answer(work)
    assert shared.is_blocked
    assert shared.memory_limit_bytes == 6 * GIB
    assert "only 6.0 GB is free" in shared.headline


def test_memory_that_cannot_be_read_blocks_nothing() -> None:
    estimate = Desk(card(None)).answer(Workload(model=shapes.REFERENCE_SHAPES[3]))
    assert estimate.fit is FitResult.UNKNOWN
    assert not estimate.is_blocked
    assert "not known" in estimate.headline


def test_without_a_gpu_that_can_train() -> None:
    old = card(can_train=False, problem="The driver is too old.")
    for gpu in (old, None):
        desk = Desk()
        desk.gpu = gpu  # type: ignore[assignment]
        estimate = desk.answer(Workload(model=shapes.REFERENCE_SHAPES[3]))
        assert estimate.fit is FitResult.UNKNOWN
        assert estimate.warnings
    assert Desk(old).answer(Workload(model=shapes.REFERENCE_SHAPES[3])).warnings == (
        "The driver is too old.",
    )


def test_a_full_disk_blocks_the_run() -> None:
    desk = Desk(disk_free_bytes=5 * GIB)
    estimate = desk.answer(desk.spec(desk.rows(100)))
    assert estimate.is_blocked
    assert "disk" in estimate.headline
    names = [p.name for p in estimate.disk]
    assert names == ["model", "checkpoints", "result"]
    assert estimate.disk[0].bytes == 2 * 8_190_735_360


# --- the corner cases of the issue -----------------------------------------


def test_an_unknown_type_of_model_gets_a_careful_estimate_with_a_warning() -> None:
    known, unknown, bare = Desk(), Desk(), Desk()
    other = replace(QWEN_8B, name="SampleMysteryForCausalLM")
    unknown.catalogue = FakeCatalogue([Desk.model(architecture=other)])
    bare.catalogue = FakeCatalogue([Desk.model(architecture=None)])
    first = known.answer(known.spec(known.rows(100)))
    assert not first.warnings
    for desk in (unknown, bare):
        estimate = desk.answer(desk.spec(desk.rows(100)))
        assert estimate.memory_bytes > first.memory_bytes * 1.2
        assert "careful" in estimate.warnings[0]
        formula = next(p.formula for p in estimate.memory if p.name == "overhead")
        assert "type of model is not known" in formula


def test_a_mixture_of_experts_counts_as_unknown() -> None:
    desk = Desk()
    desk.catalogue = FakeCatalogue([Desk.model(active_parameters=Fact(value=1_000_000_000))])
    assert "careful" in desk.answer(desk.spec(desk.rows(100))).warnings[0]


def test_the_longest_row_counts_and_not_the_average() -> None:
    desk = Desk()
    even = desk.answer(desk.spec(desk.rows(*[300] * 50)))
    one_long = desk.answer(desk.spec(desk.rows(*[300] * 49, 3000)))
    all_long = desk.answer(desk.spec(desk.rows(*[3000] * 50)))
    assert part(one_long, "activations") > 5 * part(even, "activations")
    assert part(one_long, "activations") == pytest.approx(part(all_long, "activations"), rel=0.01)
    # Longer rows than the run allows are cut.
    cut = desk.answer(desk.spec(desk.rows(*[9000] * 5), max_length=1024))
    assert "1024 tokens" in next(p.formula for p in cut.memory if p.name == "activations")


def test_preference_tuning_adds_the_second_answer_and_the_reference() -> None:
    desk = Desk(card(40, 48))
    chat, pairs = desk.rows(1000), desk.rows(1000, kind=RowKind.PREFERENCE)

    def stage(method: StageMethod, version: str, beta: float | None = None) -> Stage:
        settings = Settings(max_length=2048, beta=beta)
        return Stage(
            method=method,
            dataset=DatasetRef(version_id=version, digest="0" * 64),
            settings=settings,
        )

    first = desk.answer(desk.file(stage(StageMethod.SFT, chat)))
    second = desk.answer(desk.file(stage(StageMethod.DPO, pairs, 0.1)))
    both = desk.answer(desk.file(stage(StageMethod.SFT, chat), stage(StageMethod.DPO, pairs, 0.1)))
    # Without an earlier adapter, the model itself is the reference.
    assert "reference" not in {p.name for p in second.memory}
    assert part(both, "reference") == part(both, "adapters") > 0
    assert part(second, "activations") > 1.8 * part(first, "activations")
    # The stages run one after the other, so the larger one counts and not the sum.
    assert part(both, "weights") == part(second, "weights")
    assert both.memory_bytes - second.memory_bytes < 1.1 * part(both, "reference")
    assert both.disk_bytes > second.disk_bytes


def test_a_teacher_on_the_same_card_is_added() -> None:
    student, teacher = shapes.REFERENCE_SHAPES[0], shapes.REFERENCE_SHAPES[3]
    alone = Desk().answer(Workload(model=student))
    beside = Desk().answer(Workload(model=student, teacher=teacher, teacher_bits=4))
    assert part(beside, "teacher") > 4 * GIB
    assert beside.memory_bytes > alone.memory_bytes + part(beside, "teacher")


def _with_teacher(desk: Desk, *, model: str = "sample-teacher", **changes: Any) -> dict[str, Any]:
    """On-policy distillation. The rows are questions, and the answers of the dataset count
    only as a guess of how long they are."""
    desk.catalogue = FakeCatalogue(
        [
            desk.model(),
            replace(desk.model(), id="sample-teacher"),
            make_model("odd", parameters=None),
        ]
    )
    stage = Stage(
        method=StageMethod.DISTIL_ON_POLICY,
        dataset=DatasetRef(version_id=desk.rows(*[1000] * 100), digest="0" * 64),
        settings=Settings(**({"max_length": 4096} | changes)),
        teacher=Teacher(model=BaseModelRef(id=model, commit="0" * 40), longest_answer=512),
    )
    return desk.file(stage)


def test_a_run_file_with_a_teacher_counts_both_models() -> None:
    desk = Desk(card(60.0))
    estimate = desk.answer(_with_teacher(desk))
    assert part(estimate, "teacher") == part(estimate, "weights")
    # Both models are not here yet, and both come before the run.
    disk = {one.name: one.bytes for one in estimate.disk}
    assert disk["teacher"] == disk["model"]
    question = desk.question(_with_teacher(desk))
    longest = question.stages[0].work.longest_tokens
    lengths = question.stages[0].lengths
    assert lengths is not None and longest == lengths.longest + 512


def test_both_models_do_not_fit_and_the_teacher_gets_smaller_first() -> None:
    desk = Desk(card(22.0))
    file = _with_teacher(desk, batch_size=1)
    blocked = desk.answer(file)
    assert blocked.fit is FitResult.DOES_NOT_FIT
    assert blocked.suggestion is not None
    assert "stages.0.teacher.weights_bits" in blocked.suggestion.changes
    better = desk.answer(_apply(file, blocked.suggestion.changes))
    assert better.memory_bytes == blocked.suggestion.memory_bytes <= 22 * GIB


def test_a_teacher_whose_size_nobody_knows_makes_the_whole_unknown() -> None:
    desk = Desk()
    file = _with_teacher(desk, model="odd")
    assert desk.reader.of_run(parse_run_spec(file)) is None


def test_rows_are_not_cut_below_the_answer_of_a_teacher() -> None:
    desk = Desk(card(16.0))
    file = _with_teacher(desk, batch_size=1)
    suggestion = desk.answer(file).suggestion
    cut = (suggestion.changes if suggestion else {}).get("stages.0.settings.max_length", 4096)
    assert isinstance(cut, int) and cut >= 2 * 512


# --- the smallest change ---------------------------------------------------


def _apply(file: Mapping[str, Any], changes: Mapping[str, object]) -> dict[str, Any]:
    changed: dict[str, Any] = json.loads(json.dumps(file))
    for path, value in changes.items():
        *way, last = path.split(".")
        place: Any = changed
        for name in way:
            place = place[int(name)] if isinstance(place, list) else place[name]
        assert last in place, path
        place[last] = value
    return changed


@pytest.mark.parametrize(
    ("free", "settings", "expected"),
    [
        (26.0, {"gradient_checkpointing": False}, {"stages.0.settings.gradient_checkpointing"}),
        (
            26.0,
            {"batch_size": 8, "gradient_accumulation": 2},
            {"stages.0.settings.batch_size", "stages.0.settings.gradient_accumulation"},
        ),
        (15.0, {"batch_size": 1}, {"precision.weights_bits"}),
        (9.0, {"batch_size": 1}, {"precision.weights_bits", "stages.0.settings.max_length"}),
    ],
)
def test_the_suggested_change_makes_the_run_fit(
    free: float, settings: Mapping[str, Any], expected: set[str]
) -> None:
    desk = Desk(card(free))
    file = desk.spec(desk.rows(*[4000] * 20), **settings)
    blocked = desk.answer(file)
    assert blocked.is_blocked, blocked.headline
    assert blocked.suggestion is not None
    assert set(blocked.suggestion.changes) == expected, blocked.suggestion
    # The changes are real fields of the run file, and with them the run starts.
    better = desk.answer(_apply(file, blocked.suggestion.changes))
    assert better.fit is FitResult.FITS, better.headline
    assert better.memory_bytes == blocked.suggestion.memory_bytes
    assert memory.text(better.memory_bytes) in blocked.suggestion.text


def test_a_smaller_batch_keeps_the_rows_in_one_step() -> None:
    desk = Desk(card(26))
    file = desk.spec(desk.rows(*[4000] * 20), batch_size=8, gradient_accumulation=2)
    suggestion = desk.answer(file).suggestion
    assert suggestion is not None
    settings = _apply(file, suggestion.changes)["stages"][0]["settings"]
    assert settings["batch_size"] * settings["gradient_accumulation"] == 16


def test_when_nothing_helps() -> None:
    estimate = Desk(card(3)).answer(Workload(model=shapes.REFERENCE_SHAPES[5]))
    assert estimate.is_blocked
    assert estimate.suggestion is None
    assert "No change of the settings" in estimate.headline


# --- chat ------------------------------------------------------------------


def test_a_chat_goes_to_the_processor_when_the_gpu_is_too_small() -> None:
    work = Workload(model=shapes.REFERENCE_SHAPES[3], method=Method.CHAT)
    assert "on the GPU" in Desk().answer(work).headline
    slow = Desk(card(3)).answer(work)
    assert slow.fit is FitResult.FITS
    assert "slower" in slow.headline
    assert slow.memory_limit_bytes == 48 * GIB
    assert Desk(card(3), memory_free_bytes=3 * GIB).answer(work).is_blocked


# --- time and cost ---------------------------------------------------------


def test_without_a_measurement_the_time_is_unknown() -> None:
    desk = Desk()
    estimate = desk.answer(desk.spec(desk.rows(*[500] * 20)))
    assert estimate.time.low_seconds is estimate.time.high_seconds is None
    assert "No run was measured on the NVIDIA GeForce RTX 4090" in estimate.time.basis
    assert estimate.cost.low_micros is None


def _priced(gpu: str) -> FakePricing:
    price = GpuPrice(
        id="01900000-0000-7000-8000-000000000699",
        path=PurchasePath.parse("own_gpu:local"),
        currency="EUR",
        starts_on=date(2026, 12, 1),
        read_on=date(2026, 12, 1),
        source_url="https://example.com/made-up-prices",
        source_note="Made-up sample price",
        gpu=gpu,
        hourly_micros=2_000_000,
    )
    return FakePricing(gpu_prices=[price])


@pytest.mark.parametrize("name", ["NVIDIA GeForce RTX 4090", "nvidia-geforce-rtx-4090"])
def test_time_and_cost_are_a_range(name: str) -> None:
    desk = Desk()
    desk.speed = Speed(low=1000, high=2000, basis="Sample speed")
    desk.pricing = _priced(name)
    file = desk.spec(desk.rows(*[1000] * 2000), epochs=3)
    estimate = desk.answer(file)
    low, high = estimate.time.low_seconds, estimate.time.high_seconds
    assert low is not None and high is not None
    # 2,000 rows × 3 epochs × 500 to 1,000 tokens.
    assert 1500 < low < 1700
    assert 6000 < high < 7000
    assert estimate.cost.low_micros == pytest.approx(low * 2_000_000 / 3600, abs=1)
    assert estimate.cost.high_micros == pytest.approx(high * 2_000_000 / 3600, abs=1)
    assert estimate.cost.currency == "EUR"
    assert "2.00 EUR per hour" in estimate.cost.basis
    # A limit on the steps shortens it: 2,000 rows are 125 steps, and 3 epochs 375.
    short = desk.answer(_apply(file, {"stages.0.settings.max_steps": 75}))
    assert short.time.low_seconds == pytest.approx(10 + (low - 10) / 5, abs=2)


def test_a_gpu_without_a_price() -> None:
    desk = Desk()
    desk.speed = Speed(low=1000, high=2000, basis="Sample speed")
    cost = desk.answer(desk.spec(desk.rows(100))).cost
    assert (cost.low_micros, cost.currency) == (None, None)
    assert cost.basis.startswith("Unknown.")


def test_the_name_of_a_gpu_in_the_price_book() -> None:
    assert price_name(card(name="NVIDIA H100 80GB HBM3")) == "nvidia-h100-80gb-hbm3"


# --- where the numbers come from -------------------------------------------


def test_the_files_of_the_model_count_more_than_the_catalogue(tmp_path: Path) -> None:
    header = json.dumps(
        {
            "__metadata__": {"format": "pt"},
            "a": {"dtype": "BF16", "shape": [1000, 2000], "data_offsets": [0, 4_000_000]},
            "b": {"dtype": "BF16", "shape": [500], "data_offsets": [4_000_000, 4_001_000]},
        }
    ).encode()
    file = tmp_path / "model.safetensors"
    file.write_bytes(len(header).to_bytes(8, "little") + header)
    config = {"architectures": ["Qwen3ForCausalLM"], "text_config": COUNTED["shapes"]["Qwen3-0.6B"]}
    (tmp_path / "config.json").write_text(json.dumps(config), encoding="utf-8")
    desk = Desk()
    question = desk.question(desk.spec(desk.rows(100)), tmp_path)
    assert question.shape.parameters == 2_000_500
    assert question.shape.head_size == 128
    assert question.model_is_here
    assert question.is_known
    (tmp_path / "config.json").write_text("not JSON", encoding="utf-8")
    assert desk.question(desk.spec(desk.rows(100)), tmp_path).shape.parameters == 8_190_735_360


def test_a_model_whose_size_nobody_knows() -> None:
    desk = Desk()
    desk.catalogue = FakeCatalogue([])
    assert desk.reader.of_run(parse_run_spec(desk.spec(desk.rows(100)))) is None


def test_a_dataset_that_is_gone() -> None:
    desk = Desk()
    estimate = desk.answer(desk.spec("no-such-version"))
    assert "4096 tokens" in next(p.formula for p in estimate.memory if p.name == "activations")
    assert "could not be read" in estimate.warnings[0]
    assert "tokens is not known" in estimate.time.basis


def test_a_very_large_dataset_is_not_read_to_the_end(monkeypatch: pytest.MonkeyPatch) -> None:
    from nx_engine.modules.compute.estimates import questions, texts

    monkeypatch.setattr(texts, "ROWS_READ", 10)
    monkeypatch.setattr(questions, "ROWS_READ", 10)
    desk = Desk()
    desk.speed = Speed(low=1000, high=1000, basis="Sample speed")
    file = desk.spec(desk.rows(*[1000] * 100), epochs=1)
    estimate = desk.answer(file)
    assert "only the first 10" in estimate.warnings[0]
    assert "4096 tokens" in next(p.formula for p in estimate.memory if p.name == "activations")
    assert estimate.time.high_seconds == pytest.approx(600 + 100, abs=10)


@pytest.mark.parametrize(
    ("text", "tokens"),
    [
        # Counted with the tokenizer of SmolLM2-135M-Instruct.
        ("The insured reports water damage in the kitchen after a pipe has burst.", 14),
        ("保険契約者は台所の水漏れを報告しています。", 39),
        ("Der Versicherte meldet einen Wasserschaden, nachdem ein Rohr geplatzt ist.", 27),
    ],
)
def test_letters_become_a_range_of_tokens(text: str, tokens: int) -> None:
    low, high = count([text])
    assert low - 4 <= tokens <= high


def test_checkpoints_are_counted() -> None:
    desk = Desk()
    stage = Stage(
        method=StageMethod.SFT,
        dataset=DatasetRef(version_id=desk.rows(100), digest="0" * 64),
        settings=Settings(),
    )

    def size(**values: Any) -> int:
        disk = desk.answer(desk.file(stage, **values)).disk
        return next(p.bytes for p in disk if p.name == "checkpoints")

    # Rank 16 on this model is 43.6 million parameters.
    assert size(checkpoints=Checkpoints(keep=1)) == 3 * 3 * 174_587_904
    assert size(checkpoints=Checkpoints(keep=3)) == 5 * 3 * 174_587_904
    assert size(checkpoints=Checkpoints(keep=1), precision=Precision(weights_bits=4)) == (
        3 * 3 * 174_587_904 // 2
    )


def test_a_plain_description_of_an_unknown_size() -> None:
    estimate = Desk().answer(Workload(model=ModelShape(parameters=8_000_000_000)))
    assert "knows only the size" in estimate.warnings[0]
