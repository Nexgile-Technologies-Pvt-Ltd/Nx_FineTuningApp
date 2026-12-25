"""Which method and which settings fit the data. docs/decisions/E14.6.md explains each rule.

Everything here is a calculation from facts: number and length of the rows, their kind, the size
of the models and of the GPU. The same facts always give the same answer. Each answer carries its
reason, and the guide that it comes from. No guide means that it is our own choice.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict

from nx_engine.contracts.datasets import DatasetRow, RowKind
from nx_engine.contracts.training import (
    Adapter,
    Checkpoints,
    Method,
    Precision,
    RunSpec,
    Settings,
    TrainingError,
    Validation,
)

SEED = 42
FEWEST_ROWS = 10
FIRST_EFFECT_ROWS = 50
FEW_ROWS = 1_000
MANY_ROWS = 10_000
ROWS_PER_STEP = 16
MOST_ROWS_PER_STEP = 32
STEPS_PER_EPOCH = 20
"""With few rows, fewer of them go into one step, so that there are still this many steps."""
LARGE_MODEL = 30_000_000_000
LENGTHS = (512, 1024, 2048, 4096, 8192)


class _Fixed(BaseModel):
    model_config = ConfigDict(frozen=True)


class Guide(_Fixed):
    name: str
    url: str


UNSLOTH = Guide(
    name="Unsloth, LoRA hyperparameters guide",
    url="https://unsloth.ai/docs/get-started/fine-tuning-llms-guide/lora-hyperparameters-guide",
)
QLORA = Guide(name="QLoRA paper, table 9", url="https://arxiv.org/abs/2305.14314")
AXOLOTL = Guide(
    name="Axolotl, Which fine-tuning method should I use",
    url="https://docs.axolotl.ai/docs/choosing_method.html",
)
TOGETHER = Guide(
    name="Together AI, Preference tuning",
    url="https://docs.together.ai/docs/fine-tuning/preference-tuning",
)
ZEPHYR = Guide(
    name="Zephyr 7B DPO QLoRA, settings of the training",
    url="https://huggingface.co/alignment-handbook/zephyr-7b-dpo-qlora",
)
OPENAI = Guide(
    name="OpenAI, Supervised fine-tuning",
    url="https://developers.openai.com/api/docs/guides/supervised-fine-tuning",
)
TRL_LORA = Guide(
    name="TRL, LoRA Without Regret",
    url="https://huggingface.co/docs/trl/main/en/lora_without_regret",
)


# --- The facts ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DataShape:
    """What the rules look at in one dataset version, for one kind of row."""

    version_id: str
    name: str
    kinds: tuple[RowKind, ...]
    train_rows: int
    """Rows of the kind that the method needs."""
    longest_tokens: int
    """An estimate from the characters. 0 when there are no rows."""


@dataclass(frozen=True, slots=True)
class ModelShape:
    name: str
    parameters: int | None
    context_length: int | None
    weights_bytes: int | None
    """In 16 bits."""


def tokens_of(row: DatasetRow) -> int:
    """A careful guess, because each model cuts text in its own way: 3 plain characters or 1
    other character for a token, and 8 tokens around each message (proposed)."""
    sides = [[*row.messages, *side] for side in (row.chosen, row.rejected) if side]
    most = 0
    for messages in sides or [list(row.messages)]:
        text = "".join(
            (message.content or "") + "".join(call.arguments for call in message.tool_calls)
            for message in messages
        )
        plain = sum(character < "\x80" for character in text)
        most = max(most, math.ceil(plain / 3) + len(text) - plain + 8 * len(messages))
    return most + math.ceil(len(row.tools or "") / 3)


@dataclass(frozen=True, slots=True)
class Begin:
    """The adapter of an earlier run that the new one goes on from."""

    run_name: str
    adapter: Adapter


# --- The answer -----------------------------------------------------------------------


SettingValue = int | float | str


class MethodAdvice(_Fixed):
    method: Method
    dataset_version_id: str
    name: str
    why: str
    source: Guide | None


class SettingAdvice(_Fixed):
    field: str
    """As it is written in the run file, such as `stages[0].settings.epochs`."""
    value: SettingValue
    what: str
    """What the setting does."""
    why: str
    """Why this value, for this data."""
    source: Guide | None
    """None means that this is our own choice."""
    safe_low: float | None = None
    safe_high: float | None = None
    """A value outside needs a confirmation. None means that every possible value is fine."""


class MissingData(_Fixed):
    """Why no method fits, and what to do."""

    code: str
    detail: str
    next_step: str


class Recommendation(_Fixed):
    methods: list[MethodAdvice]
    missing: MissingData | None
    """Set when the data fits no method. The settings are then careful ones."""
    settings: list[SettingAdvice]
    stages: list[Settings]
    """The same values, complete, as they go into a run file. One for each method."""
    adapter: Adapter
    precision: Precision
    validation: Validation
    checkpoints: Checkpoints
    seed: int
    notes: list[str]


class UnusualSetting(_Fixed):
    """A value that can work, and that needs a confirmation."""

    field: str
    value: SettingValue
    safe_low: float
    safe_high: float
    why: str


# --- The rules ------------------------------------------------------------------------


def recommend(
    chat: DataShape | None,
    preferences: DataShape | None,
    models: Sequence[ModelShape],
    *,
    gpu_bytes: int | None,
    changed: Mapping[str, Any] | None = None,
    begin: Begin | None = None,
) -> Recommendation:
    """`changed` holds what the user has set already, as run file fields. Settings that depend on
    one of these follow it. With an adapter to begin with, preferences alone are enough."""
    changed = changed or {}
    alone = begin is not None and chat is None and preferences is not None
    missing = None if alone else _missing(chat)
    if missing is None and preferences is not None:
        missing = _missing_pairs(preferences)
    notes: list[str] = []
    first = chat or preferences
    rows = first.train_rows if first else 0
    unknown = [model.name for model in models if model.parameters is None]
    if unknown:
        notes.append(
            f"The catalogue does not know how large {_listed(unknown)} is. So the settings are "
            "careful ones: smaller steps, fewer rows at a time and fewer bits."
        )
    if chat and missing is None and rows < FIRST_EFFECT_ROWS:
        notes.append(
            f"{rows} rows are few. OpenAI's guide sees the first improvements with 50 to 100 "
            "good examples."
        )

    advice = [
        _bits(models, unknown, gpu_bytes),
        *_supervised(rows, models, unknown, chat, preferences, changed),
        *([] if begin else _adapter(rows, changed)),
    ]
    methods = [_sft(chat)] if chat and _missing(chat) is None else []
    if begin is not None:
        notes.append(
            "Rank, alpha and layers stay as they are, because they belong to the adapter that this "
            "run goes on from."
        )
    if preferences is not None:
        advice += _preferences()
        if _missing_pairs(preferences) is None:
            methods.append(_dpo(preferences, begin.run_name if alone and begin else None))
    advice += [
        SettingAdvice(
            field="validation.patience",
            value=3,
            what="How many checks without a lower loss end the run early.",
            why="3, because the loss goes up and down a little from check to check.",
            source=None,
            safe_low=1,
            safe_high=10,
        ),
        SettingAdvice(
            field="seed",
            value=SEED,
            what="The same seed gives the same order of rows.",
            why=f"{SEED}, because any number does. It only has to stay the same.",
            source=None,
        ),
    ]
    values = {one.field: one.value for one in advice}
    stages = _stages(values, preferences is not None)
    if alone:
        advice, stages = _only_second(advice), stages[1:]
    return Recommendation(
        methods=methods,
        missing=missing,
        settings=advice,
        stages=stages,
        adapter=begin.adapter if begin else Adapter(**_part(values, "adapter.")),
        precision=Precision(**_part(values, "precision.")),
        validation=Validation(**_part(values, "validation.")),
        checkpoints=Checkpoints(),
        seed=SEED,
        notes=notes,
    )


def _missing(chat: DataShape | None) -> MissingData | None:
    if chat is None:
        return MissingData(
            code="training.no_dataset",
            detail="No dataset version is chosen.",
            next_step="Choose a dataset version with conversations.",
        )
    if RowKind.CHAT not in chat.kinds:
        if RowKind.PREFERENCE in chat.kinds:
            return MissingData(
                code="training.only_preferences",
                detail=f"“{chat.name}” has only pairs of a better and a worse answer. A model "
                "learns from answers first, and from pairs after that. Conversations with an "
                "answer are missing.",
                next_step="Choose a dataset version with conversations for the first part, and "
                "this one for the second.",
            )
        return MissingData(
            code="training.nothing_to_learn",
            detail=f"“{chat.name}” has no rows that a method can learn from. It needs "
            "conversations with an answer.",
            next_step="Add conversations to the dataset, and freeze a new version.",
        )
    if chat.train_rows == 0:
        return MissingData(
            code="training.no_training_rows",
            detail=f"“{chat.name}” has no conversations in its training part.",
            next_step="Move rows from the validation or test part into the training part, and "
            "freeze a new version.",
        )
    if chat.train_rows < FEWEST_ROWS:
        return MissingData(
            code="training.too_few_rows",
            detail=f"“{chat.name}” has {chat.train_rows} rows to train on. That is too few to "
            f"learn from. It needs at least {FEWEST_ROWS}, and 50 to 100 to see an effect.",
            next_step="Add more good examples, and freeze a new version.",
        )
    return None


def _missing_pairs(pairs: DataShape) -> MissingData | None:
    if RowKind.PREFERENCE not in pairs.kinds:
        return MissingData(
            code="training.no_pairs",
            detail=f"“{pairs.name}” has no pairs of a better and a worse answer.",
            next_step="Choose a dataset version with preference pairs.",
        )
    if pairs.train_rows < FEWEST_ROWS:
        return MissingData(
            code="training.too_few_pairs",
            detail=f"“{pairs.name}” has {pairs.train_rows} pairs to train on. That is too few to "
            f"learn from. It needs at least {FEWEST_ROWS}.",
            next_step="Add more pairs of a better and a worse answer, and freeze a new version.",
        )
    return None


def _only_second(advice: Sequence[SettingAdvice]) -> list[SettingAdvice]:
    """Preferences without a first part: they are the first part of the run file."""
    kept = [
        one
        for one in advice
        if not one.field.startswith("stages[0]") or one.field.rpartition(".")[2] in SHARED
    ]
    return [
        one.model_copy(update={"field": one.field.replace("stages[1]", "stages[0]")})
        for one in kept
    ]


def _sft(chat: DataShape) -> MethodAdvice:
    return MethodAdvice(
        method=Method.SFT,
        dataset_version_id=chat.version_id,
        name="Learn from answers (SFT)",
        why=f"“{chat.name}” has {chat.train_rows:,} conversations with an answer. That is what "
        "this method learns from, and guides say to begin with it.",
        source=AXOLOTL,
    )


def _dpo(pairs: DataShape, run_name: str | None) -> MethodAdvice:
    """`run_name` is the run whose adapter it goes on from, when there is no first part."""
    begins = (
        f"the adapter of “{run_name}”, and learns only what is still wrong."
        if run_name
        else "the adapter of the first part, because both together usually work better than "
        "preferences alone."
    )
    return MethodAdvice(
        method=Method.DPO,
        dataset_version_id=pairs.version_id,
        name="Learn from preferences (DPO)" if run_name else "Then learn from preferences (DPO)",
        why=f"“{pairs.name}” has {pairs.train_rows:,} pairs of a better and a worse answer. This "
        f"method learns the difference. It goes on from {begins}",
        source=TOGETHER,
    )


def _bits(
    models: Sequence[ModelShape], unknown: Sequence[str], gpu_bytes: int | None
) -> SettingAdvice:
    largest = max(models, key=lambda model: model.weights_bytes or 0, default=None)
    size = largest.weights_bytes if largest else None
    bits, why = 4, "4 bits, because nobody knows whether more fit into the memory."
    if gpu_bytes is None:
        bits, why = 16, "16 bits, because fewer need a GPU, and this target has none."
    elif largest and size and not unknown:
        room = size <= gpu_bytes // 2
        bits = 16 if room else 4
        why = (
            f"{bits} bits, because the weights of {largest.name} alone would take "
            f"{_gb(size)} of {_gb(gpu_bytes)} in 16 bits. "
        ) + (
            "That leaves half of the memory for the training itself."
            if room
            else "The training itself needs about half of the memory."
        )
    return SettingAdvice(
        field="precision.weights_bits",
        value=bits,
        what="Fewer bits need less memory, and the answers can get a little worse.",
        why=why,
        source=AXOLOTL,
    )


def _supervised(
    rows: int,
    models: Sequence[ModelShape],
    unknown: Sequence[str],
    chat: DataShape | None,
    preferences: DataShape | None,
    changed: Mapping[str, Any],
) -> list[SettingAdvice]:
    if rows < FEW_ROWS:
        epochs, count = 3.0, f"only {rows:,} rows" if rows else "nobody knows yet how many rows"
    elif rows < MANY_ROWS:
        epochs, count = 2.0, f"{rows:,} rows"
    else:
        epochs, count = 1.0, f"as many as {rows:,} rows"
    large = [m.name for m in models if (m.parameters or 0) >= LARGE_MODEL]
    slow = bool(large or unknown)
    batch = 1 if unknown else 2
    chosen_batch = _whole(changed.get("stages[0].settings.batch_size")) or batch
    accumulation = max(1, ROWS_PER_STEP // chosen_batch)
    while rows and accumulation > 1 and rows // (chosen_batch * accumulation) < STEPS_PER_EPOCH:
        accumulation //= 2
    per_step = chosen_batch * accumulation
    return [
        SettingAdvice(
            field="stages[0].settings.epochs",
            value=epochs,
            what="How often the model sees each row.",
            why=f"{epochs:g}, because there are {count}. The guide says 1 to 3. That fewer rows "
            "get more epochs is our choice.",
            source=UNSLOTH,
            safe_low=1,
            safe_high=5,
        ),
        SettingAdvice(
            field="stages[0].settings.learning_rate",
            value=1e-4 if slow else 2e-4,
            what="How large each step is.",
            why=f"1e-4, half of the usual value, because {_listed(large)} is large."
            if large
            else "1e-4, half of the usual value, to be careful with a model of unknown size."
            if slow
            else "2e-4 is where this paper and most guides begin with adapters.",
            source=QLORA,
            safe_low=1e-5,
            safe_high=1e-3,
        ),
        SettingAdvice(
            field="stages[0].settings.scheduler",
            value="linear",
            what="How the learning rate changes after the warm-up.",
            why="It falls evenly to zero, so that the last steps are small.",
            source=UNSLOTH,
        ),
        SettingAdvice(
            field="stages[0].settings.warmup_ratio",
            value=0.05,
            what="The part of the steps in which the learning rate rises.",
            why="5%, the lower end of what the guide says (5 to 10%).",
            source=UNSLOTH,
            safe_low=0,
            safe_high=0.2,
        ),
        SettingAdvice(
            field="stages[0].settings.batch_size",
            value=batch,
            what="Rows on the GPU at the same moment. Fewer need less memory.",
            why="1, to be careful with a model of unknown size."
            if unknown
            else "2 needs little memory. The next setting makes up for it.",
            source=None if unknown else UNSLOTH,
            safe_low=1,
            safe_high=MOST_ROWS_PER_STEP,
        ),
        SettingAdvice(
            field="stages[0].settings.gradient_accumulation",
            value=accumulation,
            what="Batches that are added up before the model changes.",
            why=f"{accumulation}, so that {per_step} rows make one step, as the guide says."
            if per_step == ROWS_PER_STEP
            else f"{accumulation}, so that {per_step} rows make one step. The guide says "
            f"{ROWS_PER_STEP}, and with {rows:,} rows that would be very few steps.",
            source=UNSLOTH,
            safe_low=1,
            safe_high=max(1, MOST_ROWS_PER_STEP // chosen_batch),
        ),
        _longest(models, [one for one in (chat, preferences) if one]),
    ]


def _longest(models: Sequence[ModelShape], data: Sequence[DataShape]) -> SettingAdvice:
    need = max((one.longest_tokens for one in data), default=0)
    fits = next((length for length in LENGTHS if need <= length), LENGTHS[-1])
    if need == 0:
        fits, why = 2048, "2,048 holds most conversations."
    elif need > LENGTHS[-1]:
        why = (
            f"{LENGTHS[-1]:,}, although the longest row has about {need:,} tokens. More would "
            "take a lot of memory. The run says how many rows it cut."
        )
    else:
        why = f"{fits:,}, because the longest row has about {need:,} tokens."
    limits = [model.context_length for model in models if model.context_length]
    if limits and fits > min(limits):
        fits = min(limits)
        why = f"{fits:,}, because one of the models cannot read more at once."
    return SettingAdvice(
        field="stages[0].settings.max_length",
        value=fits,
        what="Longer rows are cut at their end. A lower number needs less memory.",
        why=why,
        source=None,
        safe_low=min(128, fits),
        safe_high=min(32_768, *limits) if limits else 32_768,
    )


def _adapter(rows: int, changed: Mapping[str, Any]) -> list[SettingAdvice]:
    rank = 32 if rows >= MANY_ROWS else 16
    chosen = _whole(changed.get("adapter.rank")) or rank
    return [
        SettingAdvice(
            field="adapter.rank",
            value=rank,
            what="The size of the adapter. A higher one can learn more, and needs more memory.",
            why=f"{rank}, because there are "
            + (f"as many as {rows:,} rows." if rank == 32 else f"fewer than {MANY_ROWS:,} rows.")
            + " The guide says 16 or 32.",
            source=UNSLOTH,
            safe_low=4,
            safe_high=128,
        ),
        SettingAdvice(
            field="adapter.alpha",
            value=min(4096, 2 * chosen),
            what="How strongly the adapter counts, compared with its rank.",
            why=f"{min(4096, 2 * chosen)}, twice the rank of {chosen}. The guide says once or "
            "twice the rank. With twice, the learning rate can stay the same for every rank.",
            source=UNSLOTH,
            safe_low=max(1, chosen // 2),
            safe_high=2 * chosen,
        ),
        SettingAdvice(
            field="adapter.dropout",
            value=0.0,
            what="Leaves out parts by chance, against learning by heart.",
            why="0%, because the early stop already guards against that.",
            source=UNSLOTH,
            safe_low=0,
            safe_high=0.1,
        ),
    ]


def _preferences() -> list[SettingAdvice]:
    return [
        SettingAdvice(
            field="stages[1].settings.epochs",
            value=1.0,
            what="How often the model sees each pair.",
            why="1, as in the training of this well-known model.",
            source=ZEPHYR,
            safe_low=1,
            safe_high=3,
        ),
        SettingAdvice(
            field="stages[1].settings.learning_rate",
            value=5e-6,
            what="How large each step is.",
            why="5e-6, much smaller than for the first part, so that it does not undo what the "
            "model has learned.",
            source=ZEPHYR,
            safe_low=5e-7,
            safe_high=5e-5,
        ),
        SettingAdvice(
            field="stages[1].settings.beta",
            value=0.1,
            what="A higher one keeps the model closer to where it started.",
            why="0.1 is the usual value. The guide calls 0.05 to 0.9 useful.",
            source=TOGETHER,
            safe_low=0.05,
            safe_high=0.9,
        ),
    ]


SHARED = ("batch_size", "gradient_accumulation", "max_length")
"""Both parts use the same values, because they need the same memory."""


def _stages(values: Mapping[str, SettingValue], preferences: bool) -> list[Settings]:
    first = _part(values, "stages[0].settings.")
    stages = [Settings(**first)]
    if preferences:
        second = _part(values, "stages[1].settings.")
        shared = {name: first[name] for name in SHARED}
        # The warm-up and the scheduler of the same training as the learning rate (ZEPHYR).
        stages.append(Settings(**shared, **second, warmup_ratio=0.1, scheduler="cosine"))
    return stages


def _part(values: Mapping[str, SettingValue], start: str) -> dict[str, Any]:
    return {name.removeprefix(start): v for name, v in values.items() if name.startswith(start)}


# --- Values that need a confirmation, and those that cannot work ----------------------


def unusual(spec: RunSpec, only: Sequence[str] | None = None) -> list[UnusualSetting]:
    """The values outside their safe range. `only` limits the look to some fields."""
    values = _values(spec)
    # The ranges do not depend on the data, except for what `changed` says.
    advice = recommend(None, None, [], gpu_bytes=None, changed=values).settings
    ranges = {one.field: one for one in advice}
    for one in _preferences():
        ranges[one.field] = one
    found = []
    for field, value in values.items():
        rule = _rule(field, spec, ranges)
        if rule is None or rule.safe_low is None or rule.safe_high is None:
            continue
        if only is not None and field not in only:
            continue
        if isinstance(value, str) or rule.safe_low <= value <= rule.safe_high:
            continue
        found.append(
            UnusualSetting(
                field=field,
                value=value,
                safe_low=rule.safe_low,
                safe_high=rule.safe_high,
                why=_risk(field, value > rule.safe_high),
            )
        )
    return found


def _rule(field: str, spec: RunSpec, ranges: Mapping[str, SettingAdvice]) -> SettingAdvice | None:
    """The first part has the rules of SFT and the second those of DPO. Here it is the method of
    the stage that counts, wherever it stands."""
    if not field.startswith("stages["):
        return ranges.get(field)
    number, name = int(field[7 : field.index("]")]), field.rpartition(".")[2]
    stage = spec.stages[number]
    if stage.method is Method.DPO and (own := ranges.get(f"stages[1].settings.{name}")):
        return own
    rule = ranges.get(f"stages[0].settings.{name}")
    if rule and name == "gradient_accumulation":
        most = max(1, MOST_ROWS_PER_STEP // stage.settings.batch_size)
        return rule.model_copy(update={"safe_high": most})
    return rule


_RISKS: Mapping[str, tuple[str, str]] = {
    "epochs": (
        "Some rows would never be seen.",
        "The model probably learns the rows by heart, and gets worse at everything else.",
    ),
    "learning_rate": (
        "The model would hardly change.",
        "The training can become unstable, and the model can forget what it knew.",
    ),
    "warmup_ratio": ("", "Much of the training would run with steps that are too small."),
    "batch_size": ("", "Adapters learn worse from large steps, and it needs much memory."),
    "gradient_accumulation": (
        "",
        f"More than {MOST_ROWS_PER_STEP} rows would make one step. Adapters learn worse from "
        "large steps.",
    ),
    "max_length": (
        "Most rows would lose a part of their answer.",
        "It needs a lot of memory.",
    ),
    "rank": (
        "The adapter would be too small to learn much.",
        "The adapter needs much memory, and hardly learns more.",
    ),
    "alpha": (
        "The adapter would hardly count.",
        "The adapter counts so strongly that the training can become unstable.",
    ),
    "dropout": ("", "The adapter would learn slowly."),
    "beta": (
        "The model can drift far from where it started.",
        "The model would hardly learn from the pairs.",
    ),
    "patience": ("", "The run would go on long after the model has stopped to get better."),
}


_NAMES: Mapping[str, str] = {
    "epochs": "Epochs",
    "learning_rate": "Learning rate",
    "warmup_ratio": "Warm-up",
    "batch_size": "Batch size",
    "gradient_accumulation": "Batches per step",
    "max_length": "Longest row",
    "rank": "Rank",
    "alpha": "Alpha",
    "dropout": "Dropout",
    "beta": "Beta",
    "patience": "Checks without a lower loss",
}
"""As the screen calls them."""


def _risk(field: str, too_high: bool) -> str:
    return _RISKS[field.rpartition(".")[2]][too_high]


def _values(spec: RunSpec) -> dict[str, SettingValue]:
    values: dict[str, SettingValue] = {
        "adapter.rank": spec.adapter.rank,
        "adapter.alpha": spec.adapter.alpha,
        "adapter.dropout": spec.adapter.dropout,
        "validation.patience": spec.validation.patience,
    }
    for number, stage in enumerate(spec.stages):
        for name, value in stage.settings.model_dump(mode="json").items():
            if name in _RISKS and value is not None:
                values[f"stages[{number}].settings.{name}"] = value
    return values


class UnusualValueError(TrainingError):
    code = "training.unusual_value"
    status = 409
    next_step = "Look at these values. Confirm them, or go back to the recommended ones."


def require_confirmed(found: Sequence[UnusualSetting], confirmed: Sequence[str]) -> None:
    """Raises when a value outside its safe range was not confirmed by name."""
    open_ones = [one for one in found if one.field not in confirmed]
    if open_ones:
        raise UnusualValueError(
            "Some values are outside their safe range: "
            + " ".join(
                f"{_NAMES[one.field.rpartition('.')[2]]} (`{one.field}`) is {one.value}, and "
                f"{one.safe_low:g} to {one.safe_high:g} is safe. {one.why}"
                for one in open_ones
            )
        )


# --- Small helpers --------------------------------------------------------------------


def _whole(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and value >= 1 else None


def _gb(size: int) -> str:
    if size < 100_000_000:
        return f"{max(1, round(size / 1e6))} MB"
    return f"{size / 1e9:.0f} GB" if size >= 10_000_000_000 else f"{size / 1e9:.1f} GB"


def _listed(names: Sequence[str]) -> str:
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
