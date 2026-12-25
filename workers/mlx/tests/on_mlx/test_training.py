"""Whole runs of the worker on the processor, with a tiny random model."""

# MLX lives only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import (
    Adapter,
    AdapterFormat,
    CheckpointEvent,
    CheckpointReason,
    ComputeFormat,
    ControlCommand,
    DeviceInfo,
    EndEvent,
    EndState,
    EventReader,
    ExitCode,
    MemoryEvent,
    Method,
    Precision,
    RowsEvent,
    RunFolder,
    StartEvent,
    StartFrom,
    StepEvent,
    Target,
    TargetKind,
    ValidationEvent,
    WarningEvent,
    clear_control,
    file_digest,
    read_record,
    write_control,
)
from nx_trainer.testing import chat, of, sample_rows

HERE = Path(__file__).parent
ROOT = HERE.parents[3]
PATHS = [ROOT / "engine", ROOT / "workers" / "trainer", ROOT / "workers" / "mlx"]


def fresh_process(code: str, *arguments: str, **more: str) -> str:
    """Runs Python in a process of its own, and gives what it printed."""
    paths = os.pathsep.join(str(path) for path in PATHS)
    done = subprocess.run(
        [sys.executable, "-c", code, *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=os.environ | {"PYTHONPATH": paths, "PYTHONIOENCODING": "utf-8"} | more,
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    return done.stdout


ANSWERS = """
import json, sys
import mlx_lm
from mlx_lm.sample_utils import make_sampler
model_dir, adapter_dir, questions = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
model, tokenizer = mlx_lm.load(model_dir, adapter_path=adapter_dir or None)
out = []
for question in questions:
    prompt = tokenizer.apply_chat_template(
        [{"role": "user", "content": question}], add_generation_prompt=True, tokenize=True,
        return_dict=False,
    )
    out.append(mlx_lm.generate(model, tokenizer, prompt, max_tokens=12, sampler=make_sampler(0)))
print(json.dumps(out))
"""


def answers(model: Path, adapter: Path | None, rows: list[dict[str, Any]]) -> list[str]:
    """What MLX-LM itself says with this adapter, as the chat on a Mac does."""
    questions = [row["messages"][0]["content"] for row in rows]
    out: list[str] = json.loads(
        fresh_process(ANSWERS, str(model), str(adapter or ""), json.dumps(questions))
    )
    return out


def losses(events: Any) -> list[float]:
    values = [event.loss for event in of(StepEvent, events)]
    assert None not in values
    return [value for value in values if value is not None]


def end_of(events: Any) -> EndEvent:
    end = events[-1]
    assert isinstance(end, EndEvent)
    return end


# The way through


def test_the_loss_falls_and_mlx_lm_can_use_the_adapter(
    mini: Path, make_run: Callable[..., RunFolder], train: Any
) -> None:
    rows = sample_rows(8)
    folder = make_run(rows, settings={"epochs": 45, "batch_size": 8})
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    values = losses(events)
    assert values[-1] < values[0] / 3
    adapter = folder.resolve(end_of(events).adapter or "")
    assert sorted(path.name for path in adapter.iterdir()) == [
        "adapter_config.json",
        "adapters.safetensors",
        "nx_adapter.json",
        "run_record.json",
    ]
    expected = [row["messages"][1]["content"] for row in rows]
    # It learned its rows by heart, and does not know them without the adapter.
    assert answers(mini, adapter, rows) == expected
    assert not set(answers(mini, None, rows)) & set(expected)


def test_the_loss_is_the_one_of_the_answer_tokens(
    mini: Path, make_run: Callable[..., RunFolder], train: Any, tokenizer: Any
) -> None:
    """The first loss is that of the untouched model, so it can be calculated by hand. Both
    answers of a conversation with two questions count, and no question does."""
    import mlx.core as mx
    from mlx_lm.utils import load_model

    rows = [chat("A sample question?", "Yes."), chat("Another one?", "A longer sample answer.")]
    rows[0]["messages"] += chat("And a second question?", "No, not this one.")["messages"]
    # Two batches of one row in one step: each token still counts the same.
    folder = make_run(
        rows,
        settings={"batch_size": 1, "gradient_accumulation": 2, "max_steps": 1, "max_length": 128},
    )
    _, events = train(folder)

    model, _ = load_model(mini)
    total, count, everything = 0.0, 0, 0.0
    for row in rows:
        text = tokenizer.apply_chat_template(row["messages"], tokenize=False)
        spans = []
        for message in row["messages"]:
            if message["role"] == "assistant":
                answer = message["content"] + "<|im_end|>"
                spans.append((text.index(answer), text.index(answer) + len(answer)))
        made = tokenizer(text, return_offsets_mapping=True, add_special_tokens=False)
        logits = model(mx.array([made["input_ids"]]))[0].astype(mx.float32)
        chances = logits - mx.logsumexp(logits, axis=-1, keepdims=True)
        for position, (begin, end) in enumerate(made["offset_mapping"]):
            if position == 0:
                continue
            loss = -chances[position - 1, made["input_ids"][position]].item()
            everything += loss
            if any(start <= begin and end <= stop for start, stop in spans):
                total += loss
                count += 1
    assert losses(events)[0] == pytest.approx(total / count, rel=0.01)
    assert losses(events)[0] != pytest.approx(everything / count, rel=0.01)
    assert of(RowsEvent, events)[0].answer_tokens == 2 * count  # also as validation rows


def test_the_record_and_the_events_say_what_happened(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    folder = make_run(settings={"epochs": 1}, seed=7)
    _, events = train(folder)
    assert of(StartEvent, events)[0].worker.startswith("nx_mlx ")
    assert len(of(ValidationEvent, events)) == 4
    record = read_record(folder)
    assert record is not None
    assert record.seed == 7
    assert record.environment.packages["mlx"] == "0.33.0"
    assert record.compute is ComputeFormat.BF16
    assert record.compute_estimate is not None
    assert record.tokens == of(StepEvent, events)[-1].tokens
    assert record.adapter is not None
    assert record.adapter.format is AdapterFormat.MLX
    assert record.adapter.digest == file_digest(
        folder.resolve(record.adapter.path) / "adapters.safetensors"
    )
    config = json.loads((folder.resolve(record.adapter.path) / "adapter_config.json").read_text())
    assert config["base_model"] == {"id": "sample/mini", "commit": "0" * 40}


def test_the_command_works_with_compiled_steps(
    mini: Path, make_run: Callable[..., RunFolder], train: Any
) -> None:
    """In a process of its own, as the runner starts it. Compiling changes nothing else."""
    settings = {"max_steps": 2, "batch_size": 8}
    start = """
import runpy, socket, sys
def watch(name, arguments):
    if name in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        print("CONNECTION", name)
sys.addaudithook(watch)
sys.argv = ["nx_mlx", "--run-dir", sys.argv[1], "--model-dir", sys.argv[2]]
try:
    runpy.run_module("nx_mlx", run_name="__main__")
except SystemExit as end:
    print("EXIT", int(end.code or 0))
"""
    compiled = make_run(sample_rows(8), name="compiled", settings=settings)
    out = fresh_process(start, str(compiled.path), str(mini), MLX_DISABLE_COMPILE="")
    assert out.strip() == "EXIT 0", "and it opens no connection"
    _, events = train(make_run(sample_rows(8), name="not compiled", settings=settings))
    assert losses(EventReader(compiled.events).read()) == pytest.approx(losses(events), rel=1e-3)


# Settings


def test_two_batches_added_up_are_like_one_twice_as_large(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    same = {"max_steps": 2}
    _, one = train(make_run(sample_rows(8), name="one", settings=same | {"batch_size": 8}))
    settings = same | {"batch_size": 4, "gradient_accumulation": 2}
    _, two = train(make_run(sample_rows(8), name="two", settings=settings))
    assert losses(one) == pytest.approx(losses(two), rel=1e-3)
    sizes = [[event.grad_norm for event in of(StepEvent, events)] for events in (one, two)]
    assert sizes[0] == pytest.approx(sizes[1], rel=0.02)


def test_gradient_checkpointing_changes_the_memory_and_not_the_result(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    results = []
    # First without, because the class of the model is changed for the whole process.
    for on in (False, True):
        settings = {"max_steps": 3, "gradient_checkpointing": on}
        _, events = train(make_run(name=f"checkpointing {on}", settings=settings))
        results.append(losses(events))
    assert results[0] == pytest.approx(results[1], rel=1e-4)


@pytest.mark.parametrize("bits", [8, 4])
def test_weights_can_be_quantised_when_they_are_loaded(
    bits: int, mini: Path, make_run: Callable[..., RunFolder], train: Any
) -> None:
    folder = make_run(settings={"epochs": 3}, precision=Precision(weights_bits=bits))
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    values = losses(events)
    assert values[-1] < values[0]
    record = read_record(folder)
    assert record is not None
    assert record.weights_bits == bits
    assert record.adapter is not None
    assert record.adapter.weights_bits == bits


def test_a_model_that_mlx_lm_quantised_can_be_tuned(
    mini_4bit: Path, make_run: Callable[..., RunFolder], train: Any
) -> None:
    rows = sample_rows(4)
    settings = {"epochs": 30, "batch_size": 4}
    folder = make_run(rows, settings=settings, precision=Precision(weights_bits=4))
    code, events = train(folder, mini_4bit)
    assert code == ExitCode.SUCCEEDED
    adapter = folder.resolve(end_of(events).adapter or "")
    assert answers(mini_4bit, adapter, rows) == [r["messages"][1]["content"] for r in rows]


def test_a_quantised_model_cannot_go_back_to_16_bits(
    mini_4bit: Path, make_run: Callable[..., RunFolder], train: Any
) -> None:
    code, events = train(make_run(), mini_4bit)
    assert code == ExitCode.FAILED
    end = end_of(events)
    assert end.code == "weights_already_quantised"
    assert end.next_step == "Choose 4 bits, or the same model in its original size."


def test_the_layers_of_the_adapter(make_run: Callable[..., RunFolder], train: Any) -> None:
    for wanted, count in (("all-linear", 7), (("q_proj", "v_proj"), 2)):
        folder = make_run(
            name=str(count), settings={"max_steps": 1}, adapter=Adapter(target_modules=wanted)
        )
        _, events = train(folder)
        config = json.loads(
            (folder.resolve(end_of(events).adapter or "") / "adapter_config.json").read_text()
        )
        assert len(config["lora_parameters"]["keys"]) == count
    folder = make_run(name="unknown", adapter=Adapter(target_modules=("query",)))
    _, events = train(folder)
    end = end_of(events)
    assert end.code == "layers_not_found"
    assert "k_proj" in end.message


# What a Mac cannot do


@pytest.mark.parametrize(
    ("kind", "code"),
    [(TargetKind.LOCAL_NVIDIA, "wrong_worker"), (TargetKind.SSH, "wrong_worker")],
)
def test_a_run_for_another_computer_is_refused(
    kind: TargetKind, code: str, make_run: Callable[..., RunFolder], train: Any
) -> None:
    target = Target(kind=kind, id="sample" if kind is TargetKind.SSH else None)
    result, events = train(make_run(target=target))
    assert result == ExitCode.FAILED
    assert end_of(events).code == code


def test_without_apple_silicon_it_says_so(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mlx.core as mx

    monkeypatch.setattr(mx.metal, "is_available", lambda: False)
    _, events = train(make_run(target=Target(kind=TargetKind.LOCAL_APPLE)))
    assert end_of(events).code == "no_gpu"


def test_preference_tuning_is_refused_before_anything_is_trained(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    pairs = [
        {
            "row_id": "p",
            "prompt": [{"role": "user", "content": "A question?"}],
            "chosen": [{"role": "assistant", "content": "Good."}],
            "rejected": [{"role": "assistant", "content": "Bad."}],
        }
    ]
    stages = [(Method.SFT, sample_rows(), None, {}), (Method.DPO, pairs, None, {"beta": 0.1})]
    code, events = train(make_run(stages=stages))
    assert code == ExitCode.FAILED
    assert end_of(events).code == "method_needs_gpu_server"
    assert not of(StepEvent, events)


def test_a_model_type_that_mlx_does_not_know(
    mini: Path, make_run: Callable[..., RunFolder], train: Any, tmp_path: Path
) -> None:
    import shutil

    model = tmp_path / "model"
    shutil.copytree(mini, model)
    config = json.loads((model / "config.json").read_text())
    (model / "config.json").write_text(json.dumps(config | {"model_type": "sample_unknown"}))
    _, events = train(make_run(), model)
    end = end_of(events)
    assert end.code == "model_type_not_supported"
    assert "sample_unknown" in end.message


# Going on


def test_a_paused_run_goes_on_exactly_where_it_stopped(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With dropout, so that the chance numbers have to go on too."""
    from nx_mlx.mlx_backend import MlxStage

    choices: dict[str, Any] = {"settings": {"epochs": 2}, "adapter": Adapter(dropout=0.2)}
    whole = make_run(name="whole", **choices)
    _, expected = train(whole)

    folder = make_run(name="paused", **choices)
    before = MlxStage._look_at_memory

    def pause(self: Any, step: int) -> None:
        before(self, step)
        if step == 3:
            write_control(folder, ControlCommand.PAUSE)

    monkeypatch.setattr(MlxStage, "_look_at_memory", pause)
    code, events = train(folder)
    assert code == ExitCode.PAUSED
    assert of(CheckpointEvent, events)[-1].reason is CheckpointReason.PAUSE
    clear_control(folder)
    monkeypatch.setattr(MlxStage, "_look_at_memory", before)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert of(StartEvent, events)[1].resumed_from_step == 3
    assert [e.step for e in of(StepEvent, events)] == list(range(1, 9))
    assert losses(events) == losses(expected)
    assert [e.loss for e in of(ValidationEvent, events)] == [
        e.loss for e in of(ValidationEvent, expected)
    ]
    adapters = [
        file_digest(run.resolve(end_of(told).adapter or "") / "adapters.safetensors")
        for run, told in ((whole, expected), (folder, events))
    ]
    assert adapters[0] == adapters[1]


def test_a_cancel_does_not_wait_for_the_end_of_the_step(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_mlx.mlx_backend import Steps

    folder = make_run(settings={"batch_size": 2, "gradient_accumulation": 8})
    calls: list[int] = []
    before = Steps.add

    def cancel(self: Any, *arguments: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            write_control(folder, ControlCommand.CANCEL)
        return before(self, *arguments)

    monkeypatch.setattr(Steps, "add", cancel)
    code, events = train(folder)
    assert code == ExitCode.CANCELLED
    assert len(calls) == 2
    assert not of(StepEvent, events)


def test_the_second_stage_goes_on_from_the_first(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    rows = sample_rows(8)
    settings = {"epochs": 8, "batch_size": 8}
    folder = make_run(stages=[(Method.SFT, rows, None, settings)] * 2)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    steps = of(StepEvent, events)
    first = [event.loss for event in steps if event.stage == 0]
    second = [event.loss for event in steps if event.stage == 1]
    assert first[0] is not None
    assert second[0] is not None
    assert second[0] < first[0] / 2


def test_a_run_can_start_from_an_adapter_of_a_mac_only(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    import shutil

    rows = sample_rows(8)
    settings = {"epochs": 8, "batch_size": 8}
    first = make_run(rows, name="first", settings=settings)
    _, events = train(first)
    made = first.resolve(end_of(events).adapter or "")

    def next_run(name: str, digest: str) -> RunFolder:
        folder = make_run(
            rows,
            name=name,
            settings=settings,
            start_from=StartFrom(run_id="first", adapter_digest=digest),
            inputs={"start_adapter": "start"},
        )
        shutil.copytree(made, folder.path / "start")
        return folder

    digest = file_digest(made / "adapters.safetensors")
    _, more = train(next_run("second", digest))
    assert losses(more)[0] < losses(events)[0] / 2

    _, wrong = train(next_run("changed", "sha256:" + "0" * 64))
    assert end_of(wrong).code == "adapter_changed"

    from_nvidia = next_run("from nvidia", digest)
    config = {"peft_type": "LORA", "r": 16, "base_model_name_or_path": "sample/mini"}
    (from_nvidia.path / "start" / "adapter_config.json").write_text(json.dumps(config))
    _, refused = train(from_nvidia)
    assert end_of(refused).code == "adapter_not_for_mlx"


# When something goes wrong


def test_a_loss_that_is_not_a_number_ends_the_run(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_mlx.mlx_backend import Steps

    before, calls = Steps.add, []

    def break_later(self: Any, *arguments: Any) -> Any:
        loss, gradients = before(self, *arguments)
        calls.append(1)
        return (float("nan") if len(calls) == 3 else loss), gradients

    monkeypatch.setattr(Steps, "add", break_later)
    code, events = train(make_run())
    assert code == ExitCode.FAILED
    end = end_of(events)
    assert (end.code, end.step) == ("not_a_number", 3)
    assert max(e.step for e in of(CheckpointEvent, events)) == 2


def test_too_little_memory_names_the_smallest_change(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_mlx.mlx_backend import Steps

    def full(self: Any, *arguments: Any) -> Any:
        raise RuntimeError("[malloc] Unable to allocate 4000000000 bytes.")

    monkeypatch.setattr(Steps, "add", full)
    _, events = train(make_run(settings={"batch_size": 4, "gradient_accumulation": 2}))
    end = end_of(events)
    assert end.code == "out_of_memory"
    assert end.message.startswith("The Mac ran out of memory")
    assert "batch size from 4 to 2" in (end.next_step or "")


def test_a_full_disk_pauses_the_run_and_keeps_the_last_checkpoint(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_mlx import mlx_backend
    from nx_mlx.adapter import write_arrays as before

    folder = make_run(settings={"epochs": 1})

    def full(path: Path, arrays: Any) -> None:
        if path.parent.name == "checkpoint-2":
            raise OSError(28, "No space left on device")
        before(path, arrays)

    monkeypatch.setattr(mlx_backend, "write_arrays", full)
    code, events = train(folder)
    assert code == ExitCode.PAUSED
    assert end_of(events).code == "disk_full"
    monkeypatch.setattr(mlx_backend, "write_arrays", before)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert of(StartEvent, events)[1].resumed_from_step == 1


# What only a Mac has. The GPU itself is played.


@pytest.fixture
def on_a_mac(monkeypatch: pytest.MonkeyPatch) -> Any:
    """The worker believes that it is on a Mac with 16 GB. It still uses the processor."""
    from nx_mlx import mlx_backend

    levels: list[Any] = []

    def played(self: Any) -> None:
        self.metal = True

    device = DeviceInfo(kind="apple", name="Sample chip", memory_bytes=16 * 1024**3)
    monkeypatch.setattr(mlx_backend.MlxBackend, "__init__", played)
    monkeypatch.setattr(mlx_backend.MlxBackend, "memory_limit", 11 * 1024**3)
    monkeypatch.setattr(mlx_backend.MlxBackend, "devices", lambda self: (device,))
    monkeypatch.setattr(mlx_backend, "memory_pressure", lambda: levels.pop(0) if levels else None)
    return levels


APPLE = Target(kind=TargetKind.LOCAL_APPLE)


def test_the_same_run_file_with_another_target(
    make_run: Callable[..., RunFolder], train: Any, on_a_mac: Any
) -> None:
    folder = make_run(target=APPLE, settings={"epochs": 1})
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    record = read_record(folder)
    assert record is not None
    assert record.gpu_hours > 0
    assert of(StepEvent, events)[0].gpus[0].memory_used_bytes
    memory = of(MemoryEvent, events)[0]
    assert memory.limit_bytes == 11 * 1024**3
    assert memory.weights_bytes > memory.adapter_bytes > 0
    assert memory.total_bytes >= memory.weights_bytes + memory.adapter_bytes


def test_a_full_memory_saves_and_pauses_the_run(
    make_run: Callable[..., RunFolder], train: Any, on_a_mac: Any
) -> None:
    from nx_mlx.mac import Pressure

    on_a_mac.extend([Pressure.NORMAL, Pressure.WARNING, Pressure.WARNING, Pressure.CRITICAL])
    folder = make_run(target=APPLE, settings={"epochs": 2})
    code, events = train(folder)
    assert code == ExitCode.PAUSED
    end = end_of(events)
    assert (end.state, end.code, end.step) == (EndState.PAUSED, "memory_tight", 4)
    assert "Close apps" in (end.next_step or "")
    warnings = [e.code for e in of(WarningEvent, events)]
    assert warnings.count("memory_nearly_full") == 1
    assert of(CheckpointEvent, events)[-1].step == 4
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert of(StartEvent, events)[1].resumed_from_step == 4


@pytest.mark.needs_gpu
def test_on_the_gpu_of_a_mac(mini: Path, make_run: Callable[..., RunFolder], train: Any) -> None:
    """Reports the chip and its memory. Needs a real Mac."""
    if os.environ.get("NX_GPU_TESTS") != "1" or sys.platform != "darwin":
        pytest.skip("needs a Mac with Apple Silicon: set NX_GPU_TESTS=1")
    folder = make_run(sample_rows(8), target=APPLE, settings={"epochs": 30, "batch_size": 8})
    code, events = train(folder)
    device = of(StartEvent, events)[0].devices[0]
    print(f"{device.name}, {device.memory_bytes} bytes, {device.driver}")
    assert code == ExitCode.SUCCEEDED
    assert device.kind == "apple"
    values = losses(events)
    assert values[-1] < values[0] / 3
    assert of(MemoryEvent, events)
