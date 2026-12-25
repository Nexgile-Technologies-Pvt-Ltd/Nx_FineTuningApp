"""What a run says, as names and numbers.

Nothing here reads a document, a prompt, an answer, a row or a message of the training program. So none of
them can leave the app this way, whatever the user has chosen.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from nx_engine.contracts.evaluation import EvaluationRun, ReferenceResult, Score
from nx_engine.contracts.registry import Version
from nx_engine.contracts.training import (
    CheckpointEvent,
    EndEvent,
    Event,
    Run,
    RunRecord,
    StageEndEvent,
    StepEvent,
    ValidationEvent,
)

type Value = str | int | float | bool

STEP_VALUES = (
    "loss",
    "learning_rate",
    "grad_norm",
    "margin",
    "reward_chosen",
    "reward_rejected",
    "epoch",
    "tokens",
    "tokens_per_second",
)
CHECK_VALUES = ("loss", "margin")


@dataclass(frozen=True, slots=True, kw_only=True)
class Row:
    """All numbers of one step, or of one validation check."""

    seq: int
    stage: int
    step: int
    """Counted from 1 in each stage, as in the app."""
    at: datetime
    elapsed_s: float
    values: Mapping[str, float]
    """The full name, such as `train/loss`, and the same number that the app shows."""
    missing: tuple[str, ...] = ()
    """Numbers that were infinite or not a number. The app shows them as missing too."""


def ready(events: Sequence[Event], *, all_of_them: bool) -> Sequence[Event]:
    """The events that nobody will repeat.

    After a crash or a pause, a run goes on from its last checkpoint and trains the steps after it again. A
    tool cannot take a number back, so the numbers wait for the next checkpoint. `all_of_them` is for a run
    that has ended.
    """
    if all_of_them:
        return events
    for number in range(len(events) - 1, -1, -1):
        if isinstance(events[number], CheckpointEvent | StageEndEvent | EndEvent):
            return events[: number + 1]
    return ()


def rows_of(events: Iterable[Event], stages: int) -> list[Row]:
    rows = []
    names: tuple[str, ...]
    for event in events:
        if isinstance(event, StepEvent):
            part, names = "train", STEP_VALUES
        elif isinstance(event, ValidationEvent):
            part, names = "validation", CHECK_VALUES
        else:
            continue
        # A run with one stage needs no number in its names. With more, each stage counts its own steps.
        before = f"stage_{event.stage + 1}/{part}/" if stages > 1 else f"{part}/"
        values = {name: getattr(event, name) for name in names}
        rows.append(
            Row(
                seq=event.seq,
                stage=event.stage,
                step=event.step,
                at=event.at,
                elapsed_s=event.elapsed_s,
                values={
                    before + name: value for name, value in values.items() if value is not None
                },
                missing=tuple(before + name for name in event.not_finite),
            )
        )
    return rows


def settings_of(run: Run) -> dict[str, Value]:
    """What somebody chose for this run, with the names of the run file."""
    spec = run.spec.model_dump(mode="json", by_alias=True)
    stages = spec.pop("stages")
    for name in ("schema", "name"):
        spec.pop(name)
    # The ID of a saved server says nothing outside the app.
    spec["target"] = spec["target"]["kind"]
    found: dict[str, Value] = {"tuning": run.spec.tuning_name}
    for number, stage in enumerate(stages, start=1):
        spec[f"stage_{number}"] = {
            "method": stage["method"],
            "dataset": stage["dataset"],
            **stage["settings"],
        }
    _flatten(spec, "", found)
    return found


def _flatten(value: Any, name: str, found: dict[str, Value]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            _flatten(item, f"{name}_{key}" if name else key, found)
    elif isinstance(value, list):
        found[name] = ", ".join(map(str, value))
    elif value is not None:
        found[name] = value


@dataclass(frozen=True, slots=True, kw_only=True)
class TestOfTheModel:
    """A finished test run with the model that this training made."""

    __test__ = False  # not a test of pytest

    name: str
    run: EvaluationRun


@dataclass(frozen=True, slots=True, kw_only=True)
class Results:
    numbers: Mapping[str, float] = field(default_factory=dict)
    words: Mapping[str, str] = field(default_factory=dict)


def results_of(
    record: RunRecord | None, tests: Sequence[TestOfTheModel], *, gate: str | None
) -> Results:
    """How the run ended, and how its model did in the tests. `tests` has the oldest first."""
    numbers: dict[str, float] = {}
    words: dict[str, str] = {}
    if record is not None:
        numbers |= {
            "result/steps": record.steps,
            "result/tokens": record.tokens,
            "result/working_seconds": record.working_seconds,
            "result/gpu_hours": record.gpu_hours,
        }
        if record.best_step is not None:
            numbers["result/best_step"] = record.best_step
        words["ended"] = record.code
    for test in tests:
        run, name = test.run, f"test/{test.name}"
        _add_score(numbers, name, run.score)
        _add_score(numbers, f"{name}/blind", run.blind_score)
        for part in run.slices:
            _add_score(numbers, f"{name}/category/{part.name}", part.score)
        for reference, other in (
            ("frontier", run.against_frontier),
            ("live", run.against_live),
            ("base", run.against_base),
        ):
            _add_reference(numbers, f"{name}/{reference}", other)
        numbers[f"{name}/critical_cases"] = run.critical_cases
    if gate is not None:
        words["release_rules"] = gate
    return Results(numbers=numbers, words=words)


def _add_score(numbers: dict[str, float], name: str, score: Score | None) -> None:
    if score is not None and score.rate is not None:
        numbers |= {f"{name}/passed_rate": score.rate, f"{name}/cases": score.cases}


def _add_reference(numbers: dict[str, float], name: str, other: ReferenceResult | None) -> None:
    if other is not None and other.available:
        _add_score(numbers, name, other.reference_score)


def links_of(run: Run, *, line: str, project: str, version: Version | None) -> dict[str, str]:
    """How to find the run, its data and its model in the app. The app has no web address, so `page` is the
    page inside it."""
    links = {
        "project": project,
        "model_line": line,
        "model_line_id": run.line_id,
        "datasets": ", ".join(stage.dataset.version_id for stage in run.spec.stages),
        "page": f"/training/runs/{run.id}",
    }
    if run.parent_run_id:
        links["forked_from_run"] = run.parent_run_id
    if version is not None:
        links["model_version"] = version.id
    return links
