"""Whole runs of the worker on the processor, with a tiny random model."""

# The training libraries live only in the environment of the worker, not in that of the engine.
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
    CheckpointEvent,
    ComputeFormat,
    EndEvent,
    EndState,
    EventReader,
    ExitCode,
    Precision,
    RowsEvent,
    RunFolder,
    StartEvent,
    StepEvent,
    Target,
    TargetKind,
    ValidationEvent,
    WarningEvent,
    file_digest,
    read_checkpoint,
    read_record,
)
from nx_trainer.testing import chat, of, sample_rows

HERE = Path(__file__).parent
PATHS = os.pathsep.join([str(HERE.parents[2] / "engine"), str(HERE.parent)])


def fresh_process(code: str, *arguments: str) -> str:
    """Runs Python in a process of its own, and gives what it printed."""
    done = subprocess.run(
        [sys.executable, "-c", code, *arguments],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=os.environ | {"PYTHONPATH": PATHS, "PYTHONIOENCODING": "utf-8"},
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    return done.stdout


ANSWERS = """
import json, sys, torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer
model_dir, adapter_dir, questions = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
tokenizer = AutoTokenizer.from_pretrained(model_dir)
model = AutoModelForCausalLM.from_pretrained(model_dir, dtype=torch.bfloat16)
model = PeftModel.from_pretrained(model, adapter_dir).eval()
out = []
for question in questions:
    batch = tokenizer.apply_chat_template(
        [{"role": "user", "content": question}],
        add_generation_prompt=True, return_tensors="pt", return_dict=True,
    )
    ids = model.generate(**batch, max_new_tokens=12, do_sample=False)
    out.append(ids[0, batch["input_ids"].shape[1]:].tolist())
print(json.dumps(out))
"""


def test_the_loss_falls_and_the_adapter_works_in_a_fresh_process(
    mini: Path, make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_trainer import torch_backend

    questions = [row["messages"][0]["content"] for row in sample_rows(8)]
    at_the_end: list[list[int]] = []
    finish = torch_backend.TorchStage.finish
    make_trainer = torch_backend.TorchStage._trainer
    made: list[Any] = []

    def keep_trainer(self: Any, model: Any) -> Any:
        made.append(make_trainer(self, model))
        return made[-1]

    def answer_first(self: Any) -> Any:
        import torch

        model = made[-1].model.eval()
        for question in questions:
            batch = self.tokenizer.apply_chat_template(
                [{"role": "user", "content": question}],
                add_generation_prompt=True,
                return_tensors="pt",
                return_dict=True,
            )
            with torch.no_grad():
                ids = model.generate(**batch, max_new_tokens=12, do_sample=False)
            at_the_end.append(ids[0, batch["input_ids"].shape[1] :].tolist())
        return finish(self)

    monkeypatch.setattr(torch_backend.TorchStage, "_trainer", keep_trainer)
    monkeypatch.setattr(torch_backend.TorchStage, "finish", answer_first)

    folder = make_run(sample_rows(8), settings={"epochs": 60, "batch_size": 8})
    code, events = train(folder)

    assert code == ExitCode.SUCCEEDED
    losses = [event.loss for event in of(StepEvent, events) if event.loss is not None]
    assert losses[-1] < losses[0] / 3
    end = events[-1]
    assert isinstance(end, EndEvent)
    assert end.best_step == end.step, "the last model is the best one, so both can be compared"
    adapter = folder.resolve(end.adapter or "")
    assert sorted(path.name for path in adapter.iterdir()) == [
        "adapter_config.json",
        "adapter_model.safetensors",
        "nx_adapter.json",
        "run_record.json",
    ]

    again = json.loads(fresh_process(ANSWERS, str(mini), str(adapter), json.dumps(questions)))
    assert again == at_the_end
    # It learned its rows by heart, so this is not two times the same nonsense.
    assert len({tuple(answer) for answer in again}) == 8


def test_the_loss_is_the_one_of_the_answer_tokens(
    mini: Path, make_run: Callable[..., RunFolder], train: Any
) -> None:
    """The first loss is that of the untouched model, so it can be calculated by hand."""
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    rows = [chat("A sample question?", "Yes."), chat("Another one?", "A longer sample answer.")]
    folder = make_run(rows, settings={"batch_size": 2, "max_steps": 1})
    _, events = train(folder)
    logged = of(StepEvent, events)[0].loss

    tokenizer = AutoTokenizer.from_pretrained(mini)
    model = AutoModelForCausalLM.from_pretrained(mini, dtype=torch.bfloat16)
    total, count, everything = 0.0, 0, 0.0
    for row in rows:
        text = tokenizer.apply_chat_template(row["messages"], tokenize=False)
        answer = row["messages"][1]["content"] + "<|im_end|>"
        ids = tokenizer(text, return_offsets_mapping=True, add_special_tokens=False)
        start = text.rindex(answer)
        logits = model(input_ids=torch.tensor([ids["input_ids"]])).logits[0].float()
        chances = torch.log_softmax(logits, dim=-1)
        for position, (begin, end) in enumerate(ids["offset_mapping"]):
            if position == 0:
                continue
            loss = -float(chances[position - 1, ids["input_ids"][position]])
            everything += loss
            if start <= begin and end <= start + len(answer):
                total += loss
                count += 1
    assert logged == pytest.approx(total / count, rel=0.01)
    assert logged != pytest.approx(everything / count, rel=0.01)


def test_the_record_holds_everything_that_trn_9_names(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    folder = make_run(settings={"epochs": 1}, seed=7)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    record = read_record(folder)
    assert record is not None
    assert record.seed == 7
    assert record.environment.code_version == "test"
    assert record.environment.packages["trl"]
    assert record.environment.packages_digest.startswith("sha256:")
    assert record.datasets[0].version_id == "sample-0"
    assert record.gpu_hours == 0  # there is no GPU here
    assert record.working_seconds > 0
    assert record.compute_estimate is not None
    assert record.compute_estimate.flops > 0
    assert record.weights_bits == 16
    assert record.compute is ComputeFormat.BF16
    assert record.adapter is not None
    assert record.adapter.digest == file_digest(
        folder.resolve(record.adapter.path) / "adapter_model.safetensors"
    )
    assert record.adapter.weights_bits == 16
    assert record.tokens == of(StepEvent, events)[-1].tokens
    assert record.sample
    assert all(event.sample for event in events)


def test_the_result_names_the_base_model_and_no_folder_of_this_computer(
    mini: Path, make_run: Callable[..., RunFolder], train: Any
) -> None:
    folder = make_run(settings={"epochs": 1})
    train(folder)
    adapter = folder.adapter / "stage-0"
    config = json.loads((adapter / "adapter_config.json").read_text(encoding="utf-8"))
    assert config["base_model_name_or_path"] == "sample/mini"
    assert config["revision"] == "0" * 40
    for path in [*adapter.glob("*.json"), folder.events, folder.record]:
        text = path.read_text(encoding="utf-8")
        assert mini.name not in text, path.name
        assert str(folder.path.parent) not in text, path.name


def test_the_worker_runs_as_a_process_and_opens_no_connection(
    mini: Path, make_run: Callable[..., RunFolder]
) -> None:
    folder = make_run(settings={"epochs": 1})
    code = """
import runpy, socket, sys
def watch(name, arguments):
    if name in ("socket.connect", "socket.getaddrinfo", "socket.sendto"):
        print("CONNECTION", name, arguments[-1] if arguments else "", file=sys.stdout)
sys.addaudithook(watch)
sys.argv = ["nx_trainer", "--run-dir", sys.argv[1], "--model-dir", sys.argv[2]]
try:
    runpy.run_module("nx_trainer", run_name="__main__")
except SystemExit as end:
    print("EXIT", int(end.code or 0))
"""
    out = fresh_process(code, str(folder.path), str(mini))
    assert "EXIT 0" in out
    assert "CONNECTION" not in out
    last = EventReader(folder.events).read()[-1]
    assert isinstance(last, EndEvent)
    assert last.state is EndState.SUCCEEDED


# Number of bits


@pytest.mark.parametrize("bits", [8, 4])
def test_quantised_weights_train_and_the_run_says_so(
    make_run: Callable[..., RunFolder], train: Any, bits: int
) -> None:
    """bitsandbytes also runs on the processor. This proves the path, not the speed or the
    memory on a GPU."""
    folder = make_run(
        sample_rows(8), settings={"epochs": 10}, precision=Precision(weights_bits=bits)
    )
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED, events[-1]
    assert of(StartEvent, events)[0].weights_bits == bits
    losses = [event.loss for event in of(StepEvent, events) if event.loss is not None]
    assert losses[-1] < losses[0]
    record = read_record(folder)
    assert record is not None
    assert record.weights_bits == bits
    assert record.adapter is not None
    assert record.adapter.weights_bits == bits


def test_quantisation_that_is_not_there_is_named(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "bitsandbytes", None)
    folder = make_run(precision=Precision(weights_bits=4))
    code, events = train(folder)
    end = events[-1]
    assert code == ExitCode.FAILED
    assert isinstance(end, EndEvent)
    assert end.code == "quantization_not_available"
    assert "bitsandbytes" in end.message
    assert "16 bits" in (end.next_step or "")


def test_a_number_format_that_does_not_work_here_is_replaced_and_shown(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    folder = make_run(settings={"max_steps": 1}, precision=Precision(compute=ComputeFormat.FP16))
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert of(StartEvent, events)[0].compute is ComputeFormat.BF16
    warning = next(e for e in of(WarningEvent, events) if e.code == "other_number_format")
    assert "fp16" in warning.message
    assert "bf16" in warning.message


# Things that go wrong


def test_no_gpu_is_said_at_once(make_run: Callable[..., RunFolder], train: Any) -> None:
    folder = make_run(target=Target(kind=TargetKind.LOCAL_NVIDIA))
    code, events = train(folder)
    end = events[-1]
    assert code == ExitCode.FAILED
    assert isinstance(end, EndEvent)
    assert end.code == "no_gpu"


@pytest.mark.parametrize("kind", ["cuda", "text"])
def test_out_of_memory_stops_once_and_names_the_setting(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    import torch
    from nx_trainer import trainers

    tries = []

    def full(self: Any, *arguments: Any, **options: Any) -> Any:
        tries.append(1)
        if kind == "cuda":
            raise torch.OutOfMemoryError("CUDA out of memory. Tried to allocate 2.00 GiB")
        raise RuntimeError("[enforce fail] DefaultCPUAllocator: out of memory")

    monkeypatch.setattr(trainers.WatchedSFTTrainer, "compute_loss", full)
    folder = make_run(settings={"batch_size": 4, "gradient_accumulation": 2})
    code, events = train(folder)
    end = events[-1]
    assert code == ExitCode.FAILED
    assert isinstance(end, EndEvent)
    assert end.code == "out_of_memory"
    assert "from 4 to 2" in (end.next_step or "")
    assert "from 2 to 4" in (end.next_step or "")
    assert len(tries) == 1


def test_a_loss_that_is_not_a_number_stops_the_run_and_keeps_the_last_good_checkpoint(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_trainer import trainers

    calculate = trainers.WatchedSFTTrainer.compute_loss

    def break_later(self: Any, *arguments: Any, **options: Any) -> Any:
        loss = calculate(self, *arguments, **options)
        return loss * float("nan") if self.model.training and self.state.global_step == 6 else loss

    monkeypatch.setattr(trainers.WatchedSFTTrainer, "compute_loss", break_later)
    folder = make_run(settings={"epochs": 5})
    folder_events = train(folder)
    code, events = folder_events
    end = events[-1]
    assert code == ExitCode.FAILED
    assert isinstance(end, EndEvent)
    assert end.code == "not_a_number"
    assert "learning rate" in (end.next_step or "")
    broken = of(StepEvent, events)[-1]
    assert (broken.step, broken.loss) == (7, None)
    assert "loss" in broken.not_finite
    kept = of(CheckpointEvent, events)[-1]
    assert kept.step == 6
    assert read_checkpoint(folder.resolve(kept.path)) is not None


def test_weights_that_broke_are_never_saved(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The loss of a step is calculated before its update, so it can look fine."""
    import torch
    from nx_trainer import torch_backend

    before = torch_backend.Watcher.on_step_end

    def break_weights(self: Any, args: Any, state: Any, control: Any, **rest: Any) -> None:
        if state.global_step == 4:
            with torch.no_grad():
                next(p for p in self.trainer.model.parameters() if p.requires_grad).fill_(
                    float("inf")
                )
        before(self, args, state, control, **rest)

    monkeypatch.setattr(torch_backend.Watcher, "on_step_end", break_weights)
    folder = make_run(settings={"epochs": 5})
    code, events = train(folder)
    assert code == ExitCode.FAILED
    end = events[-1]
    assert isinstance(end, EndEvent)
    assert end.code == "not_a_number"
    assert max(event.step for event in of(CheckpointEvent, events)) < 4


def test_rows_without_an_answer_are_reported_before_the_first_step(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    rows = [*sample_rows(8), chat("Far too long? " * 40, "Lost.", "too long")]
    folder = make_run(rows, sample_rows(8), settings={"epochs": 1})
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    report = of(RowsEvent, events)[0]
    assert report.train_rows == 8
    assert report.dropped_rows == 1
    assert report.dropped[0].row_id == "too long"
    assert report.seq < of(StepEvent, events)[0].seq


def test_a_dataset_without_a_usable_row_is_refused(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    folder = make_run([chat("Far too long? " * 40, "Lost.")], [])
    code, events = train(folder)
    end = events[-1]
    assert code == ExitCode.FAILED
    assert isinstance(end, EndEvent)
    assert end.code == "no_rows_left"
    assert "longer than 64 tokens" in end.message


def test_fewer_rows_than_a_batch_is_a_clear_message(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    folder = make_run(sample_rows(3), settings={"batch_size": 4})
    code, events = train(folder)
    end = events[-1]
    assert code == ExitCode.FAILED
    assert isinstance(end, EndEvent)
    assert "has 3 rows" in end.message
    assert "needs 4" in end.message


def test_fewer_rows_than_a_step_is_a_warning(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    folder = make_run(sample_rows(6), settings={"gradient_accumulation": 4, "epochs": 1})
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert "less_than_one_step" in {event.code for event in of(WarningEvent, events)}


def test_a_changed_run_file_is_refused(make_run: Callable[..., RunFolder], train: Any) -> None:
    folder = make_run()
    text = folder.run_file.read_text(encoding="utf-8")
    folder.run_file.write_text(text.replace("seed: 42", "seed: 43"), encoding="utf-8")
    code, events = train(folder)
    end = events[-1]
    assert code == ExitCode.FAILED
    assert isinstance(end, EndEvent)
    assert end.code == "run_file_changed"


def test_the_number_of_steps_is_known_before_the_start(
    make_run: Callable[..., RunFolder], train: Any
) -> None:
    folder = make_run(
        sample_rows(10), settings={"epochs": 1.5, "batch_size": 2, "gradient_accumulation": 2}
    )
    _, events = train(folder)
    steps = of(StepEvent, events)
    assert of(RowsEvent, events)[0].total_steps == steps[-1].step == steps[0].total_steps
    assert of(ValidationEvent, events)


def test_memory_parts_add_up(mini: Path) -> None:
    import torch
    from nx_trainer.torch_backend import memory_parts

    model = torch.nn.Sequential(torch.nn.Linear(10, 10), torch.nn.Linear(10, 5))
    model[0].requires_grad_(False)
    optimizer = torch.optim.AdamW(model[1].parameters())
    model(torch.ones(1, 10)).sum().backward()
    optimizer.step()
    parts = memory_parts(model, optimizer, highest=5000, reserved=8000, used=10_000)
    assert parts["weights_bytes"] == 110 * 4
    assert parts["adapter_bytes"] == parts["gradients_bytes"] == 55 * 4
    assert parts["optimizer_bytes"] >= 2 * 55 * 4
    assert parts["total_bytes"] == 10_000
    assert sum(v for k, v in parts.items() if k != "total_bytes") == 10_000


def test_a_file_that_a_library_wanted_to_download_is_named(
    make_run: Callable[..., RunFolder], train: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker runs offline. The made-up address is what `huggingface_hub` 2.8.0 says."""
    from huggingface_hub import hf_hub_download
    from nx_trainer import trainers

    def wants(self: Any, *arguments: Any, **options: Any) -> Any:
        return hf_hub_download("made-up/model", "config.json")

    monkeypatch.setattr(trainers.WatchedSFTTrainer, "compute_loss", wants)
    code, events = train(make_run())
    end = events[-1]
    assert code == ExitCode.FAILED
    assert isinstance(end, EndEvent)
    assert end.code == "download_wanted"
    assert end.message == (
        "A library wanted to download https://huggingface.co/made-up/model/resolve/main/"
        "config.json. This app downloads nothing by itself while it trains."
    )
    assert end.next_step == "Add this file to the bundle or the add-on pack of the app."


def test_a_hub_file_without_an_address_is_still_called_a_download() -> None:
    from huggingface_hub.errors import LocalEntryNotFoundError
    from nx_trainer.failures import HUB_FILE, wanted_file

    try:
        try:
            raise LocalEntryNotFoundError("Cannot find the requested files in the disk cache.")
        except LocalEntryNotFoundError as cause:
            raise OSError("We couldn't connect to 'https://huggingface.co'.") from cause
    except OSError as error:
        assert wanted_file(error) == HUB_FILE
    assert wanted_file(ValueError("no")) is None
