"""On-policy distillation with two tiny models. It proves the path, and no quality."""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import shutil
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.training import (
    Adapter,
    AdapterType,
    BaseModelRef,
    CheckpointEvent,
    CheckpointReason,
    ControlCommand,
    Divergence,
    EndEvent,
    Event,
    ExitCode,
    Method,
    RowsEvent,
    RunFolder,
    StageEndEvent,
    StartFrom,
    StepEvent,
    Teacher,
    ValidationEvent,
    clear_control,
    file_digest,
    read_record,
    write_control,
)
from nx_trainer.stopping import LoopWatch, ends_in_a_loop
from nx_trainer.testing import BASE, of, sample_questions, sample_rows, sample_texts
from nx_trainer.testing.checkpoints import after_step

from .mini_model import build

MakeRun = Callable[..., RunFolder]
Train = Callable[..., tuple[int, list[Event]]]

WEIGHTS = "adapter_model.safetensors"
LARGER = BaseModelRef(id="sample/larger", commit="1" * 40)
TEACHER = Teacher(model=LARGER, longest_answer=16)
COMMON = {"epochs": 6, "batch_size": 4, "learning_rate": 0.003}


def end_of(events: Sequence[Event]) -> EndEvent:
    end = events[-1]
    assert isinstance(end, EndEvent), end
    return end


@pytest.fixture(scope="session")
def larger(mini: Path, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Another random model with the same words, and twice as wide."""
    folder = tmp_path_factory.mktemp("models") / "larger"
    build(folder, sample_texts(), width=128, seed=7)
    return folder


@pytest.fixture
def on_policy(make_run: MakeRun) -> MakeRun:
    def make(rows: int = 16, teacher: Teacher = TEACHER, **more: Any) -> RunFolder:
        questions = sample_questions(rows)
        settings = COMMON | more.pop("settings", {})
        stage = (Method.DISTIL_ON_POLICY, questions, more.pop("validation", questions), settings)
        return make_run(stages=[stage], teacher=teacher, **more)

    return make


# It learns


def test_the_model_learns_from_a_teacher_that_was_tuned_before(
    make_run: MakeRun, on_policy: MakeRun, train: Train, mini: Path
) -> None:
    """The teacher is the same tiny model with an adapter that knows the colours. The student only
    ever sees the questions."""
    before = make_run(name="teacher", settings={"epochs": 40, "batch_size": 8})
    code, events = train(before)
    assert code == ExitCode.SUCCEEDED, end_of(events)
    adapter = before.adapter / "stage-0"
    own = StartFrom(run_id="teacher", adapter_digest=file_digest(adapter / WEIGHTS))
    folder = on_policy(
        teacher=Teacher(model=BASE, adapter=own, longest_answer=16),
        settings={"epochs": 30, "learning_rate": 0.01},
    )
    shutil.copytree(adapter, folder.path / "teacher")
    code, events = train(folder, teachers=[mini])
    assert code == ExitCode.SUCCEEDED, end_of(events)
    checks = of(ValidationEvent, events)
    assert (checks[-1].loss or 9) < 0.5 * (checks[0].loss or 0)
    assert (checks[-1].same_token_share or 0) > 0.6 > (checks[0].same_token_share or 1), checks
    steps = of(StepEvent, events)
    assert all(step.same_token_share is not None and step.repeats is not None for step in steps)


def test_the_time_of_the_teacher_is_told_apart(
    on_policy: MakeRun, train: Train, larger: Path
) -> None:
    folder = on_policy()
    code, events = train(folder, teachers=[larger])
    assert code == ExitCode.SUCCEEDED, end_of(events)
    used = [step.teacher_seconds or 0 for step in of(StepEvent, events)]
    assert 0 < used[0] < used[-1]
    assert used == sorted(used)
    record = read_record(folder)
    assert record
    assert used[-1] <= (record.teacher_seconds or 0) < record.working_seconds
    assert record.teachers == (LARGER,)
    assert record.compute_estimate
    assert "parameters of the teacher" in record.compute_estimate.method
    rows = of(RowsEvent, events)[0]
    assert (rows.train_rows, rows.answer_tokens) == (16, 0), "nobody knows the answers yet"


@pytest.mark.parametrize("divergence", list(Divergence))
@pytest.mark.parametrize("kind", list(AdapterType))
def test_each_way_to_compare_and_each_way_to_tune(
    on_policy: MakeRun, train: Train, larger: Path, divergence: Divergence, kind: AdapterType
) -> None:
    folder = on_policy(
        teacher=TEACHER.model_copy(update={"divergence": divergence, "temperature": 0.7}),
        adapter=Adapter(type=kind),
        settings={"epochs": 8, "learning_rate": 0.0005 if kind is AdapterType.NONE else 0.003},
    )
    code, events = train(folder, teachers=[larger])
    assert code == ExitCode.SUCCEEDED, end_of(events)
    checks = of(ValidationEvent, events)
    assert (checks[-1].loss or 9) < (checks[0].loss or 0)


def test_answers_first_and_then_the_teacher(make_run: MakeRun, train: Train, larger: Path) -> None:
    """Two stages: the second goes on from the adapter of the first."""
    answers, questions = sample_rows(8), sample_questions(8)
    folder = make_run(
        stages=[
            (Method.SFT, answers, answers, {"epochs": 3}),
            (Method.DISTIL_ON_POLICY, questions, questions, COMMON | {"epochs": 3}),
        ],
        teacher=TEACHER,
    )
    code, events = train(folder, teachers=[larger])
    assert code == ExitCode.SUCCEEDED, end_of(events)
    record = read_record(folder)
    assert record
    assert record.adapter
    assert record.adapter.started_from == file_digest(folder.adapter / "stage-0" / WEIGHTS)


# What goes in


def test_a_question_without_room_for_an_answer_is_left_out(
    on_policy: MakeRun, train: Train, larger: Path
) -> None:
    long = {"row_id": "long", "prompt": [{"role": "user", "content": "which colour? " * 30}]}
    folder = on_policy(validation=[*sample_questions(4), long], settings={"max_steps": 1})
    _, events = train(folder, teachers=[larger])
    report = of(RowsEvent, events)[0]
    assert (report.validation_rows, report.dropped_rows) == (4, 1)
    assert "With an answer of up to 16" in report.dropped[0].reason


@pytest.mark.parametrize(("rows", "accumulation", "steps"), [(10, 2, 2), (6, 8, 2), (17, 2, 4)])
def test_the_steps_are_those_that_were_promised(
    on_policy: MakeRun, train: Train, larger: Path, rows: int, accumulation: int, steps: int
) -> None:
    """TRL leaves out a step that is not full, and would do nothing with fewer rows than one."""
    folder = on_policy(rows, settings={"epochs": 2, "gradient_accumulation": accumulation})
    code, events = train(folder, teachers=[larger])
    assert code == ExitCode.SUCCEEDED, end_of(events)
    assert of(RowsEvent, events)[0].total_steps == steps
    assert [step.step for step in of(StepEvent, events)] == list(range(1, steps + 1))


def test_other_words_of_the_same_number_are_found(
    on_policy: MakeRun, train: Train, mini: Path, tmp_path: Path
) -> None:
    """Both vocabularies are equally large, so TRL would train on the wrong words."""
    from transformers import AutoTokenizer

    other = tmp_path / "other"
    build(other, [text.replace("colour", "farbton") for text in sample_texts()], width=128)
    sizes = [len(AutoTokenizer.from_pretrained(folder)) for folder in (mini, other)]
    assert sizes[0] == sizes[1]
    code, events = train(on_policy(), teachers=[other])
    assert code == ExitCode.FAILED
    assert end_of(events).code == "teacher_has_other_words"
    assert "written answers" in (end_of(events).next_step or "")


def test_without_the_files_of_the_teacher_it_does_not_start(
    on_policy: MakeRun, train: Train, tmp_path: Path
) -> None:
    code, events = train(on_policy())
    assert (code, end_of(events).code) == (ExitCode.FAILED, "teacher_missing")
    code, events = train(on_policy(name="empty"), teachers=[tmp_path])
    assert (code, end_of(events).code) == (ExitCode.FAILED, "teacher_not_loaded")


def test_without_the_adapter_of_the_teacher_it_does_not_start(
    on_policy: MakeRun, train: Train, mini: Path
) -> None:
    own = StartFrom(run_id="teacher", adapter_digest="sha256:" + "0" * 64)
    code, events = train(
        on_policy(teacher=Teacher(model=BASE, adapter=own, longest_answer=16)), teachers=[mini]
    )
    assert (code, end_of(events).code) == (ExitCode.FAILED, "teacher_missing")


# When something goes wrong


def test_a_pause_changes_nothing(
    on_policy: MakeRun, train: Train, larger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    straight = on_policy(name="straight")
    assert train(straight, teachers=[larger])[0] == ExitCode.SUCCEEDED
    folder = on_policy(name="paused")

    def pause(step: int) -> None:
        if step == 7:
            write_control(folder, ControlCommand.PAUSE)

    with monkeypatch.context() as patch:
        after_step(patch, pause)
        assert train(folder, teachers=[larger])[0] == ExitCode.PAUSED
    clear_control(folder)
    code, events = train(folder, teachers=[larger])
    assert code == ExitCode.SUCCEEDED, end_of(events)
    one, other = (file_digest(it.adapter / "stage-0" / WEIGHTS) for it in (straight, folder))
    assert one == other
    used = [step.teacher_seconds or 0 for step in of(StepEvent, events)]
    assert used == sorted(used), "the time from before the pause is still there"


def test_a_teacher_that_stops_pauses_the_run(
    on_policy: MakeRun, train: Train, larger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from trl.trainer.distillation_trainer import DistillationTrainer

    ask, asked = DistillationTrainer._get_last_hidden_state, []

    def breaks(self: Any, model: Any, *args: Any, **kwargs: Any) -> Any:
        if self.model.training and model is self.teacher_models[None]:
            asked.append(self.state.global_step)
            if self.state.global_step == 5:
                raise RuntimeError("the driver is gone")
        return ask(self, model, *args, **kwargs)

    folder = on_policy(checks={"every_steps": 20})
    with monkeypatch.context() as patch:
        patch.setattr(DistillationTrainer, "_get_last_hidden_state", breaks)
        code, events = train(folder, teachers=[larger])
    end = end_of(events)
    assert (code, end.code) == (ExitCode.PAUSED, "teacher_stopped")
    assert "the driver is gone" in end.message
    assert "step 5 is saved" in end.message
    saved = of(CheckpointEvent, events)[-1]
    assert (saved.step, saved.reason) == (5, CheckpointReason.PAUSE)

    code, events = train(folder, teachers=[larger])
    assert code == ExitCode.SUCCEEDED, end_of(events)
    steps = [step.step for step in of(StepEvent, events)]
    assert steps == list(range(1, 25)), "it went on after step 5"


def test_answers_that_turn_into_loops_stop_the_run(
    on_policy: MakeRun, train: Train, larger: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nx_trainer import on_policy as module

    class Student(module.WatchedDistillationTrainer):
        def _generate_single_turn(self, prompts: Any, *args: Any, **kwargs: Any) -> Any:
            answers = super()._generate_single_turn(prompts, *args, **kwargs)
            if self.state.global_step >= 9:
                self._loops[-len(answers) :] = [True] * len(answers)
            return answers

    monkeypatch.setattr(module, "WatchedDistillationTrainer", Student)
    folder = on_policy(checks={"every_steps": 4, "early_stopping": False})
    code, events = train(folder, teachers=[larger])
    end = end_of(events)
    assert (code, end.code) == (ExitCode.SUCCEEDED, "answers_repeat"), end
    steps, checks = of(StepEvent, events), of(ValidationEvent, events)
    assert steps[-1].step < steps[-1].total_steps
    assert steps[-1].repeats == 1
    assert checks[-1].repeats == 1
    assert not checks[-1].best, "a low loss in a loop says nothing"
    assert end.best_step in (4, 8)
    assert of(StageEndEvent, events)[0].code == "answers_repeat"


@pytest.mark.parametrize("epochs", [1, 6])
def test_loops_from_the_beginning_give_no_result(
    on_policy: MakeRun, train: Train, larger: Path, monkeypatch: pytest.MonkeyPatch, epochs: int
) -> None:
    """Also in a run that is over before 32 answers are there."""
    monkeypatch.setattr("nx_trainer.on_policy.ends_in_a_loop", lambda *_: True)
    code, events = train(on_policy(settings={"epochs": epochs}), teachers=[larger])
    assert (code, end_of(events).code) == (ExitCode.FAILED, "answers_repeat")
    assert "written answers" in (end_of(events).next_step or "")


@pytest.mark.parametrize(
    ("answer", "longest", "is_loop"),
    [
        ([1, 2, 3] + [7] * 32, 64, True),
        (list(range(20)) + [4, 5, 6] * 11, 64, True),
        (list(range(64)), 64, False),
        ([7] * 20 + list(range(44)), 64, False),
        (list(range(40)) + [7] * 24, 64, False),  # shorter than 32
        (list(range(100)) * 5, 500, True),  # a whole paragraph again and again
        ([*range(100), *range(100), *range(100)], 300, False),  # only three times
        ([3, 3, 3, 3, 3, 3, 3, 3], 16, True),
        ([], 16, False),
    ],
)
def test_what_is_a_loop(answer: list[int], longest: int, is_loop: bool) -> None:
    assert ends_in_a_loop(answer, longest) is is_loop


def test_a_few_loops_are_normal() -> None:
    watch = LoopWatch()
    assert not any(watch.add([place % 2 == 0]) for place in range(100))
    assert not watch.add([True])
    assert watch.add([True] * 4)
