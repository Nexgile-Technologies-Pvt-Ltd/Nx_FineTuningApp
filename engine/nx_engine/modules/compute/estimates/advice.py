"""Finds the smallest change of the settings that makes a run fit.

The changes come in the order of how little they do to the result: the first ones only take
longer, the last ones change what the model can learn.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import partial

from nx_engine.contracts.compute import Suggestion, Workload
from nx_engine.contracts.training import AdapterType, Method, TargetKind
from nx_engine.modules.compute import memory
from nx_engine.modules.compute.estimates.questions import Question, with_changes

SHORTEST = 512
"""Advice to cut rows ends here (proposed). Below this, most answers lose their end."""
LOWEST_RANK = 8

_Fields = dict[str, object]


@dataclass(frozen=True, slots=True)
class _Change:
    text: str
    fields: Mapping[str, object]
    apply: Callable[[Workload], Workload]
    adapter: bool = False
    """Trains a LoRA adapter, whatever the run file asked for."""

    def of(self, question: Question) -> Question:
        changed = with_changes(question, self.apply)
        if not self.adapter:
            return changed
        stages = tuple(replace(stage, trains=AdapterType.LORA) for stage in changed.stages)
        return replace(changed, stages=stages)


def _in_stages(question: Question, setting: str, change: Callable[[Workload], Workload]) -> _Fields:
    """The fields of the run file, for each stage that gets another value."""
    name = "longest_tokens" if setting == "max_length" else setting
    return {
        f"stages.{number}.settings.{setting}": getattr(change(stage.work), name)
        for number, stage in enumerate(question.stages)
        if getattr(stage.work, name) != getattr(change(stage.work), name)
    }


def _checkpointing(question: Question) -> Iterator[_Change]:
    def switched_on(work: Workload) -> Workload:
        return replace(work, gradient_checkpointing=True)

    fields = _in_stages(question, "gradient_checkpointing", switched_on)
    if fields:
        yield _Change(
            "Switch gradient checkpointing on. The run takes longer, and the result is the same.",
            fields,
            switched_on,
        )


def _smaller_batch(question: Question) -> Iterator[_Change]:
    size = max(stage.work.batch_size for stage in question.stages) // 2
    # KTO compares the answers of a batch with each other, so it needs two.
    least = 2 if any(stage.learns is Method.KTO for stage in question.stages) else 1
    while size >= least:

        def smaller(work: Workload, size: int = size) -> Workload:
            if work.batch_size <= size:
                return work
            rows_in_a_step = work.batch_size * work.gradient_accumulation
            return replace(work, batch_size=size, gradient_accumulation=-(-rows_in_a_step // size))

        added = max(smaller(stage.work).gradient_accumulation for stage in question.stages)
        yield _Change(
            f"Use a batch size of {size} and add up {added} batches before each step. The "
            "result stays nearly the same.",
            _in_stages(question, "batch_size", smaller)
            | _in_stages(question, "gradient_accumulation", smaller),
            smaller,
        )
        size //= 2


def _smaller_teacher(question: Question) -> Iterator[_Change]:
    """Its weights only read, so fewer bits change the scores a little and not what is trained."""
    if question.kind is TargetKind.LOCAL_CPU:
        return
    now = max(
        (stage.work.teacher_bits for stage in question.stages if stage.work.teacher), default=0
    )
    for bits in (8, 4):
        if bits < now:

            def smaller(work: Workload, bits: int = bits) -> Workload:
                return replace(work, teacher_bits=min(work.teacher_bits, bits))

            yield _Change(
                f"Load the teacher in {bits} bits. Its scores become a little less exact.",
                {
                    f"stages.{number}.teacher.weights_bits": bits
                    for number, stage in enumerate(question.stages)
                    if stage.work.teacher and stage.work.teacher_bits > bits
                },
                smaller,
            )


def _an_adapter(question: Question) -> Iterator[_Change]:
    trains = question.stages[0].trains
    if trains is not AdapterType.LORA:
        what = "all weights" if trains is AdapterType.NONE else "DoRA"
        yield _Change(
            f"Train a LoRA adapter instead of {what}.",
            {"adapter.type": AdapterType.LORA.value},
            lambda work: work,
            adapter=True,
        )


def _fewer_bits(question: Question) -> Iterator[_Change]:
    # On a processor, bitsandbytes makes a run far slower, and only tests run there.
    # Weights in fewer bits cannot train themselves.
    if question.kind is TargetKind.LOCAL_CPU or question.stages[0].trains is AdapterType.NONE:
        return
    now = question.stages[0].work.weight_bits
    for bits in (8, 4):
        if bits < now:
            yield _Change(
                f"Load the model in {bits} bits (QLoRA). The result can be a little weaker.",
                {"precision.weights_bits": bits},
                partial(replace, weight_bits=bits),
            )


def _shorter_rows(question: Question) -> Iterator[_Change]:
    longest = max(stage.work.longest_tokens for stage in question.stages)
    limit = 2 ** (longest - 1).bit_length() // 2
    # The question needs room beside the answer that the model writes.
    answer = max(stage.longest_answer for stage in question.stages)
    while limit >= max(SHORTEST, 2 * answer):

        def shorter(work: Workload, limit: int = limit) -> Workload:
            return replace(work, longest_tokens=min(work.longest_tokens, limit))

        read = [(stage.lengths, stage.longest_answer) for stage in question.stages if stage.lengths]
        lose = "Longer rows lose their end."
        if read and all(lengths.is_split for lengths, _ in read):
            lose = "Longer texts become several rows."
        elif read:
            most = max(lengths.share_over(limit - own) for lengths, own in read)
            lose = f"Up to {most:.0%} of the rows lose their end."
        yield _Change(
            f"Cut rows to {limit:,} tokens. {lose}",
            _in_stages(question, "max_length", shorter),
            shorter,
        )
        limit //= 2


def _lower_rank(question: Question) -> Iterator[_Change]:
    if question.stages[0].trains is AdapterType.NONE:
        return
    rank = question.stages[0].work.adapter_rank // 2
    while rank >= LOWEST_RANK:
        yield _Change(
            f"Use rank {rank} for the adapter. It can learn less.",
            {"adapter.rank": rank},
            partial(replace, adapter_rank=rank),
        )
        rank //= 2


_Kind = Callable[[Question], Iterator[_Change]]
_KINDS: tuple[_Kind, ...] = (
    _checkpointing,
    _smaller_batch,
    _smaller_teacher,
    _an_adapter,
    _fewer_bits,
    _shorter_rows,
    _lower_rank,
)


def smallest_change(
    question: Question, need: Callable[[Question], int], limit: int, wanted: int
) -> Suggestion | None:
    """One change if one is enough, or else as few as possible. None when nothing helps.

    `wanted` leaves some room. If no change gets there, one that is just below `limit` is
    still better than none.
    """
    for target in (wanted, limit):
        for kind in _KINDS:
            for change in kind(question):
                size = need(change.of(question))
                if size <= target:
                    return _suggestion([change], size)
        found = _together(question, need, target)
        if found is not None:
            return found
    return None


def _together(
    question: Question, need: Callable[[Question], int], target: int
) -> Suggestion | None:
    """Several changes at once: as few as possible, and each one as weak as possible."""

    def changed(changes: Iterable[_Change]) -> Question:
        result = question
        for change in changes:
            result = change.of(result)
        return result

    def fits(changes: Iterable[_Change]) -> bool:
        return need(changed(changes)) <= target

    # First the strongest change of each kind, until it fits.
    chosen: dict[_Kind, _Change] = {}
    for kind in _KINDS:
        strongest = deque(kind(changed(chosen.values())), maxlen=1)
        if strongest:
            chosen[kind] = strongest[0]
            if fits(chosen.values()):
                break
    else:
        return None
    # Then leave out what is not needed, and weaken the rest.
    for kind in list(chosen):
        others = {k: change for k, change in chosen.items() if k is not kind}
        if others and fits(others.values()):
            chosen = others
            continue
        for change in kind(changed(others.values())):
            if fits([*others.values(), change]):
                chosen[kind] = change
                break
    return _suggestion(list(chosen.values()), need(changed(chosen.values())))


def _suggestion(changes: list[_Change], size: int) -> Suggestion:
    fields: dict[str, object] = {}
    for change in changes:
        fields |= change.fields
    text = " ".join(change.text for change in changes)
    return Suggestion(
        text=f"{text} Then it needs about {memory.text(size)}.", changes=fields, memory_bytes=size
    )
