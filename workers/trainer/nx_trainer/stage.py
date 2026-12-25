"""One stage of a run: its rows, its checks, its events and its result. The same for TRL and MLX.

A backend loads the model, calculates the steps and writes the weights. This file decides when
to check, to save and to stop, and says what happened.
"""

from __future__ import annotations

import json
import math
import shutil
import time
import traceback
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nx_engine.contracts.training import (
    CHECKPOINT_FILE,
    SMALL_VALIDATION_SET,
    TOKENIZER_FILES,
    AdapterFormat,
    AdapterResult,
    AdapterType,
    CheckpointEvent,
    CheckpointReason,
    CheckpointState,
    ComputeFormat,
    ControlCommand,
    GpuUse,
    Method,
    PhaseName,
    RowsEvent,
    RowsFile,
    Stage,
    StageOutcome,
    StepEvent,
    ToolSet,
    ValidationEvent,
    file_digest,
    finite,
    read_checkpoint,
    seal_checkpoint,
    write_atomic,
)

from nx_trainer.agents import read_tools
from nx_trainer.checkpoints import (
    Found,
    all_checkpoints,
    folder_bytes,
    read_json,
    rotate,
    step_of,
)
from nx_trainer.failures import RunPaused, WorkerFailure, is_disk_full
from nx_trainer.pace import Pace
from nx_trainer.rows import (
    ChatEncoder,
    RatedRow,
    RowReport,
    Rows,
    encode_chat_rows,
    encode_preference_rows,
    encode_prompt_rows,
    encode_question_rows,
    encode_rated_rows,
    encode_text_rows,
    padding_token,
    read_rows,
)
from nx_trainer.session import OUT_OF_TIME, STAGE_DONE, Result, RunCancelled, Session
from nx_trainer.stopping import BestTracker, LoopWatch, RewardWatch
from nx_trainer.weights import write_in_16_bits

SPARE = 1.25
"""How much more time than so far the last steps could need, before a time limit (proposed)."""

READ_ONLY = {Method.DPO: 1, Method.KTO: 3}
"""How often a step reads each row without learning from it. DPO: once, by the reference. KTO: by
the reference, and by both with the answers of other rows. Learning from a row takes about as long
as three such passes, or four when it saves memory."""

KTO_BALANCE = 4 / 3
"""How many times more there may be of one kind of answer, from equation 8 of the KTO paper
(https://arxiv.org/abs/2402.01306)."""


@dataclass(slots=True)
class Prepared:
    """The rows of one stage as tokens."""

    train: Rows
    validation: Rows
    total_steps: int
    check_every: int | None
    accumulation: int
    """Batches of one step."""
    work: float
    """Tokens that all epochs calculate with. It compares the length of two stages."""
    tools: ToolSet | None = None
    """Tool-using agents: the simulated tools."""


def read_tokenizer(model_dir: Path) -> Any:
    # Only the environment of a worker has this library.
    from transformers import AutoTokenizer  # type: ignore[import-not-found]

    try:
        tokenizer = AutoTokenizer.from_pretrained(
            model_dir, local_files_only=True, trust_remote_code=False
        )
    except (OSError, ValueError) as error:
        raise WorkerFailure(
            "tokenizer_missing",
            f"The tokenizer of the base model cannot be read: {type(error).__name__}.",
            "Import the base model again.",
        ) from None
    tokenizer.pad_token_id = padding_token(tokenizer)
    return tokenizer


def prepare_stage(
    session: Session,
    tokenizer: Any,
    number: int,
    marked_template: str | None = None,
    methods: Collection[Method] = (Method.SFT,),
) -> Prepared:
    """Reads the rows of a stage and says what became of them. `methods` are those that the
    backend can train with."""
    session.phase(PhaseName.READING_ROWS, number)
    stage, files = session.spec.stages[number], session.inputs.stages[number]
    settings = stage.settings
    report = RowReport()
    if stage.method not in methods:
        raise WorkerFailure(
            "method_not_available",
            f"This worker cannot train with the method {stage.method.value}.",
            "Update the training pack, or choose supervised tuning.",
        )
    encoder: ChatEncoder | None = None
    if stage.method is not Method.CONTINUED_PRETRAINING:
        # Plain text has no turns, so it needs no chat template.
        encoder = ChatEncoder(tokenizer, marked_template)

    tool_set = read_tools(session.folder.path, files.tools) if files.tools else None
    if stage.tools is not None and tool_set is None:
        raise WorkerFailure(
            "tools_missing",
            "The run file names simulated tools, and the engine prepared none.",
            "Start the run again, so that the tools are written again.",
        )
    schemas = [tool.for_template() for tool in tool_set.tools] if tool_set else None

    def encode(file: RowsFile) -> Rows:
        rows, longest = read_rows(session.folder.path, file), settings.max_length
        if encoder is None:
            return encode_text_rows(rows, tokenizer, longest, report)
        if stage.reinforcement_settings is not None:
            answer = stage.reinforcement_settings.max_answer_tokens
            return encode_question_rows(rows, encoder, longest, answer, report, schemas)
        if stage.teacher is not None:
            answer = stage.teacher.longest_answer
            return encode_prompt_rows(rows, encoder, longest, answer, report)
        if stage.method is Method.KTO:
            return encode_rated_rows(rows, encoder, longest, report)
        if stage.method.compares:
            return encode_preference_rows(rows, encoder, longest, report)
        return encode_chat_rows(rows, encoder, longest, report)

    train = encode(files.train)
    train_tokens = math.ceil(report.total_tokens * (1 + READ_ONLY.get(stage.method, 0) / 4))
    if (reinforcement := stage.reinforcement_settings) is not None:
        # Each question is answered several times, and each answer can be as long as allowed.
        longest_answers = len(train) * reinforcement.max_answer_tokens
        train_tokens = reinforcement.answers_per_question * (train_tokens + longest_answers)
    validation = encode(files.validation) if files.validation else []
    accumulation = settings.gradient_accumulation
    batches = math.ceil(len(train) / settings.batch_size)
    steps_per_epoch = max(1, math.ceil(batches / accumulation))
    if stage.reinforcement_settings is not None:
        # TRL asks the questions of a step in one group and leaves out the last incomplete one.
        steps_per_epoch = max(1, len(train) // questions_per_step(stage))
    elif stage.teacher is not None:
        train_tokens += len(train) * stage.teacher.longest_answer
        # TRL lets the model answer the questions of a whole step together, and leaves out the last
        # ones when they do not fill a step. Each epoch leaves out others.
        accumulation = min(accumulation, max(1, len(train) // settings.batch_size))
        steps_per_epoch = max(1, len(train) // (settings.batch_size * accumulation))
    total = math.ceil(settings.epochs * steps_per_epoch)
    if settings.max_steps is not None:
        total = min(total, settings.max_steps)
    session.event(
        RowsEvent,
        stage=number,
        train_rows=len(train),
        validation_rows=len(validation),
        cut_rows=report.cut_rows,
        dropped_rows=report.dropped_rows,
        dropped=tuple(report.dropped),
        longest_tokens=report.longest_tokens,
        total_tokens=report.total_tokens,
        answer_tokens=report.answer_tokens,
        total_steps=total,
    )
    if encoder is not None and encoder.only_last_answer:
        session.warn(
            "only_last_answer",
            f"In {encoder.only_last_answer} conversations only the last answer counts, "
            "because the chat template of this model writes earlier answers differently.",
            stage=number,
        )
    if report.split_rows:
        session.warn(
            "texts_were_split",
            f"{report.split_rows} texts are longer than {settings.max_length} tokens, so each of "
            f"them became several rows. {len(train)} rows train and {len(validation)} validate.",
            stage=number,
        )
    if tool_set is not None:
        _say_what_the_tools_are(session, number, tool_set)
    _check_row_count(session, stage, number, len(train), report)
    if stage.method is Method.KTO:
        _check_ratings(session, number, [row.good for row in train if isinstance(row, RatedRow)])
    return Prepared(
        train=train,
        validation=validation,
        total_steps=total,
        check_every=_check_every(session, number, total, len(validation), stage.method),
        accumulation=accumulation,
        work=train_tokens * total / steps_per_epoch,
        tools=tool_set,
    )


def _say_what_the_tools_are(session: Session, number: int, tool_set: ToolSet) -> None:
    """The report of every agent says that its tools were simulated (TRN-14)."""
    session.warn(
        "tools_simulated",
        f"The model trains and is tested with {len(tool_set.tools)} simulated tools. They were "
        "not compared with the real tools, so the model can act differently with those. Try it "
        "with the real tools before you use it.",
        stage=number,
    )
    unseen = sum(answer.test_only for tool in tool_set.tools for answer in tool.answers)
    if unseen == 0:
        session.warn(
            "no_unseen_tool_answers",
            "No tool answer is kept for the test only, so the test score does not show whether "
            "the model can handle tool answers that it has not seen.",
            stage=number,
        )


def questions_per_step(stage: Stage) -> int:
    """Reinforcement tuning: each question of a step is answered `answers_per_question` times."""
    settings, reinforcement = stage.settings, stage.reinforcement_settings
    assert reinforcement is not None
    return (
        settings.batch_size * settings.gradient_accumulation // reinforcement.answers_per_question
    )


def _check_every(
    session: Session, number: int, total: int, validation_rows: int, method: Method = Method.SFT
) -> int | None:
    if validation_rows == 0 and method is Method.GRPO:
        session.warn(
            "no_validation_rows",
            "This dataset has no validation rows, so there is no test score. Nobody can see "
            "whether the model learns a trick of the graders instead of the task. The last step "
            "is the result.",
            "Choose a dataset version with a validation part.",
            stage=number,
        )
        return None
    if validation_rows == 0:
        session.warn(
            "no_validation_rows",
            "This dataset has no validation rows. Early stopping is off, and nobody can see "
            "whether the model learns the rows by heart. The last step is the result.",
            "Choose a dataset version with a validation part.",
            stage=number,
        )
        return None
    if validation_rows < SMALL_VALIDATION_SET:
        session.warn(
            "few_validation_rows",
            f"There are only {validation_rows} validation rows, so the validation loss can "
            "jump up and down by chance.",
            f"Use at least {SMALL_VALIDATION_SET} rows to validate.",
            stage=number,
        )
    return session.spec.validation.every_steps or max(1, total // 10)


def _check_row_count(
    session: Session, stage: Stage, number: int, rows: int, report: RowReport
) -> None:
    settings = stage.settings
    per_step = settings.batch_size * settings.gradient_accumulation
    if rows == 0:
        reason = report.dropped[0].reason if report.dropped else "The dataset is empty."
        raise WorkerFailure(
            "no_rows_left",
            f"No row of stage {number + 1} can be used. The first reason: {reason}",
            f"Set the longest row above {settings.max_length} tokens, or check the dataset.",
        )
    if stage.reinforcement_settings is not None:
        asked = questions_per_step(stage)
        if rows < asked:
            raise WorkerFailure(
                "fewer_questions_than_a_step",
                f"Stage {number + 1} has {rows} questions to train on. One step asks {asked} "
                f"questions, each {stage.reinforcement_settings.answers_per_question} times.",
                "Add questions, or lower the batch size or the gradient accumulation.",
            )
        return
    if rows < settings.batch_size:
        raise WorkerFailure(
            "fewer_rows_than_a_batch",
            f"Stage {number + 1} has {rows} rows to train on, and one batch needs "
            f"{settings.batch_size}.",
            f"Add rows, or set the batch size to {rows}.",
        )
    if rows < per_step:
        session.warn(
            "less_than_one_step",
            f"All {rows} rows together are fewer than the {per_step} rows of one step, so each "
            "epoch is one small step.",
            "Lower gradient accumulation, or add rows.",
            stage=number,
        )


def _check_ratings(session: Session, number: int, ratings: Sequence[bool]) -> None:
    good, bad = sum(ratings), len(ratings) - sum(ratings)
    if not good or not bad:
        there, missing = ("good", "bad") if good else ("bad", "good")
        raise WorkerFailure(
            f"only_{there}_answers",
            f"Stage {number + 1} has only {there} answers. This method (KTO) learns the difference "
            f"between good and bad ones, and no {missing} one is left.",
            f"Add {missing} answers to the dataset, or choose supervised tuning."
            if good
            else "Add good answers to the dataset.",
        )
    more, fewer = max(good, bad), min(good, bad)
    if more > fewer * KTO_BALANCE:
        rare = "bad" if good > bad else "good"
        session.warn(
            "answers_not_balanced",
            f"There are {good} good and {bad} bad answers. Each {rare} one counts "
            f"{more / fewer:.1f} times, so that both kinds count the same.",
            stage=number,
        )


@dataclass(slots=True)
class Next:
    """What to do after a step."""

    check: bool = False
    save: bool = False
    stop: bool = False


class StageRun:
    """One stage, from the model to its adapter. A backend adds `train`."""

    weights_file: str
    """Name of the file with the trained weights. In a checkpoint and in the result."""
    adapter_format: AdapterFormat

    def __init__(self, session: Session, prepared: Sequence[Prepared], number: int) -> None:
        self.session = session
        self.rows = prepared[number]
        self.later = prepared[number + 1 :]
        self.number = number
        self.stage = session.spec.stages[number]
        validation = session.spec.validation
        self.tracker = BestTracker(
            validation.patience,
            validation.min_change,
            validation.early_stopping and bool(self.rows.validation),
        )
        self.is_whole = session.spec.adapter.type is AdapterType.NONE
        """The whole model is trained, and not an adapter."""
        beta = self.stage.settings.beta
        # Only with a reference does a reward say how much more likely an answer has become.
        watched = beta if self.stage.method.needs_reference else None
        self._rewards = (
            RewardWatch(max(5, self.rows.total_steps // 10), watched) if watched else None
        )
        self._loops = LoopWatch()
        self.looping = False
        """The answers of the model turned into loops, and the run stopped."""
        self._last_check_in_loops = False
        self.stopped_early = False
        self.failure: WorkerFailure | None = None
        self.paused: RunPaused | None = None
        self.cancelled = False
        self.save_reason = CheckpointReason.SCHEDULE
        self.checkpoint_bytes = 0
        """About how large one is: the trained weights, and two numbers of AdamW for each of them.
        The backend sets it."""
        self.result_bytes = 0
        """The same for the result of full tuning."""
        self._saves_anyway = False
        self._pace = Pace()
        self._slowest_step = self._slowest_check = 0.0
        self._step_started = self._step_ended = 0.0
        self._tokens_before = 0
        self._last_save = time.monotonic()
        self.forked_at: int | None = None
        """For a fork: the step of the checkpoint that it began with."""

    # For the backend

    def train(self, found: Found) -> None:
        """Load the model, set `session.parameters`, begin the phase `training`, and make the
        steps. Go on from the checkpoint if there is one."""
        raise NotImplementedError

    def run(self) -> Result:
        session = self.session
        found = session.find_checkpoint(self.number)
        if found.state:
            self._go_on(found.state)
        if found.state is None or not self._has_ended():
            session.phase(PhaseName.LOADING_MODEL, self.number)
            self._train(found)
        if self.failure:
            raise self.failure
        if self.cancelled:
            raise RunCancelled
        if self.paused:
            raise self.paused
        session.phase(PhaseName.SAVING, self.number)
        return self.finish()

    def _go_on(self, state: CheckpointState) -> None:
        session, tracker = self.session, self.tracker
        tracker.restore(dict(state.tracker))
        session.tokens = max(session.tokens, state.tokens)
        session.forward_tokens = state.forward_tokens
        session.parameters = state.parameters
        session.step = state.step
        if tracker.best_step is not None:
            best = self.checkpoint_folder(tracker.best_step)
            if not best.is_dir() or read_checkpoint(best) is None:
                tracker.forget_best()
        if state.run_id != session.inputs.run_id:
            self.forked_at = state.step
            tracker.begin_again()
            if state.step >= self.rows.total_steps:
                raise WorkerFailure(
                    "nothing_left_to_train",
                    f"This run would end at step {self.rows.total_steps}, and it goes on from "
                    f"step {state.step}.",
                    "Fork the first run again with more epochs, or from an older checkpoint.",
                )
            if tracker.best_step is not None:
                # The first run measured it. Without it, nobody sees what the fork has to beat.
                session.event(
                    ValidationEvent,
                    stage=self.number,
                    step=tracker.best_step,
                    loss=tracker.best_loss,
                    best=True,
                    checks_without_improvement=0,
                )
        session.best_step = tracker.best_step

    def _has_ended(self) -> bool:
        """The worker was stopped after its last checkpoint and before it wrote the result."""
        self.stopped_early = self.tracker.is_over and self.session.step < self.rows.total_steps
        return self.stopped_early or self.session.step >= self.rows.total_steps

    def _train(self, found: Found) -> None:
        """Say it clearly when an old checkpoint cannot be read after an update."""
        first = self.session.step
        try:
            self.train(found)
        except (WorkerFailure, RunPaused, RunCancelled):
            raise
        except Exception as error:
            no_memory = isinstance(error, MemoryError) or "out of memory" in str(error).lower()
            begun = self.session.step != first
            if not found.path or not self.session.software_changed or begun or no_memory:
                raise
            traceback.print_exc()
            raise WorkerFailure(
                "checkpoint_not_read_after_update",
                f"The checkpoint of step {first} was written before the app or its training "
                f"software was updated, and cannot be used now: {type(error).__name__}.",
                "Start this run again from its first step.",
            ) from None

    # What it goes on from

    def start_adapter(self) -> Path | None:
        """The adapter of the stage before, or an older run's. With full tuning it is the whole
        model of the stage before."""
        if self.number > 0:
            return self.session.adapter_folder(self.number - 1)
        if self.session.inputs.start_adapter:
            return self.session.folder.resolve(self.session.inputs.start_adapter)
        return None

    def check_adapter(self, start: Path, base: dict[str, Any]) -> None:
        """`base` is what the adapter's own settings file says about its base model."""
        spec = self.session.spec
        weights = start / self.weights_file
        wanted = spec.start_from.adapter_digest if spec.start_from and self.number == 0 else None
        if not weights.is_file() or (wanted and file_digest(weights) != wanted):
            raise WorkerFailure(
                "adapter_changed",
                "The adapter to start from is missing or is not the one that was chosen.",
                "Choose the adapter again on the launch screen.",
            )
        base = (read_json(start / STAGE_DONE) or {}).get("base_model") or base
        if base != spec.base_model.model_dump():
            raise WorkerFailure(
                "adapter_of_another_model",
                f"This adapter was trained on {base.get('id')} at commit "
                f"{str(base.get('commit'))[:12]}, and this run uses {spec.base_model.id} at "
                f"commit {spec.base_model.commit[:12]}.",
                "Choose the base model of the adapter, or start without an adapter.",
            )

    # Each step

    def step_begins(self) -> None:
        self._step_started = time.monotonic()
        self._tokens_before = self.session.tokens

    def is_cancelled(self) -> bool:
        """For the middle of a step. A step can take a minute, and a cancel does not wait."""
        self.cancelled = self.cancelled or self.session.command is ControlCommand.CANCEL
        return self.cancelled

    def step_ends(self, step: int, *, loops: Sequence[bool] = ()) -> Next:
        """What comes after this step, by plan or because the user asked. `loops` says for each
        answer that the model wrote in this step whether it turned into a loop."""
        total, every = self.rows.total_steps, self.rows.check_every
        last = step >= total
        after = Next(check=bool(every and (step % every == 0 or last)), stop=last)
        checkpoints = self.session.spec.checkpoints
        save_every = checkpoints.every_steps or every or max(1, total // 10)
        minutes = checkpoints.every_minutes
        waited = time.monotonic() - self._last_save
        after.save = last or step % save_every == 0 or bool(minutes and waited >= minutes * 60)
        self.save_reason = CheckpointReason.END if last else CheckpointReason.SCHEDULE
        if self.is_cancelled():
            return Next(stop=True)
        if self.session.command is ControlCommand.PAUSE:
            self.pause(RunPaused("pause", "The run is paused. Resume goes on from this step."))
        self.looping = self.looping or self._loops.add(loops)
        if self.paused:
            after.save = after.stop = True
        elif self.looping:
            after.check, after.save, after.stop = bool(every), True, True
            self.save_reason = CheckpointReason.END
        elif not last and not self._has_time_for_another(after):
            after.check, after.save, after.stop = bool(every), True, True
            self.save_reason = CheckpointReason.END
            self.session.out_of_time = True
        self._saves_anyway = after.save
        return after

    def _has_time_for_another(self, planned: Next) -> bool:
        """Whether one more step fits before the time limit, with the last check and the last
        save after it. The last step of a run is always checked, so that its result counts."""
        left = self.session.seconds_left
        self._slowest_step = max(self._slowest_step, time.monotonic() - self._step_started)
        if left == math.inf:
            return True
        settings = self.stage.settings
        batches = math.ceil(len(self.rows.validation) / settings.batch_size)
        # Before the first check: a batch to check takes no longer than one to learn from.
        check = self._slowest_check or (
            self._slowest_step * batches / settings.gradient_accumulation
        )
        ends = 2 if planned.check or planned.save else 1
        return left >= SPARE * (self._slowest_step + ends * check)

    def pause(self, paused: RunPaused) -> None:
        """Save after this step, and stop."""
        self.paused = paused
        self.save_reason = CheckpointReason.PAUSE

    def report_step(
        self,
        step: int,
        *,
        epoch: float,
        learning_rate: float,
        loss: float | None,
        grad_norm: float | None,
        gpus: tuple[GpuUse, ...] = (),
        **measured: float | None,
    ) -> bool:
        """False when the training broke, and has to stop without a save."""
        session = self.session
        seconds = time.monotonic() - self._step_started
        self._pace.step(seconds)
        session.step = step
        values, not_finite = finite(loss=loss, grad_norm=grad_norm, **measured)
        session.event(
            StepEvent,
            stage=self.number,
            step=step,
            total_steps=self.rows.total_steps,
            epoch=round(epoch, 4),
            learning_rate=learning_rate,
            not_finite=not_finite,
            tokens=session.tokens,
            tokens_per_second=round((session.tokens - self._tokens_before) / seconds, 1)
            if seconds > 0
            else None,
            gpus=gpus,
            teacher_seconds=round(session.teacher_seconds, 3) if self.stage.teacher else None,
            time_left_s=self._time_left(step),
            **values,
        )
        self._step_ended = time.monotonic()
        # fp16 skips a step when its gradient is infinite and then goes on. That is normal.
        gradient_broke = "grad_norm" in not_finite and session.compute is not ComputeFormat.FP16
        if "loss" in not_finite or gradient_broke:
            self.failure = self.not_a_number(step)
            return False
        rewards = measured.get("reward_chosen"), measured.get("reward_rejected")
        if self._rewards and self._rewards.add(*rewards):
            session.warn(
                "both_rewards_fall",
                "The model finds the better answers less and less likely too, and not only the "
                "worse ones. The margin can still rise, but this can be a sign of a bad run.",
                "Compare the result with the adapter that this part began with. If it is worse, "
                "try a lower learning rate, a higher beta or fewer epochs.",
                stage=self.number,
                step=step,
            )
        return True

    def report_check(
        self,
        step: int,
        loss: float | None,
        margin: float | None = None,
        *,
        same_token_share: float | None = None,
        repeats: float | None = None,
    ) -> Next:
        """The result of a validation check. Says whether to save, and whether to stop early."""
        session = self.session
        loss = math.nan if loss is None else loss
        # In a loop both models agree on what comes next, so the loss is low, and says nothing.
        in_loops = self._last_check_in_loops = self._loops.is_too_many(repeats)
        check = self.tracker.add(step, math.inf if in_loops else loss)
        session.best_step = self.tracker.best_step
        values, not_finite = finite(
            loss=loss, margin=margin, same_token_share=same_token_share, repeats=repeats
        )
        session.event(
            ValidationEvent,
            stage=self.number,
            step=step,
            best=check.best,
            checks_without_improvement=check.without_improvement,
            not_finite=not_finite,
            **values,
        )
        after = Next()
        if check.best:
            after.save = True
            if not self._saves_anyway:
                self.save_reason = CheckpointReason.BEST
        if check.stop and step < self.rows.total_steps and not self.paused and not self.cancelled:
            self.stopped_early = after.save = after.stop = True
            self.save_reason = CheckpointReason.END
        return after

    def report_test_score(self, step: int, score: float | None, *, tricked: bool) -> Next:
        """Reinforcement tuning: the best checkpoint has the highest test score. `tricked` says
        that the reward rose while the test score fell, check after check."""
        session = self.session
        check = self.tracker.add(step, 1.0 - score if score is not None else math.nan)
        session.best_step = self.tracker.best_step
        after = Next()
        if check.best:
            after.save = True
            if not self._saves_anyway:
                self.save_reason = CheckpointReason.BEST
        if tricked:
            best = self.tracker.best_step
            session.warn(
                "reward_without_quality",
                "The reward rose and the test score fell several checks in a row. The model learns "
                "a trick of the graders instead of the task"
                + (
                    f", so the run stopped at step {step}." if step < self.rows.total_steps else "."
                ),
                (
                    f"The result is the checkpoint of step {best}, which has the best test score. "
                    if best
                    else ""
                )
                + "Look at the sample answers, make the graders stricter, and test them again.",
                stage=self.number,
                step=step,
            )
        stop = check.stop or tricked
        if stop and step < self.rows.total_steps and not self.paused and not self.cancelled:
            self.stopped_early = after.save = after.stop = True
            self.save_reason = CheckpointReason.END
        return after

    def _time_left(self, step: int) -> float | None:
        left, checks = self.rows.total_steps - step, 0
        if self.rows.check_every:
            checks = math.ceil(left / self.rows.check_every)
        later = sum(stage.work for stage in self.later) / max(self.rows.work, 1.0)
        return self._pace.left(left, checks, later * self.rows.total_steps)

    # Checkpoints and the result

    def checkpoint_folder(self, step: int) -> Path:
        return self.session.stage_checkpoints(self.number) / f"checkpoint-{step}"

    def save(self, step: int, write: Callable[[Path], None]) -> None:
        """`write` puts the files into the folder. The seal comes last."""
        session = self.session
        stage_folder = session.stage_checkpoints(self.number)
        folder = self.checkpoint_folder(step)
        if not self._has_room(stage_folder):
            raise self._disk_full(stage_folder)
        try:
            write(folder)
            seal_checkpoint(
                folder,
                run_id=session.inputs.run_id,
                run_file_digest=session.inputs.run_file_digest,
                base_model=session.spec.base_model,
                weights_bits=session.spec.precision.weights_bits,
                adapter=session.spec.adapter.model_dump(mode="json"),
                parameters=session.parameters,
                stage=self.number,
                step=step,
                tokens=session.tokens,
                forward_tokens=session.forward_tokens,
                tracker=self.tracker.state(),
                environment=session.environment,
            )
        except Exception as error:
            # PyTorch only says "iostream error", so look at the disk too.
            if not is_disk_full(error) and self._has_room(stage_folder):
                raise
            shutil.rmtree(folder, ignore_errors=True)
            raise self._disk_full(stage_folder) from None
        rotate(stage_folder, session.spec.checkpoints.keep, self.tracker.best_step)

    def require_room(self) -> None:
        """A whole model makes large files. Say it before hours of training, and not after."""
        stage_folder = self.session.stage_checkpoints(self.number)
        stage_folder.mkdir(parents=True, exist_ok=True)
        # One complete checkpoint, the next one while it is written, and the result.
        needed = 2 * self.checkpoint_bytes + self.result_bytes
        free = shutil.disk_usage(stage_folder).free
        if self._complete(stage_folder) or free >= needed:
            return
        raise RunPaused(
            "disk_too_small",
            f"The disk of the workspace has {free / 1e9:.1f} GB free. This run trains the whole "
            f"model, and each checkpoint takes about {self.checkpoint_bytes / 1e9:.1f} GB. So it "
            f"needs at least {needed / 1e9:.1f} GB. Nothing was trained yet.",
            f"Free about {(needed - free) / 1e9:.1f} GB, then resume the run. Or train an adapter, "
            "which is much smaller.",
        )

    def report_save(self, step: int) -> None:
        if self._step_ended:
            seconds = time.monotonic() - self._step_ended
            self._pace.check(seconds)
            self._slowest_check = max(self._slowest_check, seconds)
        self._last_save = time.monotonic()
        folder = self.checkpoint_folder(step)
        if not folder.is_dir():
            return  # The weights were not finite, so nothing was saved.
        self.session.event(
            CheckpointEvent,
            stage=self.number,
            step=step,
            path=self.session.relative(folder),
            bytes=folder_bytes(folder),
            reason=self.save_reason,
            best=self.tracker.best_step == step,
        )

    def finish(self) -> Result:
        """Copy the best checkpoint into the folder of the result."""
        session, step = self.session, self.session.step
        lowest = self.tracker.best_step
        if lowest is None and (self.looping or self._last_check_in_loops):
            raise WorkerFailure(
                "answers_repeat",
                f"At step {step}, more than half of the answers of the model only repeated the "
                "same words until they reached their limit. There is no checkpoint from before "
                "that whose answers were checked.",
                "Try a lower learning rate. If the untuned model repeats itself too, choose "
                "another one, or learn from written answers.",
            )
        used = self._good_checkpoint(lowest if lowest is not None else step)
        # A damaged checkpoint cannot be the best one. The chart, the record and the registry
        # all name the one that is really used.
        best = session.best_step = used if lowest is not None else None
        source = self.checkpoint_folder(used)
        target = session.adapter_folder(self.number)
        shutil.rmtree(target, ignore_errors=True)
        target.mkdir(parents=True)
        if self.is_whole and shutil.disk_usage(target).free < self.result_bytes:
            raise self._disk_full(session.stage_checkpoints(self.number))
        self.write_result(source, target)
        start = self.start_adapter()
        adapter = AdapterResult(
            path=session.relative(target),
            digest=file_digest(target / self.weights_file),
            format=self.adapter_format,
            base_model=session.spec.base_model,
            weights_bits=session.spec.precision.weights_bits,
            stage=self.number,
            step=used,
            started_from=file_digest(start / self.weights_file) if start else None,
        )
        if best is not None and best == self.forked_at and self.tracker.checks:
            session.warn(
                "fork_did_not_help",
                f"The validation loss was never lower than at step {best}, where this run began, "
                "so the result is the checkpoint that it began with.",
                "Use the first run, or fork it from an older checkpoint.",
                stage=self.number,
                step=step,
            )
        elif lowest is not None and self.tracker.checks > 1 and lowest == self.tracker.first_step:
            session.warn(
                "best_at_first_check",
                "The validation loss was lowest at the first check, so the later training did "
                "not help.",
                "Try a lower learning rate, more rows or fewer epochs.",
                stage=self.number,
                step=step,
            )
        if self.looping:
            code = "answers_repeat"
            message = (
                f"More than half of the last {LoopWatch.ANSWERS} answers of the model only "
                f"repeated the same words until they reached their limit, so the run stopped at "
                f"step {step}. The result is the best checkpoint from before that, from step "
                f"{used}. A lower learning rate can help."
            )
        elif self.stopped_early:
            code = "stopped_early"
            message = (
                f"The validation loss did not improve in {self.tracker.without_improvement} "
                f"checks in a row, so the run stopped at step {step}. The result is "
                f"{'the best checkpoint, from' if used == lowest else 'the checkpoint of'} "
                f"step {used}."
            )
        elif session.out_of_time:
            code = OUT_OF_TIME
            message = (
                f"The time for this run was up, so it stopped at step {step} of "
                f"{self.rows.total_steps}. The result is the checkpoint of step {used}."
            )
        else:
            code = "finished"
            message = f"The run is finished. The result is the checkpoint of step {used}."
        # First the event and then the file that says that the stage is done. A worker that ends
        # between them does this method again, so the reason is never missing.
        session.stage_end(
            StageOutcome(
                stage=self.number,
                code=code,
                message=message,
                steps=step,
                best_step=best,
                result_step=used,
            )
        )
        write_atomic(target / STAGE_DONE, adapter.model_dump_json(by_alias=True, indent=2) + "\n")
        return Result(code, message, self.number, step, best, adapter)

    def write_result(self, source: Path, target: Path) -> None:
        """From the best checkpoint into the folder of the result."""
        for name in (self.weights_file, "adapter_config.json"):
            shutil.copyfile(source / name, target / name)

    def write_whole_model(self, source: Path, target: Path, dtype: str) -> None:
        """Training needs 32 bits for each weight, and using the model only 16, as the base has."""
        write_in_16_bits(source / self.weights_file, target / self.weights_file, dtype)
        config = read_json(source / "config.json") or {}
        write_atomic(target / "config.json", json.dumps(config | {"dtype": dtype}, indent=2) + "\n")
        if (source / "generation_config.json").is_file():
            shutil.copyfile(source / "generation_config.json", target / "generation_config.json")
        copy_tokenizer(self.session.model_dir, target)

    def _good_checkpoint(self, wanted: int) -> int:
        """The step to take the result from. The files are read once more before they become the
        result, because nobody looks at them after that."""
        folder = self.checkpoint_folder(wanted)
        if folder.is_dir() and read_checkpoint(folder) is not None:
            return wanted
        for path in all_checkpoints(self.session.stage_checkpoints(self.number)):
            if (state := read_checkpoint(path)) is not None:
                self.session.warn(
                    "best_checkpoint_damaged",
                    f"The checkpoint of step {wanted} is damaged, so the result is that of step "
                    f"{state.step}.",
                    "Check the disk of this computer.",
                    stage=self.number,
                )
                return state.step
        raise WorkerFailure(
            "no_good_checkpoint",
            "No checkpoint of this run can be read, so there is no result.",
            "Check the disk of this computer, then start the run again.",
        )

    def _room_needed(self, checkpoints: Path) -> int:
        return max([self.checkpoint_bytes, *map(folder_bytes, self._complete(checkpoints))])

    def _has_room(self, checkpoints: Path) -> bool:
        checkpoints.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(checkpoints).free >= self._room_needed(checkpoints)

    @staticmethod
    def _complete(checkpoints: Path) -> list[Path]:
        return [path for path in all_checkpoints(checkpoints) if (path / CHECKPOINT_FILE).exists()]

    def _disk_full(self, checkpoints: Path) -> RunPaused:
        good, needed = self._complete(checkpoints), self._room_needed(checkpoints)
        kept = (
            f"The checkpoint of step {step_of(good[0])} is kept, and the run is paused."
            if good
            else "The run is paused. It has no older checkpoint, so it will begin again."
        )
        return RunPaused(
            "disk_full",
            f"The disk is full, so the checkpoint could not be saved. {kept}",
            f"Free about {max(1, math.ceil(needed / 1024**2))} MB of space on the disk of the "
            "workspace, then resume the run.",
        )

    def not_a_number(self, step: int) -> WorkerFailure:
        best = self.tracker.best_step
        kept = (
            f"The checkpoint of step {best} is kept."
            if best is not None
            else "No checkpoint of this stage was good."
        )
        rate = self.stage.settings.learning_rate
        return WorkerFailure(
            "not_a_number",
            f"The loss was not a number at step {step}, so the training went wrong. {kept}",
            f"Start again with a lower learning rate, for example {rate / 2:g} instead of "
            f"{rate:g}.",
        )


def run_stages(session: Session, one_stage: Callable[[int], Result]) -> Result:
    """All stages from the first one that is not done."""
    result: Result | None = None
    for number in range(session.stage, len(session.spec.stages)):
        session.stage = number
        session.step = 0
        session.best_step = None
        if session.is_done(number):
            result = _finished(session, number)
            continue
        session.stop_if_told()
        if session.out_of_time:
            raise WorkerFailure(
                OUT_OF_TIME,
                f"The time for this run was up before part {number + 1} could begin.",
                "Give it more time. The adapter of the part before can be used.",
            )
        result = one_stage(number)
    assert result is not None
    return result


def _finished(session: Session, number: int) -> Result:
    folder = session.adapter_folder(number)
    adapter = AdapterResult.model_validate(read_json(folder / STAGE_DONE))
    outcome = session.outcomes.get(number)
    if outcome is None:  # from a version of the app that did not write it down
        session.step = session.best_step = adapter.step
        return Result(
            "finished", "The run was finished before.", number, adapter.step, adapter.step, adapter
        )
    session.step, session.best_step = outcome.steps, outcome.best_step
    return Result(outcome.code, outcome.message, number, outcome.steps, outcome.best_step, adapter)


def copy_tokenizer(model_dir: Path, folder: Path) -> None:
    """A whole model needs its tokenizer beside it. It never changes in a run."""
    for name in TOKENIZER_FILES:
        if (model_dir / name).is_file():
            shutil.copyfile(model_dir / name, folder / name)


def split_memory(
    *,
    frozen: int,
    trained: int,
    whole: bool,
    teacher: int = 0,
    optimizer: int,
    highest: int,
    reserved: int,
    used: int,
) -> dict[str, int]:
    """Split the measured memory into the parts of the memory chart (VIS-3).

    The sizes of weights, adapter, gradients and optimiser are known. What is left of the
    highest use in a step are the activations and other passing values. `whole` says that the
    weights themselves are trained, and that there is no adapter.
    """
    # Gradients exist only during a step. Each is as large as its weight.
    gradients = trained
    weights, adapter = (frozen + trained, 0) if whole else (frozen, trained)
    known = weights + adapter + gradients + optimizer + teacher
    activations = max(0, highest - known)
    cache = max(0, reserved - known - activations)
    other = max(0, used - known - activations - cache)
    return {
        "weights_bytes": weights,
        "adapter_bytes": adapter,
        "gradients_bytes": gradients,
        "optimizer_bytes": optimizer,
        "activations_bytes": activations,
        "cache_bytes": cache,
        "other_bytes": other,
        "teacher_bytes": teacher,
        "total_bytes": known + activations + cache + other,
    }
