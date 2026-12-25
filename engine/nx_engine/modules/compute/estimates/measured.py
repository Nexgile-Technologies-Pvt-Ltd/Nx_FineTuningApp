"""Keeps each estimate beside what the run really used, and learns how fast a device is."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from statistics import median
from typing import Any

import sqlalchemy as sa

from nx_engine.contracts.compute import Estimate
from nx_engine.contracts.training import Method
from nx_engine.core.types import utc_now
from nx_engine.modules.compute.estimates.questions import Question
from nx_engine.modules.compute.models import EstimateRow
from nx_engine.modules.compute.settings import Sessions

PROCESSOR = "processor"
RUNS_COUNTED = 5
"""Newer runs say more, because drivers and software change."""
MIN_STEPS = 3
SAME = 1.25
"""How far the speed of the same model may be from its last runs (proposed)."""
OTHER = 2.5
"""The same for another model or method, converted (proposed)."""
_WRITE = {Method.GRPO.value, Method.DISTIL_ON_POLICY.value}
_METHODS = {Method.DPO.value: 1.25, Method.KTO.value: 1.9}
"""Learning from a token takes about as long as reading it four times. DPO reads each one once
more, and KTO three times more."""
_TRAINS = {"dora": 1.8, "full": 1.0}
"""Timed on a processor by dev111."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Speed:
    """Tokens per second."""

    low: float
    high: float
    basis: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Measurement:
    """What the events of a run say about its use."""

    parts: Mapping[str, int] | None
    bytes: int | None
    tokens: int | None
    seconds: float | None

    @property
    def tokens_per_second(self) -> float | None:
        return self.tokens / self.seconds if self.tokens and self.seconds else None


@dataclass(frozen=True, slots=True, kw_only=True)
class ComparedPart:
    name: str
    label: str
    formula: str
    estimated_bytes: int
    measured_bytes: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Comparison:
    """One line of the report."""

    run_id: str
    created_at: datetime
    device: str
    model_id: str
    method: str
    weight_bits: int
    parts: Sequence[ComparedPart]
    estimated_bytes: int
    measured_bytes: int | None
    low_seconds: int | None
    high_seconds: int | None
    measured_seconds: float | None
    tokens_per_second: float | None

    @property
    def error(self) -> float | None:
        """0.1 means that the estimate was 10 % above the measurement."""
        if not self.measured_bytes:
            return None
        return self.estimated_bytes / self.measured_bytes - 1


class Measurements:
    def __init__(self, session: Sessions, read_session: Sessions) -> None:
        self._session = session
        self._read_session = read_session

    def expect(
        self,
        run_id: str,
        question: Question,
        estimate: Estimate,
        *,
        device: str,
        used_before: int | None,
    ) -> None:
        """Keep the estimate of a run that starts."""
        work = question.stages[0].work
        parts = [
            {"name": p.name, "label": p.label, "formula": p.formula, "bytes": p.bytes}
            for p in estimate.memory
        ]
        with self._session() as session:
            session.merge(
                EstimateRow(
                    run_id=run_id,
                    created_at=utc_now(),
                    target_id=estimate.target_id,
                    device=device,
                    model_id=question.model_id or "",
                    parameters=question.shape.parameters,
                    method=question.stages[0].way,
                    weight_bits=work.weight_bits,
                    gradient_checkpointing=work.gradient_checkpointing,
                    parts=json.dumps(parts, ensure_ascii=False),
                    estimated_bytes=estimate.memory_bytes,
                    used_before_bytes=used_before,
                    low_seconds=estimate.time.low_seconds,
                    high_seconds=estimate.time.high_seconds,
                )
            )

    def measured(
        self, run_id: str, events: Iterable[Mapping[str, Any]], process_bytes: int | None
    ) -> None:
        """Read the events of a run that has ended, whatever its end was. `process_bytes` is
        the most memory of the worker itself, and counts only on a processor."""
        with self._session() as session:
            row = session.get(EstimateRow, run_id)
            if row is None:
                return
            found = read(events, used_before=row.used_before_bytes)
            size = found.bytes
            if size is None and row.device == PROCESSOR and found.tokens:
                size = process_bytes
            if size is None and found.tokens_per_second is None:
                return
            row.measured_parts = json.dumps(found.parts) if found.parts else None
            row.measured_bytes = size
            row.tokens, row.seconds = found.tokens, found.seconds
            row.tokens_per_second = found.tokens_per_second
            row.measured_at = utc_now()

    def used_before(self, run_id: str) -> int | None:
        """What other programs had on the GPU when this run came."""
        with self._read_session() as session:
            row = session.get(EstimateRow, run_id)
            return row.used_before_bytes if row else None

    def expected_seconds(self, run_id: str) -> float | None:
        """The middle of what was estimated for this run."""
        with self._read_session() as session:
            row = session.get(EstimateRow, run_id)
            if row is None or row.low_seconds is None or row.high_seconds is None:
                return None
            return (row.low_seconds + row.high_seconds) / 2

    def speed(self, question: Question, device: str) -> Speed | None:
        """From the last runs on this device. Runs of the same kind count alone if there are
        any, because the size of a model says only roughly how fast it is."""
        work, way = question.stages[0].work, question.stages[0].way
        query = (
            sa.select(EstimateRow)
            .where(EstimateRow.device == device, EstimateRow.tokens_per_second.is_not(None))
            .order_by(EstimateRow.created_at.desc())
        )
        with self._read_session() as session:
            rows = [row for row in session.scalars(query) if _alike(row.method, way)]
        same = [
            row.tokens_per_second or 0.0
            for row in rows
            if (row.model_id, row.weight_bits, row.gradient_checkpointing, row.method)
            == (question.model_id, work.weight_bits, work.gradient_checkpointing, way)
        ][:RUNS_COUNTED]
        if same:
            middle, runs = median(same), "run" if len(same) == 1 else "runs"
            return Speed(
                low=min(same) / SAME,
                high=max(same) * SAME,
                basis=f"From {len(same)} earlier {runs} of this model on the same device, at "
                f"about {middle:,.0f} tokens per second.",
            )
        others = [
            (row.tokens_per_second or 0.0)
            * (row.parameters * _work_for_a_token(row.method))
            / (question.shape.parameters * _work_for_a_token(way))
            for row in rows[:RUNS_COUNTED]
        ]
        if not others:
            return None
        return Speed(
            low=min(others) / OTHER,
            high=max(others) * OTHER,
            basis="From other runs on the same device, converted by the size of the model and "
            "by the method. So the range is wide.",
        )

    def report(self, limit: int = 100) -> list[Comparison]:
        """Each estimate beside its measurement, newest first."""
        query = sa.select(EstimateRow).order_by(EstimateRow.created_at.desc()).limit(limit)
        with self._read_session() as session:
            return [_compare(row) for row in session.scalars(query)]


def _alike(one: str, other: str) -> bool:
    """A run that writes its answers itself takes far longer for each token. So it is compared
    only with runs of the same method."""
    methods = {way.partition("+")[0] for way in (one, other)}
    return len(methods) == 1 or methods.isdisjoint(_WRITE)


def _work_for_a_token(way: str) -> float:
    """How much longer than LoRA with answers. The middle of each range in E15.4.md."""
    method, _, trains = way.partition("+")
    return _METHODS.get(method, 1.0) * _TRAINS.get(trains, 1.0)


def read(events: Iterable[Mapping[str, Any]], *, used_before: int | None = None) -> Measurement:
    """The highest memory and the speed. A resumed run has several parts, and the time
    between them does not count."""
    parts: dict[str, int] | None = None
    highest = 0
    tokens, seconds, steps = 0, 0.0, 0
    first: tuple[int, float] | None = None
    for event in events:
        if event["type"] == "start":
            first = None
        elif event["type"] == "memory":
            found = _own_parts(event, used_before)
            if sum(found.values()) > highest:
                parts, highest = found, sum(found.values())
        elif event["type"] == "step":
            now = int(event["tokens"]), float(event["elapsed_s"])
            if first is not None:
                tokens += max(now[0] - first[0], 0)
                seconds += max(now[1] - first[1], 0.0)
                steps += 1
            first = now
    enough = steps >= MIN_STEPS and seconds > 0
    return Measurement(
        parts=parts,
        bytes=highest or None,
        tokens=tokens if enough else None,
        seconds=seconds if enough else None,
    )


def _own_parts(event: Mapping[str, Any], used_before: int | None) -> dict[str, int]:
    """The parts under the names of the estimate, without the memory of other programs."""
    others = event.get("other_bytes", 0)
    driver = max(others - used_before, 0) if used_before is not None else 0
    return {
        "weights": event["weights_bytes"],
        "adapters": event["adapter_bytes"],
        "gradients": event["gradients_bytes"],
        "optimiser": event["optimizer_bytes"],
        "activations": event["activations_bytes"],
        "overhead": event["cache_bytes"] + driver,
    } | ({"teacher": event["teacher_bytes"]} if event.get("teacher_bytes") else {})


def _compare(row: EstimateRow) -> Comparison:
    measured: Mapping[str, int] = json.loads(row.measured_parts) if row.measured_parts else {}
    return Comparison(
        run_id=row.run_id,
        created_at=row.created_at,
        device=row.device,
        model_id=row.model_id,
        method=row.method,
        weight_bits=row.weight_bits,
        parts=tuple(
            ComparedPart(
                name=part["name"],
                label=part["label"],
                formula=part["formula"],
                estimated_bytes=part["bytes"],
                measured_bytes=measured.get(part["name"]),
            )
            for part in json.loads(row.parts)
        ),
        estimated_bytes=row.estimated_bytes,
        measured_bytes=row.measured_bytes,
        low_seconds=row.low_seconds,
        high_seconds=row.high_seconds,
        measured_seconds=row.seconds,
        tokens_per_second=row.tokens_per_second,
    )
