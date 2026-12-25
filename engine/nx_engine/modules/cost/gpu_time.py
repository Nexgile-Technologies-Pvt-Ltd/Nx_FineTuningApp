"""The written rule that splits the GPU time of a server between the model lines on it.

* Time in which the server worked is split by the tokens of each line.
* Time in which it waited is split into equal parts. Each line kept it running, and one with little
  traffic did not wait any less.
* When nobody measured how long it worked, all of its time is split by tokens.

Whole seconds are handed out, and the parts always add up to the time of the server.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from nx_engine.contracts.cost import (
    MAX_GPU_TIME,
    Activity,
    CostEntry,
    CostError,
    CostScope,
    GpuTime,
)
from nx_engine.contracts.pricing import GpuUsage


@dataclass(frozen=True, slots=True)
class _Piece:
    line_id: str | None
    seconds: int
    idle: bool | None


def entries_of(time: GpuTime) -> list[CostEntry]:
    """What the ledger keeps for this time. The keys come from the key of the time."""
    _check(time)
    return [
        CostEntry(
            key=f"{time.key}:{_name(piece.idle)}:{piece.line_id or ''}",
            occurred_at=time.started_at,
            scope=CostScope(activity=Activity.SERVING, line_id=piece.line_id),
            source=time.source,
            item=time.gpu,
            path=time.path,
            usage=GpuUsage(time.gpu_count, piece.seconds),
            note=_note(piece, time),
            idle=piece.idle,
        )
        for piece in _pieces(time)
    ]


def split(whole: int, weights: Sequence[int]) -> list[int]:
    """Whole numbers in the ratio of the weights that add up to ``whole``. What is left after
    rounding down goes to the largest remainders, and to the first one when two are equal."""
    if not any(weights):
        weights = [1] * len(weights)
    total = sum(weights)
    parts = [whole * weight // total for weight in weights]
    by_rest = sorted(range(len(weights)), key=lambda n: (-(whole * weights[n] % total), n))
    for n in by_rest[: whole - sum(parts)]:
        parts[n] += 1
    return parts


def _pieces(time: GpuTime) -> Iterator[_Piece]:
    # always in the same order, so that a time that is sent twice gives the same entries
    lines = sorted(time.lines, key=lambda line: line.line_id)
    names: list[str | None] = [line.line_id for line in lines] or [None]
    tokens = [line.tokens for line in lines] or [0]
    equal = [1] * len(names)
    busy = time.busy_seconds
    shares: list[tuple[bool | None, int, list[int]]]
    if busy is None:
        shares = [(None, time.seconds, tokens)]
    else:
        shares = [(False, busy, tokens), (True, time.seconds - busy, equal)]
    for idle, seconds, weights in shares:
        for name, part in zip(names, split(seconds, weights), strict=True):
            if part:
                yield _Piece(name, part, idle)


def _note(piece: _Piece, time: GpuTime) -> str:
    lines = len(time.lines)
    if lines < 2:
        return ""
    rule = "in equal parts" if piece.idle else "by their tokens"
    return f"{lines} model lines shared this server. This time is split between them {rule}."


def _name(idle: bool | None) -> str:
    return {True: "idle", False: "busy", None: "all"}[idle]


def _check(time: GpuTime) -> None:
    if not 0 < time.seconds <= MAX_GPU_TIME:
        raise CostError(
            "gpu_time_invalid",
            f"{time.seconds} seconds is not a piece of GPU time that the ledger takes.",
            f"Send pieces of 1 to {MAX_GPU_TIME} seconds.",
        )
    if time.busy_seconds is not None and not 0 <= time.busy_seconds <= time.seconds:
        raise CostError(
            "gpu_time_invalid",
            f"A server cannot work for {time.busy_seconds} of {time.seconds} seconds.",
            "Send the seconds in which at least one request was open.",
        )
    names = [line.line_id for line in time.lines]
    if len(set(names)) != len(names) or any(line.tokens < 0 for line in time.lines):
        raise CostError(
            "gpu_time_invalid",
            "Each model line on a server is named once, with the tokens that it used.",
            "Add up the tokens of each line first.",
        )
