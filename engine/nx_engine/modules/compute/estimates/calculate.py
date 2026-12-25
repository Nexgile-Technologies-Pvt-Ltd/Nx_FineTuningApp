"""Works out memory, disk, time and cost before a run, and says whether it fits (TRN-4)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from nx_engine.contracts.compute import (
    LOCAL_TARGET_ID,
    CostEstimate,
    Estimate,
    EstimatePart,
    FitResult,
    Gpu,
    GpuVendor,
    Machine,
    OperatingSystem,
    TimeEstimate,
    price_name,
)
from nx_engine.contracts.cost import THIS_COMPUTER
from nx_engine.contracts.pricing import GpuPrice, GpuUsage, PriceAnswer, Pricing, gpu_cost
from nx_engine.contracts.training import AdapterType, Method, TargetKind
from nx_engine.modules.compute import memory
from nx_engine.modules.compute.estimates.advice import smallest_change
from nx_engine.modules.compute.estimates.measured import PROCESSOR, Speed
from nx_engine.modules.compute.estimates.questions import Question, StageLoad
from nx_engine.modules.compute.memory import text

NEAR = 0.9
"""Above this share of the limit, a run "may not fit" (proposed in the issue)."""
START_LOW, START_HIGH = 10, 600
"""Seconds to start the software and load the model, from a small one to one of 60 GB (proposed)."""
ONLY_SMALL_MODELS = (
    "The memory for a run on a Mac was measured with small models. With a large one, the estimate "
    "can be further off."
)


@dataclass(frozen=True, slots=True, kw_only=True)
class Room:
    """The place where the model would be, and how much of it is free."""

    name: str
    """In words, for a sentence: "the GPU"."""
    free: int | None
    gpu: Gpu | None = None
    on_processor: bool = False
    small_scores: bool = False
    is_mac: bool = False
    """MLX trains there, which needs other amounts of memory."""
    problem: str | None = None
    """Why nothing can be compared."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Computer:
    """What is known about the target."""

    target_id: str
    machine: Machine
    gpu: Gpu | None

    @property
    def price_path(self) -> str:
        return THIS_COMPUTER if self.target_id == LOCAL_TARGET_ID else f"own_gpu:{self.target_id}"


class Calculator:
    def __init__(
        self,
        pricing: Callable[[], Pricing],
        speed: Callable[[Question, str], Speed | None],
        now: Callable[[], datetime],
    ) -> None:
        """`speed` looks up how fast earlier runs were on a device with this name."""
        self._pricing = pricing
        self._speed = speed
        self._now = now

    def estimate(self, question: Question, computer: Computer) -> Estimate:
        room = _room(question, computer)
        parts = needed(question, room)
        size = memory.total(parts)
        fit = _fit(size, room.free)
        disk = [] if question.is_chat else _disk(question, room)
        disk_size = sum(part.bytes for part in disk)
        disk_free = computer.machine.disk_free_bytes
        suggestion = None
        if room.free is not None and fit in (FitResult.DOES_NOT_FIT, FitResult.MAY_NOT_FIT):
            suggestion = smallest_change(
                question,
                lambda changed: memory.total(needed(changed, room)),
                room.free,
                int(room.free * NEAR),
            )
        headline = _headline(question, size, room, fit)
        if fit is FitResult.DOES_NOT_FIT and suggestion is None and not question.is_chat:
            headline += " No change of the settings makes it fit."
        if disk_free is not None and disk_size > disk_free:
            fit = FitResult.DOES_NOT_FIT
            headline = (
                f"The disk is too full. The run writes about {text(disk_size)}, and "
                f"{text(disk_free)} is free."
            )
            suggestion = None
        time = self._time(question, room)
        return Estimate(
            target_id=computer.target_id,
            fit=fit,
            headline=headline,
            memory=tuple(parts),
            memory_bytes=size,
            memory_limit_bytes=room.free,
            disk=tuple(disk),
            disk_bytes=disk_size,
            disk_free_bytes=disk_free,
            time=time,
            cost=self._cost(room.gpu, computer, time),
            warnings=(*question.warnings, *([room.problem] if room.problem else [])),
            suggestion=suggestion,
        )

    # --- time and cost ---

    def _time(self, question: Question, room: Room) -> TimeEstimate:
        if question.is_chat:
            return TimeEstimate(basis="A chat has no fixed length.")
        counts = [stage.tokens() for stage in question.stages]
        known = [count for count in counts if count is not None]
        if len(known) < len(counts):
            return TimeEstimate(basis="Unknown, because the number of tokens is not known.")
        device = room.gpu.name if room.gpu else PROCESSOR if room.on_processor else None
        if device is None:
            return TimeEstimate(basis="Unknown, because no GPU was found.")
        speed = self._speed(question, device)
        if speed is None:
            place = room.name if room.on_processor else f"the {device}"
            what = "run"
            if question.writes_with is Method.DISTIL_ON_POLICY:
                what = "run with a teacher"
            elif question.writes_with:
                what = "run that writes its own answers"
            return TimeEstimate(
                basis=f"Unknown. No {what} was measured on {place} yet. After the first run, "
                "also a short one, the app knows its speed."
            )
        low, high = (sum(count[side] for count in known) for side in (0, 1))
        return TimeEstimate(
            low_seconds=round(START_LOW + low / speed.high),
            high_seconds=round(START_HIGH + high / speed.low),
            basis=speed.basis,
        )

    def _cost(self, gpu: Gpu | None, computer: Computer, time: TimeEstimate) -> CostEstimate:
        if gpu is None:
            return CostEstimate(basis="No GPU is used, so there is no hourly price.")
        price = self._price(gpu, computer)
        if price.price is None:
            return CostEstimate(basis=f"Unknown. {price.reason} {price.next_step}".strip())
        if time.low_seconds is None or time.high_seconds is None:
            return CostEstimate(
                currency=price.price.currency, basis="Unknown, because the time is not known."
            )
        low, high = (
            gpu_cost(price.price, GpuUsage(1, seconds)).amount
            for seconds in (time.low_seconds, time.high_seconds)
        )
        return CostEstimate(
            low_micros=low.micros,
            high_micros=high.micros,
            currency=price.price.currency,
            basis=f"The time × {price.price.hourly.show()} per hour for the {gpu.name}, from the price "
            "book.",
        )

    def _price(self, gpu: Gpu, computer: Computer) -> PriceAnswer[GpuPrice]:
        """The price book may have the GPU under its full name or under a short one."""
        at, pricing = self._now(), self._pricing()
        first = pricing.gpu_price(gpu.name, computer.price_path, at)
        if first.price is not None:
            return first
        second = pricing.gpu_price(price_name(gpu), computer.price_path, at)
        return second if second.price is not None else first


# --- memory -----------------------------------------------------------------------------


def needed(question: Question, room: Room) -> list[EstimatePart]:
    """The parts of the largest stage. The stages run one after the other."""
    if question.is_chat:
        work = question.stages[0].work
        return memory.chat(work.model, tokens=max(work.longest_tokens, memory.CHAT_TOKENS))
    if room.is_mac:
        sizes = [
            memory.training_on_a_mac(stage.work, is_known=question.is_known, trains=stage.trains)
            for stage in question.stages
        ]
        return max(sizes, key=memory.total)
    sizes = [
        memory.training(
            stage.work,
            small_scores=room.small_scores,
            on_processor=room.on_processor,
            is_known=question.is_known,
            has_reference=stage.has_reference,
            learns=stage.learns if question.kind else None,
            trains=stage.trains,
            written_rows=stage.written_rows,
        )
        for stage in question.stages
    ]
    return max(sizes, key=memory.total)


def _room(question: Question, computer: Computer) -> Room:
    machine, gpu = computer.machine, computer.gpu
    whole = Room(
        name="this computer" if computer.target_id == LOCAL_TARGET_ID else "the server",
        free=machine.memory_free_bytes,
        on_processor=True,
    )
    if question.is_chat:
        work = question.stages[0].work
        size = memory.total(memory.chat(work.model))
        if gpu and gpu.can_serve and (gpu.memory_free_bytes or 0) >= size:
            return Room(name="the GPU", free=gpu.memory_free_bytes, gpu=gpu)
        return whole
    if question.kind is TargetKind.LOCAL_CPU:
        return whole
    if gpu is None or not gpu.can_train:
        problem = gpu.problem if gpu else None
        return Room(
            name="a GPU",
            free=None,
            problem=problem or "No GPU that can train was found, so nothing can be compared.",
        )
    is_mac = gpu.vendor is GpuVendor.APPLE
    return Room(
        name="the GPU",
        free=gpu.memory_free_bytes,
        gpu=gpu,
        small_scores=gpu.vendor is GpuVendor.NVIDIA and machine.os is OperatingSystem.LINUX,
        is_mac=is_mac,
        problem=ONLY_SMALL_MODELS if is_mac else None,
    )


def _fit(size: int, free: int | None) -> FitResult:
    if free is None:
        return FitResult.UNKNOWN
    if size > free:
        return FitResult.DOES_NOT_FIT
    return FitResult.MAY_NOT_FIT if size > free * NEAR else FitResult.FITS


def _headline(question: Question, size: int, room: Room, fit: FitResult) -> str:
    what = "This chat" if question.is_chat else "This run"
    needs = f"needs about {text(size)} of memory on {room.name}"
    if room.free is None:
        return f"{what} {needs}. How much is free there is not known."
    free = f"{text(room.free)} is free"
    if fit is FitResult.DOES_NOT_FIT:
        return f"{what} does not fit. It {needs}, and only {free}."
    if fit is FitResult.MAY_NOT_FIT:
        return (
            f"{what} may not fit. It {needs}, and {free}. An estimate can be wrong by more "
            "than what is left."
        )
    slow = " It runs on the processor, which is slower." if room.on_processor else ""
    return f"{what} {needs}, and {free}.{slow}"


# --- disk -------------------------------------------------------------------------------


def _disk(question: Question, room: Room) -> list[EstimatePart]:
    first: StageLoad = question.stages[0]
    bits, rank = first.work.weight_bits, first.work.adapter_rank
    width = memory.adapter_width(bits, on_a_mac=room.is_mac)
    adapter = memory.adapter_parameters(question.shape, rank) * width
    whole = question.download_bytes or question.shape.parameters * 2
    if question.model_is_here:
        model, how = 0, "already on this computer"
    else:
        model = whole
        how = (
            "the size of its files"
            if question.download_bytes
            else f"{question.shape.parameters / 1e9:.2f} billion parameters × 16 bits ÷ 8"
        )
    # The newest ones, the best one, and the one that is being written.
    count = (question.checkpoints_kept + 2) * len(question.stages)
    if first.trains is AdapterType.NONE:
        each, result = question.shape.parameters * 12, question.shape.parameters * 2
        what = f"{text(each)}: every weight and two values of the optimiser for it, in 32 bits"
        kept = f"the whole model in 16 bits ({text(result)})"
    else:
        each, result = adapter * 3, adapter
        what = (
            f"3 × {text(adapter)}: the adapter and two values of the optimiser for each of its "
            "parameters"
        )
        kept = f"the trained adapter ({text(adapter)})"
    teachers = [
        EstimatePart(
            name="teacher",
            label="Teacher",
            bytes=question.teacher_download_bytes,
            formula="the size of its files, which are not on this computer yet",
        )
    ]
    return [
        EstimatePart(name="model", label="Base model", bytes=model, formula=how),
        *(teachers if question.teacher_download_bytes else ()),
        EstimatePart(
            name="checkpoints",
            label="Checkpoints",
            bytes=each * count,
            formula=f"{count} checkpoints × {what}",
        ),
        EstimatePart(
            name="result",
            label="Result",
            bytes=result * len(question.stages),
            formula=f"{kept} of each stage",
        ),
    ]


def unknown(computer: Computer) -> Estimate:
    """For a model whose size nobody knows. It does not block the run."""
    why = "The size of this model is not known, so nothing can be calculated."
    return Estimate(
        target_id=computer.target_id,
        fit=FitResult.UNKNOWN,
        headline=why,
        memory=(),
        memory_bytes=0,
        memory_limit_bytes=computer.gpu.memory_free_bytes if computer.gpu else None,
        disk=(),
        disk_bytes=0,
        disk_free_bytes=computer.machine.disk_free_bytes,
        time=TimeEstimate(basis=why),
        cost=CostEstimate(basis=why),
        warnings=(why,),
    )
