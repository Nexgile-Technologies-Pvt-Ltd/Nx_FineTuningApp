"""TRN-4 for every method and kind of adapter that a run file can name. #136, #122.

Models, rows and speeds here are made up. The counted steps are those of
docs/decisions/E14.9.md."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.compute import Estimate, FitResult, Workload
from nx_engine.contracts.datasets import Message, NewRow, RowKind, RowOrigin, RowPurpose, Split
from nx_engine.contracts.training import (
    Adapter,
    AdapterType,
    DatasetRef,
    Method,
    Reinforcement,
    RunFileError,
    Settings,
    Stage,
    parse_run_spec,
)
from nx_engine.modules.compute import memory, shapes
from nx_engine.modules.compute.estimates.measured import Speed

from .test_estimates import Desk, _apply, card, part

MB = 1024**2
START = 600
"""The most seconds before the first step. The rest of the time is for the tokens."""
SHAPES = json.loads((Path(__file__).parent / "counted_memory.json").read_text("utf-8"))["shapes"]


class Methods(Desk):
    def version(self, *rows: NewRow) -> str:
        version = self.datasets.create_draft(project_id="sample", name="Sample methods")
        self.datasets.add_rows(version.id, list(rows))
        return self.datasets.freeze(version.id).id

    def run(
        self,
        method: Method,
        *rows: NewRow,
        trains: AdapterType = AdapterType.LORA,
        written: Reinforcement | None = None,
        **settings: Any,
    ) -> dict[str, Any]:
        if method.compares:
            settings.setdefault("beta", 0.1)
        stage = Stage(
            method=method,
            dataset=DatasetRef(version_id=self.version(*rows), digest="0" * 64),
            settings=Settings(**({"max_length": 2048, "epochs": 1} | settings)),
            reinforcement=written,
        )
        return self.file(stage, adapter=Adapter(type=trains))

    def seconds(self, method: Method, *rows: NewRow, **settings: Any) -> int:
        """The time to learn from these rows when a token takes a thousandth of a second."""
        self.speed = Speed(low=1000, high=1000, basis="Sample speed")
        high = self.answer(self.run(method, *rows, **settings)).time.high_seconds
        assert high is not None
        return high - START


def _text(tokens: int, start: str = "") -> str:
    return start.ljust(int(tokens * 2.5), "x")


def _new(**values: Any) -> NewRow:
    return NewRow(origin=RowOrigin.IMPORT, split=Split.TRAIN, **values)


def chats(count: int, question: int, answer: int) -> list[NewRow]:
    return [
        _new(
            kind=RowKind.CHAT,
            messages=(
                Message(role="user", content=_text(question, f"Sample {n} ")),
                Message(role="assistant", content=_text(answer)),
            ),
        )
        for n in range(count)
    ]


def pairs(count: int, question: int, answer: int) -> list[NewRow]:
    return [
        _new(
            kind=RowKind.PREFERENCE,
            messages=(Message(role="user", content=_text(question, f"Sample {n} ")),),
            chosen=(Message(role="assistant", content=_text(answer, "Good ")),),
            rejected=(Message(role="assistant", content=_text(answer, "Bad ")),),
        )
        for n in range(count)
    ]


def plain(*lengths: int) -> list[NewRow]:
    return [
        _new(
            kind=RowKind.CHAT,
            messages=(Message(role="assistant", content=_text(size, f"Sample {n} ")),),
        )
        for n, size in enumerate(lengths)
    ]


# --- memory ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "parameters", "rows", "tokens", "saves_memory", "trains", "counted", "most"),
    [
        ("SmolLM2-135M", 134_515_008, 4, 512, True, AdapterType.LORA, 527, 0.05),
        ("SmolLM2-135M", 134_515_008, 4, 512, True, AdapterType.DORA, 534, 0.22),
        ("SmolLM2-135M", 134_515_008, 4, 512, True, AdapterType.NONE, 2269, 0.055),
        ("Qwen3-0.6B", 596_049_920, 2, 2048, True, AdapterType.LORA, 1863, 0.05),
        ("Qwen3-0.6B", 596_049_920, 2, 2048, True, AdapterType.DORA, 2141, 0.1),
        ("Qwen3-0.6B", 596_049_920, 2, 2048, True, AdapterType.NONE, 10_282, 0.05),
        ("Qwen3-0.6B", 596_049_920, 2, 2048, False, AdapterType.LORA, 9009, 0.05),
        ("Qwen3-0.6B", 596_049_920, 2, 2048, False, AdapterType.DORA, 14_393, 0.05),
        ("Qwen3-0.6B", 596_049_920, 2, 2048, False, AdapterType.NONE, 16_561, 0.055),
    ],
)
def test_the_formulas_agree_with_counted_steps_of_each_tuning(
    model: str,
    parameters: int,
    rows: int,
    tokens: int,
    saves_memory: bool,
    trains: AdapterType,
    counted: int,
    most: float,
) -> None:
    config = SHAPES[model] | {"architectures": ["LlamaForCausalLM"]}
    work = Workload(
        model=shapes.from_config(config, parameters),
        batch_size=rows,
        longest_tokens=tokens,
        adapter_rank=16,
        gradient_checkpointing=saves_memory,
    )
    parts = memory.training(work, small_scores=True, trains=trains)
    size = sum(one.bytes for one in parts if one.name != "overhead") / MB
    assert size == pytest.approx(counted, rel=most)
    assert size > 0.99 * counted, "too low is worse than too high"


def _parts(estimate: Estimate) -> set[str]:
    return {one.name for one in estimate.memory}


def test_every_weight_that_trains_needs_sixteen_bytes() -> None:
    desk = Methods(card(400, 500))
    rows = chats(20, 100, 900)
    lora = desk.answer(desk.run(Method.SFT, *rows))
    full = desk.answer(desk.run(Method.SFT, *rows, trains=AdapterType.NONE))
    parameters = desk.question(desk.run(Method.SFT, *rows)).shape.parameters
    assert "adapters" not in _parts(full)
    assert part(full, "weights") == part(full, "gradients") == 4 * parameters
    assert part(full, "optimiser") == 8 * parameters
    assert full.memory_bytes > 6 * lora.memory_bytes
    disk = {one.name: one.bytes for one in full.disk}
    # Two are kept, one is the best one, and one is being written.
    assert disk["checkpoints"] == 4 * 12 * parameters
    assert disk["result"] == 2 * parameters


def test_the_start_of_full_tuning_is_blocked_where_lora_fits() -> None:
    """Before, it counted as LoRA, and the run started and ended without memory."""
    desk = Methods(card(24, 24))
    rows = chats(20, 100, 900)
    assert desk.answer(desk.run(Method.SFT, *rows)).fit is FitResult.FITS
    file = desk.run(Method.SFT, *rows, trains=AdapterType.NONE)
    blocked = desk.answer(file)
    assert blocked.is_blocked
    assert blocked.suggestion is not None
    assert blocked.suggestion.changes == {"adapter.type": "lora"}
    assert "instead of all weights" in blocked.suggestion.text
    better = desk.answer(_apply(file, blocked.suggestion.changes))
    assert better.fit is FitResult.FITS
    assert better.memory_bytes == blocked.suggestion.memory_bytes


def test_dora_needs_more_for_a_step() -> None:
    desk = Methods(card(100, 100))
    rows = chats(20, 100, 900)
    lora = desk.answer(desk.run(Method.SFT, *rows))
    dora = desk.answer(desk.run(Method.SFT, *rows, trains=AdapterType.DORA))
    assert part(dora, "adapters") == part(lora, "adapters")
    assert part(dora, "activations") > 1.4 * part(lora, "activations")


def test_methods_that_compare_answers() -> None:
    desk = Methods(card(100, 100))
    rows = pairs(20, 100, 900)
    found = {
        method: desk.answer(desk.run(method, *rows))
        for method in (Method.DPO, Method.KTO, Method.ORPO)
    }
    # DPO and ORPO send both answers through the model together, and KTO one for each row.
    step = {method: part(one, "activations") for method, one in found.items()}
    assert step[Method.DPO] == step[Method.ORPO] > 1.8 * step[Method.KTO]

    def going_on(method: Method) -> Estimate:
        file = desk.run(method, *rows)
        file["start_from"] = {"run_id": "before", "adapter_digest": "sha256:" + "0" * 64}
        return desk.answer(file)

    # Only ORPO needs no copy of the adapter that it goes on from.
    assert "reference" in _parts(going_on(Method.DPO))
    assert "reference" in _parts(going_on(Method.KTO))
    assert "reference" not in _parts(going_on(Method.ORPO))


def test_reinforcement_writes_the_answers_of_a_step_together() -> None:
    desk = Methods(card(100, 100))
    rows = chats(20, 100, 3000)

    def ask(accumulation: int, **written: Any) -> Estimate:
        return desk.answer(
            desk.run(
                Method.GRPO,
                *rows,
                written=Reinforcement(**written),
                batch_size=2,
                gradient_accumulation=accumulation,
            )
        )

    few, many = ask(4, answers_per_question=8), ask(64, answers_per_question=8)
    # The answer of the row is only for the graders. The question and 512 new tokens count.
    formula = next(one.formula for one in few.memory if one.name == "activations")
    # With 12 for each message, which has a name and an end.
    assert "2 rows × 624 tokens" in formula, formula
    # Learning is the highest point of small steps, and writing that of large ones.
    assert "128 answers are written at the same time" in next(
        one.formula for one in many.memory if one.name == "activations"
    )
    assert part(many, "activations") > part(few, "activations")
    # 128 rows × 2 × 36 layers × 1,024 values × 2 bytes for each token.
    assert part(many, "activations") == 128 * 2 * 36 * 1024 * 2 * 624


# --- rows and time ---------------------------------------------------------


def test_only_the_rows_of_the_method_count() -> None:
    desk = Methods(card(100, 100))
    mixed = [*chats(10, 100, 400), *pairs(10, 100, 900), *plain(1500)]

    def longest(method: Method) -> int:
        return desk.question(desk.run(method, *mixed)).stages[0].work.longest_tokens

    # Each message has 12 tokens more for its name and its end.
    assert longest(Method.SFT) == 524
    assert longest(Method.DPO) == longest(Method.ORPO) == longest(Method.KTO) == 1024
    assert longest(Method.CONTINUED_PRETRAINING) == 1512


def test_a_dataset_without_rows_for_the_method_is_not_tiny() -> None:
    """The run will be refused for another reason. Until then the estimate counts all rows."""
    desk = Methods(card(100, 100))
    question = desk.question(desk.run(Method.SFT, *pairs(10, 100, 900)))
    lengths = question.stages[0].lengths
    assert lengths is not None and lengths.rows == 10 and lengths.longest == 1024


def test_both_answers_of_a_pair_take_time() -> None:
    desk = Methods(card(100, 100))
    one = desk.seconds(Method.SFT, *chats(100, 100, 900))
    for method in (Method.DPO, Method.ORPO, Method.KTO):
        both = desk.seconds(method, *pairs(100, 100, 900))
        assert both == pytest.approx(2 * one, abs=2), method


def test_a_conversation_is_a_good_answer_for_kto() -> None:
    desk = Methods(card(100, 100))
    question = desk.question(
        desk.run(Method.KTO, *pairs(10, 100, 900), *chats(5, 100, 400), *plain(50))
    )
    lengths = question.stages[0].lengths
    assert lengths is not None and lengths.rows == 25


def test_a_row_that_is_only_a_question_is_not_counted() -> None:
    desk = Methods(card(100, 100))
    question = _new(
        kind=RowKind.CHAT,
        purpose=RowPurpose.QUESTION,
        messages=(Message(role="user", content=_text(700, "Sample ")),),
    )
    written = {Method.GRPO: Reinforcement(max_answer_tokens=100)}
    for method in (Method.SFT, Method.KTO, Method.GRPO):
        run = desk.run(method, *chats(10, 100, 400), question, written=written.get(method))
        lengths = desk.question(run).stages[0].lengths
        assert lengths is not None and lengths.rows == 10, method
        assert lengths.longest < 700


def test_a_long_text_becomes_several_rows() -> None:
    desk = Methods(card(100, 100))
    short = desk.seconds(Method.CONTINUED_PRETRAINING, *plain(*[1012] * 100))
    long = desk.seconds(Method.CONTINUED_PRETRAINING, *plain(*[10_000] * 10), max_length=1024)
    assert long == pytest.approx(short, rel=0.03)
    # 10 rows for each text, two in a batch and 8 batches in a step: 7 steps, and not 1.
    file = desk.run(
        Method.CONTINUED_PRETRAINING, *plain(*[10_000] * 10), max_length=1024, max_steps=1
    )
    first = desk.answer(file).time.high_seconds
    assert first is not None and first - START == pytest.approx(long / 7, abs=2)


def test_reinforcement_learns_from_what_it_writes() -> None:
    desk = Methods(card(100, 100))
    desk.speed = Speed(low=1000, high=1000, basis="Sample speed")
    file = desk.run(
        Method.GRPO,
        *chats(50, 100, 3000),
        written=Reinforcement(answers_per_question=4, max_answer_tokens=1000),
        batch_size=4,
        gradient_accumulation=2,
    )
    time = desk.answer(file).time
    # 50 questions × 4 answers of 250 to 1,000 tokens.
    assert (time.low_seconds, time.high_seconds) == (10 + 50, START + 200)
    # 8 rows in a step are 2 questions, so there are 25 steps.
    time = desk.answer(_apply(file, {"stages.0.settings.max_steps": 5})).time
    assert time.high_seconds == START + 200 / 5


def test_a_teacher_reads_the_questions_and_the_answers() -> None:
    desk = Methods(card(100, 100))
    desk.speed = Speed(low=1000, high=1000, basis="Sample speed")
    file = desk.run(Method.SFT, *chats(50, 188, 3000), batch_size=4, gradient_accumulation=16)
    file["stages"][0] |= {
        "method": "distil_on_policy",
        "teacher": {"model": file["base_model"], "longest_answer": 1000},
    }
    answer = desk.answer(file)
    # 50 questions of up to 200 tokens, with answers of up to 1,000. That of the row is not used.
    assert answer.time.high_seconds == START + 50 * 1.2
    step = next(one.formula for one in answer.memory if one.name == "activations")
    assert "4 rows × 1200 tokens" in step or "64 answers are written" in step, step
    assert part(answer, "teacher") == part(answer, "weights")


# --- the smallest change ---------------------------------------------------


@pytest.mark.parametrize(
    ("method", "rows", "settings"),
    [
        (Method.KTO, pairs(20, 1000, 3000), {"batch_size": 8, "gradient_accumulation": 1}),
        (Method.ORPO, pairs(20, 1000, 3000), {"batch_size": 4}),
        (Method.GRPO, chats(20, 3000, 100), {"batch_size": 8, "gradient_accumulation": 2}),
        (Method.CONTINUED_PRETRAINING, plain(*[9000] * 5), {"batch_size": 4}),
    ],
)
@pytest.mark.parametrize("trains", list(AdapterType))
def test_each_suggested_change_is_allowed_and_fits(
    method: Method, rows: Sequence[NewRow], settings: dict[str, Any], trains: AdapterType
) -> None:
    if method.needs_reference and trains is AdapterType.NONE:
        return  # The run file does not allow it.
    found = set()
    for free in (6, 8, 10, 13, 18, 22, 30):
        desk = Methods(card(free, 32))
        file = desk.run(method, *rows, trains=trains, max_length=4096, **settings)
        blocked = desk.answer(file)
        if blocked.suggestion is None:
            continue
        changed = _apply(file, blocked.suggestion.changes)
        try:
            parse_run_spec(changed)
        except RunFileError as error:
            pytest.fail(f"{free} GB: {blocked.suggestion}: {error.detail}")
        better = desk.answer(changed)
        assert not better.is_blocked, blocked.suggestion
        assert better.memory_bytes == blocked.suggestion.memory_bytes
        found |= set(blocked.suggestion.changes)
    assert found, "no change was tried"
