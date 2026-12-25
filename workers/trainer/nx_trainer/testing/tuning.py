"""Ways of tuning that both workers have: DoRA, the whole model, and plain text.

The models are tiny and random. These tests prove the path, and no quality.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from nx_engine.contracts.training import (
    Adapter,
    AdapterType,
    ControlCommand,
    EndEvent,
    Event,
    ExitCode,
    Method,
    RowsEvent,
    RunFolder,
    StepEvent,
    ValidationEvent,
    WarningEvent,
    file_digest,
    read_record,
    write_control,
)

from nx_trainer.testing import of, sample_plain, sample_rows
from nx_trainer.testing.checkpoints import after_step

MakeRun = Callable[..., RunFolder]
Train = Callable[..., tuple[int, list[Event]]]

DORA = Adapter(type=AdapterType.DORA, dropout=0)
WHOLE = Adapter(type=AdapterType.NONE)
SETTINGS = {"epochs": 6, "learning_rate": 0.01, "batch_size": 4}


def end_of(events: Sequence[Event]) -> EndEvent:
    end = events[-1]
    assert isinstance(end, EndEvent), end
    return end


def result_of(folder: RunFolder) -> Path:
    record = read_record(folder)
    assert record
    assert record.adapter
    return folder.resolve(record.adapter.path)


def losses(events: Sequence[Event]) -> list[float]:
    return [event.loss or 0.0 for event in of(ValidationEvent, events)]


@pytest.mark.parametrize("adapter", [DORA, WHOLE], ids=["dora", "whole model"])
def test_it_learns_and_says_what_it_made(make_run: MakeRun, train: Train, adapter: Adapter) -> None:
    folder = make_run(settings=SETTINGS, adapter=adapter)
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    checks = losses(events)
    assert checks[-1] < checks[0] * 0.8
    record = read_record(folder)
    assert record
    assert record.adapter
    is_whole = adapter.type is AdapterType.NONE
    assert record.adapter.format.is_whole_model is is_whole
    names = {path.name for path in result_of(folder).iterdir()}
    if is_whole:
        assert {"model.safetensors", "config.json", "tokenizer.json"} <= names
        assert "adapter_config.json" not in names
    else:
        assert "adapter_config.json" in names


@pytest.mark.parametrize("adapter", [DORA, WHOLE], ids=["dora", "whole model"])
def test_a_pause_changes_nothing(
    make_run: MakeRun, train: Train, monkeypatch: pytest.MonkeyPatch, adapter: Adapter
) -> None:
    straight = make_run(name="straight", settings=SETTINGS, adapter=adapter)
    code, events = train(straight)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    folder = make_run(name="paused", settings=SETTINGS, adapter=adapter)

    def pause(step: int) -> None:
        if step == 5:
            write_control(folder, ControlCommand.PAUSE)

    with monkeypatch.context() as patch:
        after_step(patch, pause)
        assert train(folder)[0] == ExitCode.PAUSED
    folder.control.unlink()
    code, more = train(folder)
    assert code == ExitCode.SUCCEEDED
    assert losses(more) == losses(events)
    weights = next(path.name for path in result_of(folder).glob("*.safetensors"))
    assert file_digest(result_of(folder) / weights) == file_digest(result_of(straight) / weights)


def test_the_whole_model_goes_on_from_the_stage_before(make_run: MakeRun, train: Train) -> None:
    """Plain text first and then answers, which is the usual order for a new language."""
    texts, rows = sample_plain(8), sample_rows(8)
    folder = make_run(
        stages=[
            (Method.CONTINUED_PRETRAINING, texts, texts, SETTINGS),
            (Method.SFT, rows, rows, SETTINGS),
        ],
        adapter=WHOLE,
    )
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    record = read_record(folder)
    assert record
    assert record.adapter
    weights = "model.safetensors"
    first, second = (folder.adapter / f"stage-{number}" / weights for number in (0, 1))
    assert record.adapter.started_from == file_digest(first) != file_digest(second)
    alone = make_run(rows, name="alone", settings=SETTINGS, adapter=WHOLE)
    _, others = train(alone)
    begin = next(e.loss for e in of(StepEvent, events) if e.stage == 1)
    assert begin != of(StepEvent, others)[0].loss


def test_plain_text_counts_every_word_and_needs_no_chat_template(
    make_run: MakeRun, train: Train, mini: Path, tmp_path: Path
) -> None:
    import shutil

    plain = tmp_path / "without a template"
    shutil.copytree(mini, plain)
    (plain / "chat_template.jinja").unlink(missing_ok=True)
    settings = json.loads((plain / "tokenizer_config.json").read_text(encoding="utf-8"))
    settings.pop("chat_template", None)
    (plain / "tokenizer_config.json").write_text(json.dumps(settings), encoding="utf-8")
    texts = sample_plain(16)
    folder = make_run(stages=[(Method.CONTINUED_PRETRAINING, texts, texts, SETTINGS)])
    code, events = train(folder, plain)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    rows = of(RowsEvent, events)[0]
    assert rows.answer_tokens == rows.total_tokens
    assert losses(events)[-1] < losses(events)[0] * 0.8


def test_a_long_text_becomes_several_rows(make_run: MakeRun, train: Train) -> None:
    long = [{"row_id": "long", "text": " ".join(one["text"] for one in sample_plain(20))}]
    settings = SETTINGS | {"max_length": 32, "epochs": 1}
    stage = (Method.CONTINUED_PRETRAINING, long, sample_plain(2), settings)
    code, events = train(make_run(stages=[stage]))
    assert code == ExitCode.SUCCEEDED, end_of(events)
    rows = of(RowsEvent, events)[0]
    assert rows.train_rows > 3
    assert rows.cut_rows == 0
    assert [w.code for w in of(WarningEvent, events)].count("texts_were_split") == 1


def test_a_disk_without_room_for_a_whole_model_is_said_first(
    make_run: MakeRun, train: Train, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil
    from collections import namedtuple

    disk = namedtuple("disk", "total used free")
    folder = make_run(settings=SETTINGS, adapter=WHOLE)
    with monkeypatch.context() as patch:
        patch.setattr(shutil, "disk_usage", lambda _: disk(10**9, 10**9 - 10**5, 10**5))
        code, events = train(folder)
    end = end_of(events)
    assert (code, end.code) == (ExitCode.PAUSED, "disk_too_small")
    assert "Free about" in (end.next_step or "")
    assert not of(StepEvent, events)
    code, _ = train(folder)
    assert code == ExitCode.SUCCEEDED, "after a resume with enough space"
