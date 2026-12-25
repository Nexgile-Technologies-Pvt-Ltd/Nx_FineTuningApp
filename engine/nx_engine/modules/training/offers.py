"""The methods that somebody can choose, with a short text that says when to use each and when
not. A method is offered only when the data fits it (TRN-11)."""

from __future__ import annotations

from collections.abc import Sequence
from enum import StrEnum

from nx_engine.contracts.training import EXPERIMENTAL, AdapterType, Method

from .apple import DPO as NOT_ON_A_MAC
from .apple import REINFORCEMENT
from .facts import Begin, DataShape, Fixed, Guide, ModelShape, Part, listed, missing_in, size_text
from .guides import AXOLOTL, GRPO, KTO, ORPO, PEFT_DORA, PRETRAINING, TOGETHER

FULL_BYTES = 16
"""For each parameter: the weight, its gradient and two numbers of the optimiser, in 32 bits."""


class Place(StrEnum):
    """What a choice is about."""

    FIRST = "first"
    """The method of the first part."""
    PAIRS = "pairs"
    """The method for better and worse answers."""
    TUNING = "tuning"
    """What is trained: an adapter or every weight."""


class Offer(Fixed):
    place: Place
    value: str
    """As the run file says it, such as `kto` or `dora`."""
    name: str
    when: str
    when_not: str
    source: Guide
    experimental: bool
    """The training library may change or remove it at any time."""
    chosen: bool
    fits: bool
    reason: str | None = None
    """Why it does not fit."""


class _Words(Fixed):
    name: str
    when: str
    when_not: str
    source: Guide


METHODS: dict[Method, _Words] = {
    # `DISTIL_ON_POLICY` is not here. It needs a teacher, and has a screen of its own.
    Method.SFT: _Words(
        name="Learn from answers (SFT)",
        when="You have conversations with the answers that you want. Guides say to begin with it.",
        when_not="You have only documents, or only judgements of answers.",
        source=AXOLOTL,
    ),
    Method.CONTINUED_PRETRAINING: _Words(
        name="Continue the pretraining",
        when="You have much plain text in a language or a field that the model hardly knows.",
        when_not="You want to teach facts, because retrieval does that better. Or you want better "
        "answers, because plain text has none.",
        source=PRETRAINING,
    ),
    Method.DPO: _Words(
        name="Learn from preferences (DPO)",
        when="You have pairs of a better and a worse answer, and a first part to go on from.",
        when_not="Nobody has compared two answers to the same question.",
        source=TOGETHER,
    ),
    Method.KTO: _Words(
        name="Learn from good and bad answers (KTO)",
        when="Your answers are judged one by one as good or bad. It also reads pairs, as one good "
        "and one bad answer.",
        when_not="You have a pair for each question. DPO then also learns which of the two is "
        "better.",
        source=KTO,
    ),
    Method.ORPO: _Words(
        name="Learn answers and preferences together (ORPO)",
        when="You have only pairs, and no conversations for a first part. It learns the better "
        "answer and the difference at the same time.",
        when_not="You have conversations too. Then a first part learns from them, and DPO after "
        "it.",
        source=ORPO,
    ),
    Method.GRPO: _Words(
        name="Learn from a grader (reinforcement, GRPO)",
        when="A rule or a judge can tell whether an answer is right, such as a number, a format "
        "or a fact of the reference. The model writes several answers and learns from those that "
        "pass.",
        when_not="Nobody can say exactly when an answer is right, or the graders have not passed "
        "their test. Learn from answers (SFT) first: it teaches the form.",
        source=GRPO,
    ),
}

TUNING: dict[AdapterType, _Words] = {
    AdapterType.LORA: _Words(
        name="An adapter (LoRA)",
        when="Nearly always. It needs the least memory, and for most tasks it is very close to "
        "full tuning.",
        when_not="An adapter was not enough in an earlier run.",
        source=AXOLOTL,
    ),
    AdapterType.DORA: _Words(
        name="An adapter with separate sizes (DoRA)",
        when="LoRA learned too little, and the rank is low. DoRA often learns more with the same "
        "rank.",
        when_not="Time or memory is short. A step can take twice as long.",
        source=PEFT_DORA,
    ),
    AdapterType.NONE: _Words(
        name="All weights (full tuning)",
        when="The data is very different from what the model knows, and an adapter was not enough.",
        when_not=f"Memory or disk is short. It needs about {FULL_BYTES} bytes for each parameter, "
        "and each result is a whole model.",
        source=AXOLOTL,
    ),
}


def offers_for(
    parts: Sequence[Part],
    models: Sequence[ModelShape],
    *,
    gpu_bytes: int | None,
    tuning: AdapterType,
    begin: Begin | None,
    on_a_mac: bool,
) -> list[Offer]:
    first = next((part for part in parts if not part.method.compares), None)
    pairs = next((part for part in parts if part.method.compares), None)
    found = []
    if first and first.data:
        for method in (Method.SFT, Method.CONTINUED_PRETRAINING, Method.GRPO):
            missing = missing_in(Part(method, first.data))
            reason = missing.detail if missing else None
            if method is Method.GRPO and on_a_mac:
                reason = REINFORCEMENT.reason
            found.append(_offer(method, first.method is method, reason))
    if pairs and pairs.data:
        for method in (Method.DPO, Method.KTO, Method.ORPO):
            reason = _why_no_pairs(method, pairs.data, first, tuning, begin, on_a_mac)
            found.append(_offer(method, pairs.method is method, reason))
    if begin is None:
        for kind in AdapterType:
            full = kind is AdapterType.NONE
            reason = _why_not_full(parts, models, gpu_bytes) if full else None
            found.append(_offer(kind, tuning is kind, reason))
    return found


def _offer(choice: Method | AdapterType, chosen: bool, reason: str | None) -> Offer:
    if isinstance(choice, Method):
        words = METHODS[choice]
        place = Place.PAIRS if choice.compares else Place.FIRST
    else:
        words, place = TUNING[choice], Place.TUNING
    return Offer(
        place=place,
        value=choice.value,
        name=words.name,
        when=words.when,
        when_not=words.when_not,
        source=words.source,
        experimental=choice in EXPERIMENTAL,
        chosen=chosen,
        fits=reason is None,
        reason=reason,
    )


def _why_no_pairs(
    method: Method,
    data: DataShape,
    first: Part | None,
    tuning: AdapterType,
    begin: Begin | None,
    on_a_mac: bool,
) -> str | None:
    if on_a_mac:
        return NOT_ON_A_MAC.reason
    if missing := missing_in(Part(method, data)):
        return missing.detail
    if method.needs_reference and tuning is AdapterType.NONE:
        return (
            "It compares the model with a frozen copy of itself. With all weights that would be a "
            "second whole model in memory."
        )
    if method is Method.DPO and begin is None and (first is None or first.data is None):
        return "It goes on from a first part, and none is chosen."
    return None


def _why_not_full(
    parts: Sequence[Part], models: Sequence[ModelShape], gpu_bytes: int | None
) -> str | None:
    if any(part.method.needs_reference for part in parts):
        return (
            "DPO and KTO compare the model with a frozen copy of itself. With all weights that "
            "would be a second whole model in memory. ORPO needs no copy."
        )
    sizes = [model.parameters for model in models]
    known = [size for size in sizes if size is not None]
    if gpu_bytes is None or not known or len(known) < len(sizes):
        return None
    need = FULL_BYTES * min(known)
    if need <= gpu_bytes:
        return None
    return (
        f"{listed([model.name for model in models])} would need "
        f"{'at least ' if len(models) > 1 else ''}{size_text(need)} of memory for the weights "
        f"alone, and the GPU has {size_text(gpu_bytes)}."
    )
