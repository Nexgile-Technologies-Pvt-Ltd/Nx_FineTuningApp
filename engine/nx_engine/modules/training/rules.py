"""Which method and which settings fit the data. docs/decisions/E14.6.md and E14.9.md explain each
rule.

Everything here is a calculation from facts: number and length of the rows, their kind, the size
of the models and of the GPU. The same facts always give the same answer. Each answer carries its
reason, and the guide that it comes from. No guide means that it is our own choice.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

from nx_engine.contracts.training import (
    Adapter,
    AdapterType,
    Checkpoints,
    Method,
    Precision,
    Reinforcement,
    RunSpec,
    Settings,
    TrainingError,
    Validation,
)

from .data import Form
from .facts import (
    TEXT_LENGTH,
    Begin,
    DataShape,
    Fixed,
    Guide,
    MissingData,
    ModelShape,
    Part,
    listed,
    missing_in,
    size_text,
)
from .guides import (
    AXOLOTL,
    GRPO_DEFAULTS,
    KTO,
    ORPO,
    PRETRAINING,
    QLORA,
    RETRIEVAL,
    TOGETHER,
    UNSLOTH,
    ZEPHYR,
    ZEPHYR_FULL,
)
from .offers import METHODS, Offer, offers_for

SEED = 42
FIRST_EFFECT_ROWS = 50
FEW_ROWS = 1_000
MANY_ROWS = 10_000
ROWS_PER_STEP = 16
MOST_ROWS_PER_STEP = 32
STEPS_PER_EPOCH = 20
"""With few rows, fewer of them go into one step, so that there are still this many steps."""
KTO_BATCH = 4
"""TRL: at least 4 rows in one batch for KTO."""
LARGE_MODEL = 30_000_000_000
LENGTHS = (512, 1024, 2048, 4096, 8192)

FACTS = (
    "Do not tune to teach facts. In a study, retrieval beat fine-tuning by 19 to 31 points on new "
    "facts. In a second one, a model that was trained on facts it did not know answered 25.8% "
    "right, against 43.2% after training on facts it partly knew. For facts that the model "
    "should look up, use retrieval instead."
)
"""From docs/requirements.md, "Do not tune to teach facts"."""


# --- The answer -----------------------------------------------------------------------


SettingValue = int | float | str


class MethodAdvice(Fixed):
    method: Method
    dataset_version_id: str
    name: str
    why: str
    source: Guide | None


class SettingAdvice(Fixed):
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


class Caution(Fixed):
    """A risk of the chosen method that the data cannot show. Our own sentence, never a row."""

    warning: str
    source: Guide | None


class Recommendation(Fixed):
    methods: list[MethodAdvice]
    """The chosen methods that fit the data, in the order of the stages."""
    missing: MissingData | None
    """Set when the data does not fit a chosen method. The settings are then careful ones."""
    settings: list[SettingAdvice]
    stages: list[Settings]
    """The same values, complete, as they go into a run file. One for each stage."""
    adapter: Adapter
    precision: Precision
    validation: Validation
    checkpoints: Checkpoints
    seed: int
    notes: list[str]
    offers: list[Offer]
    """Every method that can be chosen here, and whether the data fits it."""
    cautions: list[Caution]


class UnusualSetting(Fixed):
    """A value that can work, and that needs a confirmation."""

    field: str
    value: SettingValue
    safe_low: float
    safe_high: float
    why: str


# --- The rules ------------------------------------------------------------------------


def recommend(
    parts: Sequence[Part],
    models: Sequence[ModelShape],
    *,
    gpu_bytes: int | None,
    changed: Mapping[str, Any] | None = None,
    begin: Begin | None = None,
    tuning: AdapterType = AdapterType.LORA,
    on_a_mac: bool = False,
) -> Recommendation:
    """`parts` are the stages of the run, in their order. With an adapter to begin with, or with
    a method that needs no first part, preferences alone are enough. `changed` holds what the
    user has set already, as run file fields. Settings that depend on one of these follow it."""
    changed = changed or {}
    parts = list(parts) or [Part(Method.SFT)]
    tuning = begin.adapter.type if begin else tuning
    missing = _missing(parts, begin, tuning)
    first = parts[0]
    rows = first.rows
    notes: list[str] = []
    unknown = [model.name for model in models if model.parameters is None]
    if unknown:
        notes.append(
            f"The catalogue does not know how large {listed(unknown)} is. So the settings are "
            "careful ones: smaller steps, fewer rows at a time and fewer bits."
        )
    if first.method is Method.SFT and missing is None and rows < FIRST_EFFECT_ROWS:
        notes.append(
            f"{rows} rows are few. OpenAI's guide sees the first improvements with 50 to 100 "
            "good examples."
        )
    if begin is not None:
        notes.append(
            "Rank, alpha and layers stay as they are, because they belong to the adapter that this "
            "run goes on from."
        )
    advice = [
        _bits(models, unknown, gpu_bytes, tuning),
        *_rows_per_step(first, unknown, changed),
        _longest(models, parts),
    ]
    for number, part in enumerate(parts):
        if part.method.compares:
            advice += _comparing(number, part, begin)
        else:
            advice += _learning(number, part, models, unknown, tuning)
    if begin is None and tuning is not AdapterType.NONE:
        advice += _adapter(rows, changed)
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
    return Recommendation(
        methods=[
            _method(number, part, begin)
            for number, part in enumerate(parts)
            if part.data is not None and missing_in(part) is None
        ],
        missing=missing,
        settings=advice,
        stages=_stages(values, parts),
        adapter=begin.adapter if begin else Adapter(type=tuning, **_part(values, "adapter.")),
        precision=Precision(**_part(values, "precision.")),
        validation=Validation(**_part(values, "validation.")),
        checkpoints=Checkpoints(),
        seed=SEED,
        notes=notes,
        offers=offers_for(
            parts, models, gpu_bytes=gpu_bytes, tuning=tuning, begin=begin, on_a_mac=on_a_mac
        ),
        cautions=[Caution(warning=FACTS, source=RETRIEVAL)]
        if any(part.method is Method.CONTINUED_PRETRAINING for part in parts)
        else [],
    )


def _missing(parts: Sequence[Part], begin: Begin | None, tuning: AdapterType) -> MissingData | None:
    for part in parts:
        if found := missing_in(part):
            return found
    if parts[0].method is Method.DPO and begin is None:
        return MissingData(
            code="training.needs_first_part",
            detail="DPO goes on from a model that has learned from answers, and no first part is "
            "chosen.",
            next_step="Choose a dataset version with conversations for the first part. Or choose "
            "ORPO or KTO, which learn from pairs alone.",
        )
    comparing = [part.method.short_name for part in parts if part.method.needs_reference]
    if comparing and tuning is AdapterType.NONE:
        return MissingData(
            code="training.method_needs_adapter",
            detail=f"{listed(comparing)} compares the model with a frozen copy of itself. With "
            "all weights that would be a second whole model in memory.",
            next_step="Train an adapter, or choose ORPO, which needs no copy.",
        )
    return None


def _method(number: int, part: Part, begin: Begin | None) -> MethodAdvice:
    data = part.data
    assert data is not None
    name, rows = data.name, part.rows
    words = METHODS[part.method]
    goes_on = (
        f" It goes on from the adapter of “{begin.run_name}”, and learns only what is still wrong."
        if begin and number == 0
        else " It goes on from the first part, because both together usually work better than "
        "preferences alone."
        if number > 0
        else ""
    )
    match part.method:
        case Method.SFT:
            why = (
                f"“{name}” has {rows:,} conversations with an answer. That is what this method "
                "learns from, and guides say to begin with it."
            )
        case Method.CONTINUED_PRETRAINING:
            why = (
                f"“{name}” has plain text for about {rows:,} rows of up to {TEXT_LENGTH:,} tokens. "
                "This method learns the text itself, every word of it."
            )
        case Method.DPO:
            why = (
                f"“{name}” has {rows:,} pairs of a better and a worse answer. This method learns "
                f"the difference.{goes_on}"
            )
        case Method.KTO:
            bad = data.contents.of(Form.PAIR)
            why = (
                f"“{name}” has {rows - bad:,} good and {bad:,} bad answers. This method learns "
                f"from each answer alone whether it is good or bad.{goes_on}"
            )
        case Method.ORPO:
            why = (
                f"“{name}” has {rows:,} pairs of a better and a worse answer. This method learns "
                "the better answer and the difference in one go"
                + (f".{goes_on}" if goes_on else ", without a first part.")
            )
        case Method.GRPO:
            why = (
                f"“{name}” has {rows:,} questions with an answer. The model answers each question "
                "several times, the graders compare each answer with the one of the row, and it "
                "learns to write the answers that pass."
            )
        case Method.DISTIL_ON_POLICY:
            raise ValueError("On-policy distillation has a screen of its own.")
    return MethodAdvice(
        method=part.method,
        dataset_version_id=data.version_id,
        name=f"Then {words.name[0].lower()}{words.name[1:]}" if number > 0 else words.name,
        why=why,
        source=words.source,
    )


def _bits(
    models: Sequence[ModelShape],
    unknown: Sequence[str],
    gpu_bytes: int | None,
    tuning: AdapterType,
) -> SettingAdvice:
    largest = max(models, key=lambda model: model.weights_bytes or 0, default=None)
    size = largest.weights_bytes if largest else None
    bits, why = 4, "4 bits, because nobody knows whether more fit into the memory."
    source: Guide | None = AXOLOTL
    if tuning is AdapterType.NONE:
        bits, source = 16, None
        why = "16 bits, because every weight trains, and weights in 8 or 4 bits cannot."
    elif gpu_bytes is None:
        bits, why = 16, "16 bits, because fewer need a GPU, and this target has none."
    elif largest and size and not unknown:
        room = size <= gpu_bytes // 2
        bits = 16 if room else 4
        why = (
            f"{bits} bits, because the weights of {largest.name} alone would take "
            f"{size_text(size)} of {size_text(gpu_bytes)} in 16 bits. "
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
        source=source,
    )


def _epochs(number: int, rows: int, what: str) -> SettingAdvice:
    if rows < FEW_ROWS:
        epochs, count = 3.0, f"only {rows:,} rows" if rows else "nobody knows yet how many rows"
    elif rows < MANY_ROWS:
        epochs, count = 2.0, f"{rows:,} rows"
    else:
        epochs, count = 1.0, f"as many as {rows:,} rows"
    return SettingAdvice(
        field=f"stages[{number}].settings.epochs",
        value=epochs,
        what=f"How often the model sees each {what}.",
        why=f"{epochs:g}, because there are {count}. The guide says 1 to 3. That fewer rows get "
        "more epochs is our choice.",
        source=UNSLOTH,
        safe_low=1,
        safe_high=5,
    )


def _learning(
    number: int,
    part: Part,
    models: Sequence[ModelShape],
    unknown: Sequence[str],
    tuning: AdapterType,
) -> list[SettingAdvice]:
    """Answers and plain text."""
    large = [m.name for m in models if (m.parameters or 0) >= LARGE_MODEL]
    field = f"stages[{number}].settings."
    if part.method is Method.GRPO:
        rate = SettingAdvice(
            field=f"{field}learning_rate",
            value=1e-6,
            what="How large each step is.",
            why="1e-6, the default of TRL for reinforcement tuning. Its rewards come from "
            "answers that the model wrote itself, so small steps keep it from running after a "
            "lucky reward.",
            source=GRPO_DEFAULTS,
            safe_low=1e-7,
            safe_high=1e-4,
        )
    elif tuning is AdapterType.NONE:
        rate = SettingAdvice(
            field=f"{field}learning_rate",
            value=2e-5,
            what="How large each step is.",
            why="2e-5, as in the full training of this well-known model. All weights change, so "
            "the steps are much smaller than for an adapter.",
            source=ZEPHYR_FULL,
            safe_low=1e-6,
            safe_high=1e-4,
        )
    elif part.method is Method.CONTINUED_PRETRAINING:
        rate = SettingAdvice(
            field=f"{field}learning_rate",
            value=5e-5,
            what="How large each step is.",
            why="5e-5, as the guide says for continued pretraining. Smaller steps than for "
            "answers, so that the model keeps what it knew.",
            source=PRETRAINING,
            safe_low=1e-6,
            safe_high=5e-4,
        )
    else:
        slow = bool(large or unknown)
        rate = SettingAdvice(
            field=f"{field}learning_rate",
            value=1e-4 if slow else 2e-4,
            what="How large each step is.",
            why=f"1e-4, half of the usual value, because {listed(large)} is large."
            if large
            else "1e-4, half of the usual value, to be careful with a model of unknown size."
            if slow
            else "2e-4 is where this paper and most guides begin with adapters.",
            source=QLORA,
            safe_low=1e-5,
            safe_high=1e-3,
        )
    return [
        _epochs(number, part.rows, "row"),
        rate,
        SettingAdvice(
            field=f"{field}scheduler",
            value="linear",
            what="How the learning rate changes after the warm-up.",
            why="It falls evenly to zero, so that the last steps are small.",
            source=UNSLOTH,
        ),
        SettingAdvice(
            field=f"{field}warmup_ratio",
            value=0.05,
            what="The part of the steps in which the learning rate rises.",
            why="5%, the lower end of what the guide says (5 to 10%).",
            source=UNSLOTH,
            safe_low=0,
            safe_high=0.2,
        ),
    ]


def _rows_per_step(
    first: Part, unknown: Sequence[str], changed: Mapping[str, Any]
) -> list[SettingAdvice]:
    """Batch size and batches per step of the first stage. The others share them."""
    rows = first.rows
    kto = first.method is Method.KTO
    batch = KTO_BATCH if kto else 1 if unknown else 2
    chosen = _whole(changed.get("stages[0].settings.batch_size")) or batch
    accumulation = max(1, ROWS_PER_STEP // chosen)
    while rows and accumulation > 1 and rows // (chosen * accumulation) < STEPS_PER_EPOCH:
        accumulation //= 2
    if first.method is Method.GRPO:
        # The answers to one question are compared within one step.
        group = Reinforcement().answers_per_question
        least = group // math.gcd(chosen, group)
        accumulation = max(least, max(1, ROWS_PER_STEP // chosen) // least * least)
    per_step = chosen * accumulation
    if kto:
        why, source = (
            f"{KTO_BATCH}, because KTO estimates from the other rows of a batch how far the model "
            f"has moved. The guide says at least {KTO_BATCH}.",
            KTO,
        )
    elif unknown:
        why, source = "1, to be careful with a model of unknown size.", None
    else:
        why, source = "2 needs little memory. The next setting makes up for it.", UNSLOTH
    return [
        SettingAdvice(
            field="stages[0].settings.batch_size",
            value=batch,
            what="Rows on the GPU at the same moment. Fewer need less memory.",
            why=why,
            source=source,
            safe_low=2 if kto else 1,
            safe_high=MOST_ROWS_PER_STEP,
        ),
        SettingAdvice(
            field="stages[0].settings.gradient_accumulation",
            value=accumulation,
            what="Batches that are added up before the model changes.",
            why=f"{accumulation}, so that {per_step} answers make one step: "
            f"{per_step // Reinforcement().answers_per_question} questions, each answered "
            f"{Reinforcement().answers_per_question} times."
            if first.method is Method.GRPO
            else f"{accumulation}, so that {per_step} rows make one step, as the guide says."
            if per_step == ROWS_PER_STEP
            else f"{accumulation}, so that {per_step} rows make one step. The guide says "
            f"{ROWS_PER_STEP}, and with {rows:,} rows that would be very few steps.",
            source=UNSLOTH,
            safe_low=1,
            safe_high=max(1, MOST_ROWS_PER_STEP // chosen),
        ),
    ]


def _longest(models: Sequence[ModelShape], parts: Sequence[Part]) -> SettingAdvice:
    data = [(part.data, part.method) for part in parts if part.data]
    need = max((one.longest_for(method) for one, method in data), default=0)
    texts = [
        one.contents.longest_for(method)
        for one, method in data
        if method is Method.CONTINUED_PRETRAINING
    ]
    fits = next((length for length in LENGTHS if need <= length), LENGTHS[-1])
    if need == 0:
        fits, why = 2048, "2,048 holds most conversations."
    elif need > LENGTHS[-1]:
        why = (
            f"{LENGTHS[-1]:,}, although the longest row has about {need:,} tokens. More would "
            "take a lot of memory. The run says how many rows it cut."
        )
    elif texts and max(texts) > TEXT_LENGTH:
        why = (
            f"{fits:,}, because longer texts become several rows. The longest text has about "
            f"{max(texts):,} tokens."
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


def _comparing(number: int, part: Part, begin: Begin | None) -> list[SettingAdvice]:
    """Good and bad answers."""
    field = f"stages[{number}].settings."
    method = part.method
    found: list[SettingAdvice] = []
    if method is Method.ORPO and number == 0 and begin is None:
        found.append(_epochs(number, part.rows, "pair"))  # It learns the answers too.
    else:
        found.append(
            SettingAdvice(
                field=f"{field}epochs",
                value=1.0,
                what=f"How often the model sees each {'answer' if method is Method.KTO else 'pair'}.",
                why="1, as in the training of this well-known model."
                if method is Method.DPO
                else "1, as for DPO. The guide of KTO says to train longer rather than with a "
                "higher learning rate, so more epochs are safe."
                if method is Method.KTO
                else "1, because a first part has learned the answers already.",
                source=ZEPHYR if method is Method.DPO else None,
                safe_low=1,
                safe_high=3,
            )
        )
    match method:
        case Method.KTO:
            rate, low, high, source = 1e-6, 5e-7, 5e-6, KTO
            rate_why = (
                "1e-6, the default of TRL. Its guide says that with a beta of 0.1 it should "
                "typically not be higher, and that 5e-7 to 5e-6 work."
            )
            beta, beta_low, beta_high = 0.1, 0.05, 0.9
            beta_why = "0.1, the default of TRL."
        case Method.ORPO:
            rate, low, high, source = 8e-6, 1e-6, 5e-5, ORPO
            rate_why = "8e-6, as in the paper."
            beta, beta_low, beta_high = 0.1, 0.05, 1.0
            beta_why = "0.1, as in the paper. It says how much the difference counts beside the "
            beta_why += "better answer."
        case _:
            rate, low, high, source = 5e-6, 5e-7, 5e-5, ZEPHYR
            rate_why = (
                "5e-6, much smaller than for the first part, so that it does not undo what the "
                "model has learned."
            )
            beta, beta_low, beta_high = 0.1, 0.05, 0.9
            beta_why = "0.1 is the usual value. The guide calls 0.05 to 0.9 useful."
    found += [
        SettingAdvice(
            field=f"{field}learning_rate",
            value=rate,
            what="How large each step is.",
            why=rate_why,
            source=source,
            safe_low=low,
            safe_high=high,
        ),
        SettingAdvice(
            field=f"{field}beta",
            value=beta,
            what="How much the difference between good and bad answers counts."
            if method is Method.ORPO
            else "A higher one keeps the model closer to where it started.",
            why=beta_why,
            source=TOGETHER if method is Method.DPO else source,
            safe_low=beta_low,
            safe_high=beta_high,
        ),
    ]
    if method is Method.KTO and number > 0:
        # The first stage may have fewer rows in a batch, and KTO needs its own.
        found += [
            SettingAdvice(
                field=f"{field}batch_size",
                value=KTO_BATCH,
                what="Rows on the GPU at the same moment. Fewer need less memory.",
                why=f"{KTO_BATCH}, because KTO estimates from the other rows of a batch how far "
                f"the model has moved. The guide says at least {KTO_BATCH}.",
                source=KTO,
                safe_low=2,
                safe_high=MOST_ROWS_PER_STEP,
            ),
            SettingAdvice(
                field=f"{field}gradient_accumulation",
                value=ROWS_PER_STEP // KTO_BATCH,
                what="Batches that are added up before the model changes.",
                why=f"{ROWS_PER_STEP // KTO_BATCH}, so that {ROWS_PER_STEP} answers make one "
                "step. The guide says 16 to 128.",
                source=KTO,
                safe_low=1,
                safe_high=MOST_ROWS_PER_STEP // KTO_BATCH,
            ),
        ]
    return found


SHARED = ("batch_size", "gradient_accumulation", "max_length")
"""All stages use the values of the first one, because they need the same memory. A stage can
have its own, such as KTO."""


def _stages(values: Mapping[str, SettingValue], parts: Sequence[Part]) -> list[Settings]:
    first = _part(values, "stages[0].settings.")
    shared = {name: first[name] for name in SHARED if name in first}
    found = []
    for number, part in enumerate(parts):
        own = _part(values, f"stages[{number}].settings.")
        # The warm-up and the scheduler of the same training as the learning rate (ZEPHYR).
        fixed = {"warmup_ratio": 0.1, "scheduler": "cosine"} if part.method.compares else {}
        found.append(Settings(**(shared | fixed | own)))
    return found


def _part(values: Mapping[str, SettingValue], start: str) -> dict[str, Any]:
    return {name.removeprefix(start): v for name, v in values.items() if name.startswith(start)}


# --- Values that need a confirmation, and those that cannot work ----------------------


def unusual(spec: RunSpec, only: Sequence[str] | None = None) -> list[UnusualSetting]:
    """The values outside their safe range. `only` limits the look to some fields."""
    values = _values(spec)
    # The ranges do not depend on the data, except for what `changed` says.
    parts = [Part(stage.method) for stage in spec.stages]
    advice = recommend(parts, [], gpu_bytes=None, changed=values, tuning=spec.adapter.type).settings
    ranges = {one.field: one for one in advice}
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
    """Each stage has the rules of its own method. A stage without its own batch has that of the
    first one."""
    if not field.startswith("stages["):
        return ranges.get(field)
    number, name = int(field[7 : field.index("]")]), field.rpartition(".")[2]
    stage = spec.stages[number]
    rule = ranges.get(field) or ranges.get(f"stages[0].settings.{name}")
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
    "batch_size": (
        "KTO would compare too few answers with each other.",
        "Adapters learn worse from large steps, and it needs much memory.",
    ),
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


def _whole(value: Any) -> int | None:
    return int(value) if isinstance(value, int | float) and value >= 1 else None


__all__ = ["Begin", "DataShape", "MissingData", "ModelShape", "Part", "Recommendation", "recommend"]
