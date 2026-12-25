"""On-policy distillation: the model answers each question itself, and a teacher reads the answers.

TRL's `DistillationTrainer` calculates the loss. This file gives it questions that are tokens
already, checks that both models mean the same words, times the teacher, compares both models word
by word, and notices answers that turn into loops.
docs/decisions/E13.5.md says which parts of TRL 1.20.0 it relies on.
"""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import time
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import torch
from datasets import Dataset
from nx_engine.contracts.training import CheckpointReason, Divergence, Teacher
from torch.utils.data import Sampler
from transformers import AutoTokenizer
from trl.chat_template_utils import get_chat_template_end_of_turn_token_id
from trl.trainer.distillation_config import DistillationConfig
from trl.trainer.distillation_trainer import DistillationTrainer

from nx_trainer.failures import RunPaused, WorkerFailure
from nx_trainer.rows import PromptRow
from nx_trainer.stopping import ends_in_a_loop
from nx_trainer.trainers import Checked, Tools, Watched

if TYPE_CHECKING:
    from nx_trainer.torch_backend import TorchBackend

BETA = {
    Divergence.FORWARD_KL: 0.0,
    Divergence.JENSEN_SHANNON: 0.5,
    Divergence.REVERSE_KL: 1.0,
}
"""As the documentation of `DistillationConfig.beta` says."""

WORDS_AT_ONCE = 512
"""Places for which the output layers calculate at the same time, so that it needs little memory."""


def check_vocabulary(tokenizer: Any, folder: Path, sizes: tuple[int, int]) -> None:
    """The teacher gives a probability for each number of a word, and never sees the text. When
    the same number means another word for it, the training goes wrong without any error."""
    try:
        other = AutoTokenizer.from_pretrained(
            folder, local_files_only=True, trust_remote_code=False
        )
    except (OSError, ValueError) as error:
        raise WorkerFailure(
            "teacher_not_loaded",
            f"The tokenizer of the teacher cannot be read: {type(error).__name__}.",
            "Download the teacher again, or choose another one.",
        ) from None
    mine, its = tokenizer.get_vocab(), other.get_vocab()
    different = sum(its.get(word) != number for word, number in mine.items())
    different += len(its.keys() - mine.keys())
    advice = "Choose a teacher of the same model family, or learn from written answers instead."
    if different:
        raise WorkerFailure(
            "teacher_has_other_words",
            f"The teacher and the model do not share a vocabulary: {different:,} words differ.",
            advice,
        )
    if sizes[0] != sizes[1]:
        raise WorkerFailure(
            "teacher_has_other_words",
            f"The model calculates with {sizes[0]:,} words and the teacher with {sizes[1]:,}, so "
            "their probabilities cannot be compared.",
            advice,
        )


def load_teacher(
    backend: TorchBackend, session: Any, teacher: Teacher, folder: Path, adapter: Path | None
) -> Any:
    from peft import PeftModel

    try:
        model = backend.load_model(session, folder, bits=teacher.weights_bits)
    except WorkerFailure as failure:
        raise WorkerFailure(
            "teacher_not_loaded",
            failure.message.replace("The base model", "The teacher", 1),
            "Download the teacher again, or choose another one.",
        ) from None
    if adapter is not None:
        model = PeftModel.from_pretrained(model, str(adapter))
        if teacher.weights_bits == 16:
            model = model.merge_and_unload()
    return model.eval().requires_grad_(False)


def end_answers_with_the_turn(model: Any, tokenizer: Any) -> None:
    """The token that ends a turn in the chat template also ends an answer. TRL adds it only when
    it gets the questions as text."""
    ends = model.generation_config.eos_token_id
    ends = [ends] if isinstance(ends, int) else list(ends or ())
    end = get_chat_template_end_of_turn_token_id(tokenizer)
    if end is not None and end not in ends:
        model.generation_config.eos_token_id = [*ends, end]


def question_rows(rows: Sequence[PromptRow]) -> Dataset:
    return Dataset.from_dict({"prompt": [row.prompt_ids for row in rows]})


def distillation_tools(
    choice: Teacher, model: Any, train: Sequence[PromptRow], validation: Sequence[PromptRow]
) -> Tools:
    return Tools(
        WatchedDistillationTrainer,
        DistillationConfig,
        {
            "beta": BETA[choice.divergence],
            "temperature": choice.temperature,
            "max_completion_length": choice.longest_answer,
        },
        question_rows(train),
        question_rows(validation) if validation else None,
        made_with={"teacher_model": model},
        # The questions were cut already, to leave room for an answer.
        unknown=("max_length",),
    )


class SameOrder(Sampler[int]):
    """Whole steps of questions in a new order for each epoch, and in the same one after a pause.

    TRL's own sampler goes on with its random numbers from epoch to epoch, so a run that was
    paused would get some questions twice and others never.
    """

    def __init__(self, rows: int, per_step: int, repeats: int, seed: int) -> None:
        self.rows, self.per_step, self.repeats, self.seed = rows, per_step, repeats, seed
        self.epoch = 0

    def set_epoch(self, epoch: int) -> None:
        self.epoch = epoch

    def __iter__(self) -> Any:
        mixed = torch.Generator()
        mixed.manual_seed(self.seed + self.epoch)
        order = torch.randperm(self.rows, generator=mixed).tolist()
        for start in range(0, self.rows - self.per_step + 1, self.per_step):
            for _ in range(self.repeats):
                yield from order[start : start + self.per_step]

    def __len__(self) -> int:
        return self.rows // self.per_step * self.per_step * self.repeats


class WatchedDistillationTrainer(Watched, DistillationTrainer):
    """The questions are tokens already."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._mine: tuple[Any, Any] | None = None
        """What the model calculated at each place, and its output layer, until the teacher has
        read the same answers."""
        self._same = self._words = 0
        self._loops: list[bool] = []

    # What goes in

    def _get_train_sampler(self, dataset: Any = None) -> Any:
        settings = self.args
        per_step = settings.per_device_train_batch_size * settings.gradient_accumulation_steps
        return SameOrder(
            len(self.train_dataset), per_step, settings.gradient_accumulation_steps, settings.seed
        )

    def _tokenize_prompts(self, prompts: list[list[int]]) -> tuple[list[list[int]], None, dict]:  # type: ignore[type-arg]
        return prompts, None, {}

    def reads(self, inputs: Any) -> tuple[int, int]:
        """Nobody knows the answers yet. `_get_last_hidden_state` counts."""
        return 0, 0

    def prediction_step(self, model: Any, inputs: Any, *args: Any, **kwargs: Any) -> Any:
        """At each check the model answers with the same random numbers, so that two checks differ
        only by what the model has learned. The training goes on with its own ones."""
        devices = [0] if self.stage_run.backend.cuda else []
        with torch.random.fork_rng(devices=devices):
            torch.manual_seed(self.args.seed)
            return super().prediction_step(model, inputs, *args, **kwargs)

    # What the model writes

    def _generate_single_turn(self, *args: Any, **kwargs: Any) -> Any:
        answers = super()._generate_single_turn(*args, **kwargs)
        longest = self.max_completion_length
        self._loops += [
            len(answer) >= longest and ends_in_a_loop(answer, longest) for answer in answers
        ]
        self.stage_run.session.forward_tokens += sum(map(len, answers))
        return answers

    # What the teacher says

    def _get_last_hidden_state(
        self, unwrapped_model: Any, input_ids: Any, attention_mask: Any, *args: Any, **kwargs: Any
    ) -> Any:
        session, tokens = self.stage_run.session, int(attention_mask.sum())
        teachers = [self.accelerator.unwrap_model(one) for one in self.teacher_models.values()]
        if all(unwrapped_model is not teacher for teacher in teachers):
            if self.model.training:
                session.tokens += tokens
            else:
                session.forward_tokens += tokens
            states = super()._get_last_hidden_state(
                unwrapped_model, input_ids, attention_mask, *args, **kwargs
            )
            self._mine = states.detach(), unwrapped_model.get_output_embeddings()
            return states
        began = self._clock()
        try:
            states = super()._get_last_hidden_state(
                unwrapped_model, input_ids, attention_mask, *args, **kwargs
            )
        except Exception as error:
            if isinstance(error, MemoryError | torch.OutOfMemoryError):
                raise
            if "out of memory" in str(error).lower():
                raise
            raise TeacherStoppedError(error) from error
        session.teacher_seconds += self._clock() - began
        session.teacher_tokens += tokens
        self._compare(states, unwrapped_model.get_output_embeddings(), attention_mask)
        return states

    def _clock(self) -> float:
        """A GPU works later than Python asks it to."""
        if self.stage_run.backend.cuda:
            torch.cuda.synchronize()
        return time.monotonic()

    def _compare(self, its: Any, its_layer: Any, attention_mask: Any) -> None:
        assert self._mine is not None
        mine, my_layer = self._mine
        self._mine = None
        written = attention_mask[:, -its.size(1) :].bool()
        mine, its = mine[written], its[written]
        with torch.no_grad():
            for start in range(0, len(mine), WORDS_AT_ONCE):
                part = slice(start, start + WORDS_AT_ONCE)
                same = my_layer(mine[part]).argmax(-1) == its_layer(its[part]).argmax(-1)
                self._same += int(same.sum())
                self._words += len(same)

    def training_step(self, model: Any, inputs: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return super().training_step(model, inputs, *args, **kwargs)
        except TeacherStoppedError as stopped:
            raise self._pause(stopped) from stopped

    def _pause(self, stopped: TeacherStoppedError) -> RunPaused:
        """The weights are those of the last whole step, so they can be saved."""
        run, step = self.stage_run, self.state.global_step
        kept = "It had not made a step yet, so it will begin again."
        if step:
            if not run.checkpoint_folder(step).is_dir():
                run.save_reason = CheckpointReason.PAUSE
                self._save_checkpoint(self.model, None)
                run.report_save(step)
            kept = f"The checkpoint of step {step} is saved."
        first_line = (str(stopped.reason).strip().splitlines() or [""])[0][:200]
        return RunPaused(
            "teacher_stopped",
            f"The teacher stopped with {type(stopped.reason).__name__}: {first_line}. {kept}",
            "Resume the run. If the teacher stops again, choose another one.",
        )

    # What the run hears

    def measured(self) -> dict[str, float | None]:
        """Since the last call: how often both models chose the same word, and how many answers
        turned into loops."""
        out = {
            "same_token_share": self._same / self._words if self._words else None,
            "repeats": sum(self._loops) / len(self._loops) if self._loops else None,
        }
        self._same = self._words = 0
        self._loops = []
        return out

    def new_loops(self) -> list[bool]:
        """The answers since the last call of `measured`."""
        return list(self._loops)

    def count_check(self, checked: Checked, inputs: Any, loss: float) -> None:
        # `prediction_step` of TRL gives the mean over the words of this batch.
        words = self._words - checked.words
        checked.words = self._words
        checked.loss.add(loss, words)


class TeacherStoppedError(Exception):
    def __init__(self, reason: Exception) -> None:
        super().__init__(str(reason))
        self.reason = reason
