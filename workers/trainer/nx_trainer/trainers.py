"""The trainers of TRL, one for each method, with what this worker adds to them.

Each one takes rows that are tokens already, counts what it reads, and makes each save safe.
docs/decisions/E14.2.md, E14.7.md, E14.9.md and E14.11.md say which parts of TRL 1.20.0 they
rely on.
"""

# The training libraries live only in the environment of the worker, not in that of the engine.
# mypy: disable-error-code="import-not-found,misc"

from __future__ import annotations

import functools
import importlib.util
import os
import random
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import torch
from datasets import Dataset
from nx_engine.contracts.training import EXPERIMENTAL, Method, Reinforcement, Teacher
from trl.trainer.dpo_config import DPOConfig
from trl.trainer.dpo_trainer import DPOTrainer
from trl.trainer.grpo_config import GRPOConfig
from trl.trainer.grpo_trainer import GRPOTrainer
from trl.trainer.kto_config import KTOConfig
from trl.trainer.kto_trainer import KTOTrainer
from trl.trainer.sft_config import SFTConfig
from trl.trainer.sft_trainer import SFTTrainer
from trl.trainer.utils import add_fused_lm_head

from nx_trainer.agents import Simulator
from nx_trainer.rows import IGNORED, ChatRow, PreferenceRow, QuestionRow, RatedRow
from nx_trainer.stage import KTO_BALANCE, copy_tokenizer

if TYPE_CHECKING:
    from nx_trainer.torch_backend import TorchStage

REFERENCE = "ref"
"""The name that TRL gives to its frozen copy of the adapter in preference tuning."""

ONE_FILE = 1 << 60
"""A limit for one file of weights that no model reaches, so that there is always one file."""


def available_methods() -> tuple[Method, ...]:
    """TRL may move or remove its experimental methods in any version. Then a run with one of them
    says so, and everything else goes on working."""
    gone = set()
    for method in EXPERIMENTAL:
        try:
            if importlib.util.find_spec(f"trl.experimental.{method.value}") is None:
                gone.add(method)
        except ImportError:
            gone.add(method)
    return tuple(method for method in Method if method not in gone)


@dataclass(slots=True)
class Mean:
    """TRL gives the mean of a batch, and the last batch can be smaller than the others, so each
    one counts with its size."""

    total: float = 0.0
    size: int = 0

    def add(self, value: float, size: int) -> None:
        if size:
            self.total += value * size
            self.size += size

    @property
    def value(self) -> float | None:
        return self.total / self.size if self.size else None


@dataclass(slots=True)
class Checked:
    """The validation check that is running."""

    loss: Mean = field(default_factory=Mean)
    good: Mean = field(default_factory=Mean)
    bad: Mean = field(default_factory=Mean)
    """The rewards of the good and of the bad answers. Only for methods that compare."""
    words: int = 0
    """Read so far by a teacher."""

    @property
    def margin(self) -> float | None:
        good, bad = self.good.value, self.bad.value
        return None if good is None or bad is None else good - bad


class Watched:
    """Goes in front of a TRL trainer. Counts tokens, and makes each save safe."""

    stage_run: TorchStage

    def reads(self, inputs: dict[str, Any]) -> tuple[int, int]:
        """Tokens of a batch that the model learns from, and tokens that it only reads."""
        return int(inputs["attention_mask"].sum()), 0

    def training_step(self, model: Any, inputs: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        learns, only_reads = self.reads(inputs)
        self.stage_run.session.tokens += learns
        self.stage_run.session.forward_tokens += only_reads
        return super().training_step(model, inputs, *args, **kwargs)  # type: ignore[misc]

    def prediction_step(self, model: Any, inputs: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        run = self.stage_run
        run.session.forward_tokens += sum(self.reads(inputs))
        out = super().prediction_step(model, inputs, *args, **kwargs)  # type: ignore[misc]
        self.count_check(run.checked, inputs, float(out[0]))
        return out

    def count_check(self, checked: Checked, inputs: dict[str, Any], loss: float) -> None:
        raise NotImplementedError

    def measured(self) -> dict[str, float | None]:
        """What only this method measures, since the last call."""
        return {}

    def new_loops(self) -> list[bool]:
        """For each answer that the model wrote in this step, whether it turned into a loop."""
        return []

    def create_model_card(self, *args: Any, **kwargs: Any) -> None:
        """TRL would write a web page about the model with paths of this computer in it."""

    def _load_optimizer_and_scheduler(self, checkpoint: str | None) -> None:
        """A checkpoint also brings the learning rate and the weight decay that it was made
        with. A fork can have others. For a resumed run these are the same numbers."""
        optimizer, scheduler = self.optimizer, self.lr_scheduler  # type: ignore[attr-defined]
        rates = [group["initial_lr"] for group in optimizer.param_groups]
        decays = [group["weight_decay"] for group in optimizer.param_groups]
        super()._load_optimizer_and_scheduler(checkpoint)  # type: ignore[misc]
        if checkpoint is None:
            return
        scheduler.base_lrs = rates
        for group, rate, decay in zip(optimizer.param_groups, rates, decays, strict=True):
            group["initial_lr"], group["weight_decay"] = rate, decay
        for group, now in zip(optimizer.param_groups, scheduler.get_lr(), strict=True):
            group["lr"] = now
        scheduler._last_lr = [group["lr"] for group in optimizer.param_groups]

    def _save(self, output_dir: str | None = None, state_dict: Any = None) -> None:
        run = self.stage_run
        if not run.is_whole or output_dir is None:
            super()._save(output_dir, state_dict)  # type: ignore[misc]
            return
        self.model.save_pretrained(  # type: ignore[attr-defined]
            output_dir, state_dict=state_dict, max_shard_size=ONE_FILE
        )
        # A run can end early, and then its best checkpoint is the model that people use.
        copy_tokenizer(run.session.model_dir, Path(output_dir))

    def _save_checkpoint(self, model: Any, trial: Any) -> None:
        run, step = self.stage_run, self.state.global_step  # type: ignore[attr-defined]
        broken = [
            name
            for name, value in self.model.named_parameters()  # type: ignore[attr-defined]
            if value.requires_grad and not bool(torch.isfinite(value).all())
        ]
        if broken:
            run.failure = run.failure or run.not_a_number(step)
            self.control.should_training_stop = True  # type: ignore[attr-defined]
            return

        def write(folder: Path) -> None:
            # Hugging Face chooses the same folder, `checkpoint-<step>`.
            super(Watched, self)._save_checkpoint(model, trial)  # type: ignore[misc]
            # The reference never changes. A resume takes it from where the stage began.
            shutil.rmtree(folder / REFERENCE, ignore_errors=True)

        run.save(step, write)


# Supervised tuning and continued pretraining


class WatchedSFTTrainer(Watched, SFTTrainer):
    def count_check(self, checked: Checked, inputs: dict[str, Any], loss: float) -> None:
        # Transformers takes the mean of the batches. Then a short answer counts more in a batch
        # of short ones, and two candidates with other batch sizes cannot be compared.
        checked.loss.add(loss, int((inputs["labels"][:, 1:] != IGNORED).sum()))


def chat_rows(rows: Sequence[ChatRow]) -> Dataset:
    names = ("input_ids", "labels")
    return Dataset.from_dict({name: [getattr(row, name) for row in rows] for name in names})


# Preference tuning


class WatchedDPOTrainer(Watched, DPOTrainer):
    def _prepare_dataset(self, dataset: Any, *_: Any, **__: Any) -> Any:
        """The rows are tokens already, cut and checked in rows.py."""
        return dataset

    def reads(self, inputs: dict[str, Any]) -> tuple[int, int]:
        """The reference reads each row too."""
        tokens = int(inputs["attention_mask"].sum())
        return tokens, tokens

    def count_check(self, checked: Checked, inputs: dict[str, Any], loss: float) -> None:
        # The first half of a batch are the better answers, and the second half the worse ones.
        pairs, metrics = len(inputs["input_ids"]) // 2, self._metrics["eval"]
        checked.loss.add(loss, pairs)
        checked.good.add(metrics["rewards/chosen"][-1], pairs)
        checked.bad.add(metrics["rewards/rejected"][-1], pairs)


def preference_rows(rows: Sequence[PreferenceRow]) -> Dataset:
    names = ("prompt_ids", "chosen_ids", "rejected_ids")
    return Dataset.from_dict({name: [getattr(row, name) for row in rows] for name in names})


# KTO


class WatchedKTOTrainer(Watched, KTOTrainer):
    def _prepare_dataset(self, dataset: Any, *_: Any, **__: Any) -> Any:
        """The rows are tokens already, and `rated_rows` gave each its answer to compare with."""
        return dataset

    def reads(self, inputs: dict[str, Any]) -> tuple[int, int]:
        """The reference reads each row, and both read the question with another answer."""
        tokens = int(inputs["attention_mask"].sum())
        return tokens, tokens + 2 * int(inputs["KL_attention_mask"].sum())

    def count_check(self, checked: Checked, inputs: dict[str, Any], loss: float) -> None:
        good = int(inputs["label"].sum())
        bad, metrics = len(inputs["label"]) - good, self._metrics["eval"]
        checked.loss.add(loss, good + bad)
        # TRL gives these only for a kind that is in the batch.
        for mean, name, size in (
            (checked.good, "rewards/chosen", good),
            (checked.bad, "rewards/rejected", bad),
        ):
            if size:
                mean.add(metrics[name][-1], size)


def rated_rows(rows: Sequence[RatedRow], batch_size: int, seed: int) -> Dataset:
    """The rows in the order in which they train, each with the answer of another row.

    KTO estimates how far the model has moved in general from questions with answers that do not
    belong to them, taken from the same batch. So TRL reads the rows in a fixed order. TRL would
    mix them once and take the row before. Here the good and the bad answers are also spread
    evenly, so that a batch has both when there are enough, and two answers to one question are not
    taken for each other.
    """
    mixed = random.Random(seed)
    kinds = [[row for row in rows if row.good is good] for good in (True, False)]
    placed = []
    for kind in kinds:
        mixed.shuffle(kind)
        placed += [((place + 0.5) / len(kind), row) for place, row in enumerate(kind)]
    ordered = [row for _, row in sorted(placed, key=lambda one: one[0])]
    others = []
    for place, row in enumerate(ordered):
        start = place - place % batch_size
        batch = ordered[start : start + batch_size]
        here = place - start
        # The row before it in the batch, and the last one for the first. A batch of one row has
        # no other, so it takes the row before from the whole dataset.
        candidates = [batch[(here - step) % len(batch)] for step in range(1, len(batch))]
        candidates += [ordered[place - 1]]
        fitting = [one for one in candidates if one.prompt_ids != row.prompt_ids]
        others.append((fitting or candidates)[0].answer_ids)
    return Dataset.from_dict(
        {
            "prompt_ids": [row.prompt_ids for row in ordered],
            "completion_ids": [row.answer_ids for row in ordered],
            "KL_completion_ids": others,
            "label": [row.good for row in ordered],
        }
    )


def kto_weights(rows: Sequence[RatedRow]) -> tuple[float, float]:
    """How much a good and a bad answer count, so that both kinds count about the same."""
    good = sum(row.good for row in rows)
    bad = len(rows) - good
    if max(good, bad) <= min(good, bad) * KTO_BALANCE:
        return 1.0, 1.0
    return (bad / good, 1.0) if good < bad else (1.0, good / bad)


# ORPO


@functools.cache
def orpo_trainer() -> tuple[type, type]:
    """The trainer and its settings. TRL keeps ORPO in its experimental part, so it is read only
    when a run needs it."""
    # The app says it itself, beside the method.
    os.environ.setdefault("TRL_EXPERIMENTAL_SILENCE", "1")
    from trl.experimental.orpo import ORPOConfig, ORPOTrainer

    class WatchedORPOTrainer(Watched, ORPOTrainer):  # type: ignore[valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            model = self.model
            # Before that, TRL would build a value for every word of the vocabulary at every place.
            add_fused_lm_head(
                model.get_base_model() if hasattr(model, "peft_config") else model,
                outputs=("log_probs", "mean_logits"),
            )

        @staticmethod
        def tokenize_row(feature: dict[str, Any]) -> dict[str, Any]:
            """The rows are tokens already."""
            return feature

        def reads(self, inputs: dict[str, Any]) -> tuple[int, int]:
            return sum(
                int(inputs[f"{one}_attention_mask"].sum()) for one in ("chosen", "rejected")
            ), 0

        def concatenated_forward(self, model: Any, batch: dict[str, Any]) -> tuple[Any, ...]:
            """What TRL does, with two changes. The loss of the better answer counts only the
            tokens of the answer, and TRL counts the question too. And the probabilities come
            from the output layer in parts, which needs much less memory."""
            both = self.concatenated_inputs(
                batch, padding_value=self.padding_value, device=self.accelerator.device
            )
            labels, pairs = both["concatenated_labels"], len(batch["chosen_labels"])
            extra = {"output_router_logits": True} if self.aux_loss_enabled else {}
            out = model(
                input_ids=both["concatenated_input_ids"],
                attention_mask=both["concatenated_attention_mask"],
                labels=labels,
                use_cache=False,
                fused_lm_head=True,
                **extra,
            )
            sums = out.log_probs.sum(-1)
            counts = (labels[:, 1:] != IGNORED).sum(-1)
            means = sums / counts
            logits = out.mean_logits
            loss = -sums[:pairs].sum() / counts[:pairs].sum()
            parts = (means[:pairs], means[pairs:], logits[:pairs], logits[pairs:], loss)
            return (*parts, out.aux_loss) if self.aux_loss_enabled else parts

        def count_check(self, checked: Checked, inputs: dict[str, Any], loss: float) -> None:
            pairs, metrics = len(inputs["chosen_labels"]), self._stored_metrics["eval"]
            checked.loss.add(loss, pairs)
            checked.good.add(metrics["eval_rewards/chosen"][-1], pairs)
            checked.bad.add(metrics["eval_rewards/rejected"][-1], pairs)

    return WatchedORPOTrainer, ORPOConfig


def orpo_rows(rows: Sequence[PreferenceRow]) -> Dataset:
    columns: dict[str, list[Any]] = {}
    for kind in ("chosen", "rejected"):
        answers = [getattr(row, f"{kind}_ids") for row in rows]
        ids = [row.prompt_ids + answer for row, answer in zip(rows, answers, strict=True)]
        columns[f"{kind}_input_ids"] = ids
        columns[f"{kind}_attention_mask"] = [[1] * len(one) for one in ids]
        columns[f"{kind}_labels"] = [
            [IGNORED] * len(row.prompt_ids) + answer
            for row, answer in zip(rows, answers, strict=True)
        ]
    return Dataset.from_dict(columns)


# Reinforcement tuning


class WatchedGRPOTrainer(Watched, GRPOTrainer):
    """TRL writes several answers to each question and asks `reward_funcs` for their rewards."""

    def training_step(self, model: Any, inputs: Any, *args: Any, **kwargs: Any) -> Any:
        """Here the rows are questions, without tokens yet. `_compute_loss` counts them."""
        return super(Watched, self).training_step(model, inputs, *args, **kwargs)

    def _compute_loss(self, model: Any, inputs: dict[str, Any]) -> Any:
        session = self.stage_run.session
        session.tokens += int(inputs["completion_mask"].sum())
        session.forward_tokens += int(inputs["prompt_mask"].sum())
        return super()._compute_loss(model, inputs)

    def _tokenize_prompts(self, prompts: list[Any]) -> tuple[list[list[int]], Any, dict[str, Any]]:
        """rows.py wrote each question with the chat template already. TRL would add the first
        token of the model once more. An agent's questions are messages, which TRL writes itself
        with the tools."""
        if prompts and not isinstance(prompts[0], str):
            written: tuple[list[list[int]], Any, dict[str, Any]] = super()._tokenize_prompts(
                prompts
            )
            return written
        ids = self.processing_class(text=list(prompts), add_special_tokens=False)["input_ids"]
        return [list(one) for one in ids], None, {}

    def _save(self, output_dir: str | None = None, state_dict: Any = None) -> None:
        """TRL needs the tokenizer while it trains, and a checkpoint does not: it never changes."""
        # By name, because mypy cannot see the type that TRL gives this attribute.
        tokenizer = getattr(self, "processing_class", None)
        setattr(self, "processing_class", None)  # noqa: B010
        try:
            super()._save(output_dir, state_dict)
        finally:
            setattr(self, "processing_class", tokenizer)  # noqa: B010

    def answer_questions(
        self, rows: Sequence[QuestionRow], max_tokens: int, batch_size: int
    ) -> list[tuple[str, list[int]]]:
        """One answer to each question, always the most likely one, for the test score."""
        from transformers import GenerationConfig

        model, tokenizer = self.model, cast(Any, self.processing_class)
        pad, ends = int(tokenizer.pad_token_id), set(self.eos_token_ids)
        config = GenerationConfig(
            max_new_tokens=max_tokens,
            do_sample=False,
            pad_token_id=pad,
            eos_token_id=sorted(ends),
            use_cache=True,
        )
        device = next(model.parameters()).device
        was_training, answers = model.training, []
        model.eval()
        try:
            with torch.no_grad():
                for start in range(0, len(rows), batch_size):
                    batch = rows[start : start + batch_size]
                    longest = max(len(row.prompt_ids) for row in batch)
                    ids = [
                        [pad] * (longest - len(row.prompt_ids)) + row.prompt_ids for row in batch
                    ]
                    seen = [
                        [0] * (longest - len(row.prompt_ids)) + [1] * len(row.prompt_ids)
                        for row in batch
                    ]
                    made = model.generate(
                        input_ids=torch.tensor(ids, device=device),
                        attention_mask=torch.tensor(seen, device=device),
                        generation_config=config,
                    )
                    for written in made[:, longest:].tolist():
                        end = next(
                            (at + 1 for at, token in enumerate(written) if token in ends),
                            len(written),
                        )
                        answer = written[:end]
                        answers.append((tokenizer.decode(answer, skip_special_tokens=True), answer))
        finally:
            model.train(was_training)
        return answers

    def converse(
        self, rows: Sequence[QuestionRow], simulator: Simulator, max_turns: int, max_tokens: int
    ) -> list[tuple[list[dict[str, Any]], list[int]]]:
        """Tool-using agents: one conversation for each question, always with the most likely
        answer, for the test score. As in TRL's tool loop, the calls of an answer after
        `max_turns` rounds of calls are not carried out, and all answers together have at most
        `max_tokens`. Returns the messages after the question, and the tokens of the model."""
        from transformers import GenerationConfig
        from trl.chat_template_utils import parse_response

        model, tokenizer = self.model, cast(Any, self.processing_class)
        reader = getattr(self, "_tokenizer", tokenizer)
        template = getattr(self, "chat_template", None)
        tools = simulator.tools()
        ends = set(self.eos_token_ids)
        device = next(model.parameters()).device
        was_training, out = model.training, []
        model.eval()
        try:
            with torch.no_grad():
                for row in rows:
                    messages: list[dict[str, Any]] = [dict(one) for one in row.messages]
                    said: list[dict[str, Any]] = []
                    written: list[int] = []
                    for turn in range(max_turns + 1):
                        left = max_tokens - len(written)
                        if left <= 0:
                            break
                        prefix = list(
                            tokenizer.apply_chat_template(
                                messages + said,
                                tools=tools,
                                chat_template=template,
                                add_generation_prompt=True,
                                tokenize=True,
                                return_dict=True,
                            )["input_ids"]
                        )
                        config = GenerationConfig(
                            max_new_tokens=left,
                            do_sample=False,
                            pad_token_id=int(tokenizer.pad_token_id),
                            eos_token_id=sorted(ends),
                            use_cache=True,
                        )
                        made = model.generate(
                            input_ids=torch.tensor([prefix], device=device),
                            attention_mask=torch.ones(1, len(prefix), device=device),
                            generation_config=config,
                        )[0, len(prefix) :].tolist()
                        end = next((at + 1 for at, one in enumerate(made) if one in ends), None)
                        answer_ids = made[:end] if end else made
                        written += answer_ids
                        answer = parse_response(reader, answer_ids, prefix=prefix, tools=tools)
                        said.append(answer)
                        calls = answer.get("tool_calls") or []
                        if not calls or turn == max_turns or end is None:
                            break
                        for call in calls:
                            function = call.get("function", {})
                            name = function.get("name")
                            text, _ = simulator.answer(name, function.get("arguments"))
                            said.append({"role": "tool", "name": name, "content": text})
                    out.append((said, written))
        finally:
            model.train(was_training)
        return out


def question_rows(rows: Sequence[QuestionRow]) -> Dataset:
    """TRL passes every other column to the reward function, so `question` names the row. An
    agent's questions are messages."""
    return Dataset.from_dict(
        {
            "prompt": [list(row.messages) if row.messages else row.prompt for row in rows],
            "question": list(range(len(rows))),
        }
    )


# All of them


@dataclass(frozen=True, slots=True)
class Tools:
    """What one stage trains with."""

    trainer: type
    settings: type
    extra: dict[str, Any]
    """Settings that only this method has."""
    train: Dataset
    validation: Dataset | None
    makes_the_adapter: bool = True
    """The trainer puts a new adapter on the model. Otherwise the backend does."""
    made_with: dict[str, Any] = field(default_factory=dict)
    """What the trainer itself gets besides the shared parts."""
    unknown: tuple[str, ...] = ()
    """Shared settings that this method does not have."""


def tools_for(
    method: Method,
    *,
    beta: float | None,
    batch_size: int,
    seed: int,
    train: Any,
    validation: Any,
    reinforcement: Reinforcement | None = None,
    rewards: Callable[..., list[float]] | None = None,
    simulator: Simulator | None = None,
    max_turns: int | None = None,
    teacher: tuple[Teacher, Any] | None = None,
) -> Tools:
    """`train` and `validation` are the rows as tokens. Reinforcement tuning needs its settings
    and the function that gives the rewards. `teacher` is what the run file says about it, and
    the model itself."""
    rows: Callable[[Any], Dataset]
    extra: dict[str, Any]
    kind: tuple[type, type]
    if method is Method.GRPO:
        assert reinforcement is not None and rewards is not None
        made_with: dict[str, Any] = {"reward_funcs": [rewards]}
        agent: dict[str, Any] = {}
        if simulator is not None:
            # TRL renders the tools into each question and calls them in its tool loop.
            made_with["tools"] = simulator.tools()
            agent = {"max_tool_calling_iterations": max_turns}
        return Tools(
            WatchedGRPOTrainer,
            GRPOConfig,
            {
                **agent,
                "num_generations": reinforcement.answers_per_question,
                "max_completion_length": reinforcement.max_answer_tokens,
                "temperature": reinforcement.temperature,
                # A cut answer would teach the start of a long answer as if it were a whole one.
                "mask_truncated_completions": True,
                # Without a reference, as TRL does by default. docs/decisions/E14.11.md
                "beta": 0.0,
                "shuffle_dataset": True,
                "remove_unused_columns": False,
            },
            question_rows(train),
            # The test score asks the graders, without TRL. See `answer_questions`.
            None,
            made_with=made_with,
            unknown=("max_length",),
        )
    if method is Method.DPO:
        # TRL switches the dropout off in preference tuning, because the reference has none.
        rows, extra = preference_rows, {"beta": beta}
        kind = (WatchedDPOTrainer, DPOConfig)
    elif method is Method.KTO:
        good, bad = kto_weights(train)
        rows = functools.partial(rated_rows, batch_size=batch_size, seed=seed)
        extra = {"beta": beta, "desirable_weight": good, "undesirable_weight": bad}
        kind = (WatchedKTOTrainer, KTOConfig)
    elif method is Method.ORPO:
        rows, extra = orpo_rows, {"beta": beta, "remove_unused_columns": False}
        kind = orpo_trainer()
    elif method is Method.DISTIL_ON_POLICY:
        from nx_trainer.on_policy import distillation_tools

        assert teacher is not None
        return distillation_tools(*teacher, train, validation)
    else:
        rows, extra = chat_rows, {"dataset_kwargs": {"skip_prepare_dataset": True}}
        kind = (WatchedSFTTrainer, SFTConfig)
    return Tools(
        *kind,
        extra,
        rows(train),
        rows(validation) if validation else None,
        makes_the_adapter=method is not Method.ORPO,
    )
