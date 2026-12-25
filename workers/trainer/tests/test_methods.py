"""KTO and ORPO with a tiny random model. It proves the path, and no quality."""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import (
    EXPERIMENTAL,
    Adapter,
    AdapterType,
    ControlCommand,
    EndEvent,
    Event,
    ExitCode,
    Method,
    Reinforcement,
    RowsEvent,
    RunFolder,
    StepEvent,
    Teacher,
    ValidationEvent,
    WarningEvent,
    file_digest,
    read_record,
    write_control,
)
from nx_trainer.rows import IGNORED, PreferenceRow, QuestionRow, RatedRow
from nx_trainer.testing import BASE, of, sample_pairs, sample_ratings, sample_rows
from nx_trainer.testing.checkpoints import after_step

MakeRun = Callable[..., RunFolder]
Train = Callable[..., tuple[int, list[Event]]]

COMMON = {"epochs": 8, "batch_size": 4, "learning_rate": 0.003, "beta": 0.1}
WEIGHTS = "adapter_model.safetensors"


def rows_for(method: Method, count: int = 10) -> list[dict[str, Any]]:
    return sample_ratings(count) if method is Method.KTO else sample_pairs(count)


def end_of(events: Sequence[Event]) -> EndEvent:
    end = events[-1]
    assert isinstance(end, EndEvent), end
    return end


@pytest.fixture(autouse=True)
def needs_torch(mini: Path) -> None:
    """Skips in the environment of the engine."""


def test_the_experimental_methods_are_those_of_the_installed_version() -> None:
    from nx_trainer.trainers import available_methods, tools_for

    from_trl = {}
    for method in Method:
        rated = [RatedRow("a", [1, 2], [3], True), RatedRow("b", [2, 1], [4], False)]
        pairs = [PreferenceRow("a", [1, 2], [3], [4])]
        questions = [QuestionRow("q", [1, 2], "Question", "Question", "Answer")]
        rows: Any = rated if method is Method.KTO else pairs if method.compares else []
        rows = questions if method is Method.GRPO else rows
        tools = tools_for(
            method,
            beta=0.1,
            batch_size=2,
            seed=1,
            train=rows,
            validation=[],
            reinforcement=Reinforcement(),
            rewards=lambda **_: [],
            teacher=(Teacher(model=BASE), None) if method is Method.DISTIL_ON_POLICY else None,
        )
        from_trl[method] = tools.settings.__module__
    assert {name for name, place in from_trl.items() if ".experimental." in place} == EXPERIMENTAL
    assert set(available_methods()) == set(Method)


@pytest.mark.parametrize("method", [Method.KTO, Method.ORPO])
def test_it_learns_which_answer_is_better(make_run: MakeRun, train: Train, method: Method) -> None:
    rows = rows_for(method)
    folder = make_run(stages=[(method, rows, rows, COMMON)])
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    checks = of(ValidationEvent, events)
    assert (checks[-1].loss or 9) < (checks[0].loss or 0)
    assert (checks[-1].margin or 0) > (checks[0].margin or 0) > (-1 if method is Method.ORPO else 0)
    steps = of(StepEvent, events)
    assert all(step.margin is not None for step in steps), "each batch has both kinds"
    if method is Method.KTO:
        assert steps[0].margin == pytest.approx(0, abs=1e-3), "it is its own reference"
        assert steps[0].loss == pytest.approx(0.5, abs=1e-3)
    report = of(RowsEvent, events)[0]
    assert (report.train_rows, report.dropped_rows) == (10, 0)
    assert 0 < (report.answer_tokens or 0) < (report.total_tokens or 0)


@pytest.mark.parametrize("method", [Method.KTO, Method.ORPO])
@pytest.mark.parametrize("dora", [False, True], ids=["lora", "dora"])
def test_a_second_stage_and_a_pause(
    make_run: MakeRun, train: Train, monkeypatch: pytest.MonkeyPatch, method: Method, dora: bool
) -> None:
    answers, rows = sample_rows(8), rows_for(method)
    adapter = Adapter(type=AdapterType.DORA if dora else AdapterType.LORA)

    def prepare(name: str) -> RunFolder:
        first = (Method.SFT, answers, answers, {"epochs": 4, "batch_size": 8})
        second = (method, rows, rows, COMMON | {"epochs": 3})
        return make_run(name=name, stages=[first, second], adapter=adapter)

    straight = prepare("straight")
    code, events = train(straight)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    record = read_record(straight)
    assert record
    assert record.adapter
    assert record.adapter.started_from == file_digest(straight.adapter / "stage-0" / WEIGHTS)

    folder = prepare("paused")

    def pause(step: int) -> None:
        if step == 5 and (folder.adapter / "stage-0" / WEIGHTS).exists():
            write_control(folder, ControlCommand.PAUSE)

    with monkeypatch.context() as patch:
        after_step(patch, pause)
        assert train(folder)[0] == ExitCode.PAUSED
    folder.control.unlink()
    code, more = train(folder)
    assert code == ExitCode.SUCCEEDED, end_of(more)
    assert [e.margin for e in of(StepEvent, more)] == [e.margin for e in of(StepEvent, events)]
    place = f"stage-1/{WEIGHTS}"
    assert file_digest(folder.adapter / place) == file_digest(straight.adapter / place)


def test_orpo_can_train_the_whole_model(make_run: MakeRun, train: Train) -> None:
    pairs = sample_pairs(8)
    folder = make_run(
        stages=[(Method.ORPO, pairs, pairs, COMMON)], adapter=Adapter(type=AdapterType.NONE)
    )
    code, events = train(folder)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    checks = of(ValidationEvent, events)
    assert (checks[-1].loss or 9) < (checks[0].loss or 0)
    assert (folder.adapter / "stage-0" / "model.safetensors").is_file()


def test_the_numbers_of_orpo_are_those_of_the_paper(
    make_run: MakeRun, train: Train, mini: Path
) -> None:
    """The first step, calculated by hand. Only the tokens of the answers count."""
    import torch
    from nx_trainer.rows import ChatEncoder, RowReport, encode_preference_rows
    from transformers import AutoModelForCausalLM, AutoTokenizer

    pairs = sample_pairs(4)
    settings = COMMON | {"max_steps": 1}
    _, events = train(make_run(stages=[(Method.ORPO, pairs, pairs, settings)]))
    step = of(StepEvent, events)[0]

    tokenizer = AutoTokenizer.from_pretrained(mini)
    encoder = ChatEncoder(tokenizer)
    rows = encode_preference_rows(iter(pairs), encoder, 64, RowReport())
    model = AutoModelForCausalLM.from_pretrained(mini, dtype=torch.bfloat16).eval()

    def average(prompt: list[int], answer: list[int]) -> tuple[float, int]:
        ids = torch.tensor([prompt + answer])
        with torch.no_grad(), torch.autocast("cpu", torch.bfloat16):
            scores = torch.log_softmax(model(ids).logits[0, :-1].float(), dim=-1)
        each = scores.gather(1, ids[0, 1:, None])[len(prompt) - 1 :, 0]
        return float(each.mean()), len(each)

    good = [average(row.prompt_ids, row.chosen_ids) for row in rows]
    bad = [average(row.prompt_ids, row.rejected_ids) for row in rows]
    answers = -sum(mean * size for mean, size in good) / sum(size for _, size in good)

    def odds(value: float) -> float:
        return value - math.log1p(-math.exp(value))

    ratios = [
        math.log(1 / (1 + math.exp(odds(worse) - odds(better))))
        for (better, _), (worse, _) in zip(good, bad, strict=True)
    ]
    assert step.loss == pytest.approx(answers - 0.1 * sum(ratios) / len(ratios), rel=0.01)


def test_only_good_answers_are_refused(make_run: MakeRun, train: Train) -> None:
    for bad, code in ((0, "only_good_answers"), (10, "only_bad_answers")):
        rows = sample_ratings(10, bad=bad)
        _, events = train(make_run(name=code, stages=[(Method.KTO, rows, rows, COMMON)]))
        end = end_of(events)
        assert end.code == code
        assert end.next_step
        assert not of(StepEvent, events)


def test_a_rare_kind_of_answer_counts_more(make_run: MakeRun, train: Train) -> None:
    from nx_trainer.trainers import kto_weights

    rows = sample_ratings(12, bad=3)
    code, events = train(make_run(stages=[(Method.KTO, rows, rows, COMMON)]))
    assert code == ExitCode.SUCCEEDED, end_of(events)
    said = [w.message for w in of(WarningEvent, events) if w.code == "answers_not_balanced"]
    assert said == [
        "There are 9 good and 3 bad answers. Each bad one counts 3.0 times, so that both kinds "
        "count the same."
    ]

    def rated(good: int, bad: int) -> list[RatedRow]:
        return [RatedRow(str(i), [i], [i], i < good) for i in range(good + bad)]

    assert kto_weights(rated(9, 3)) == (1.0, 3.0)
    assert kto_weights(rated(2, 8)) == (4.0, 1.0)
    assert kto_weights(rated(4, 3)) == (1.0, 1.0)


def test_each_answer_is_compared_with_one_of_another_question() -> None:
    from nx_trainer.trainers import rated_rows

    rows = [RatedRow(f"{i}", [i // 2], [100 + i], i % 2 == 0) for i in range(13)]
    data = rated_rows(rows, batch_size=4, seed=3)
    asked = {row.answer_ids[0]: row.prompt_ids for row in rows}
    assert sorted(ids[0] for ids in data["completion_ids"]) == [100 + i for i in range(13)]
    for prompt, other in zip(data["prompt_ids"], data["KL_completion_ids"], strict=True):
        assert asked[other[0]] != prompt
    for start in range(0, 12, 4):
        assert len(set(data["label"][start : start + 4])) == 2, "each batch has both kinds"
    again = rated_rows(rows, batch_size=4, seed=3)
    assert again.to_dict() == data.to_dict()


def test_only_answers_count_in_the_rows_of_orpo() -> None:
    from nx_trainer.trainers import orpo_rows

    data = orpo_rows([PreferenceRow("a", [1, 2], [3, 4], [5])]).to_dict()
    assert data["chosen_labels"] == [[IGNORED, IGNORED, 3, 4]]
    assert data["rejected_labels"] == [[IGNORED, IGNORED, 5]]
    assert data["rejected_input_ids"] == [[1, 2, 5]]


def test_a_method_that_the_library_no_longer_has_is_said(
    make_run: MakeRun, train: Train, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_trainer import trainers

    monkeypatch.setattr("importlib.util.find_spec", lambda _: None)
    assert set(trainers.available_methods()) == set(Method) - EXPERIMENTAL
    pairs = sample_pairs(8)
    _, events = train(make_run(stages=[(Method.ORPO, pairs, pairs, COMMON)]))
    assert end_of(events).code == "method_not_available"
