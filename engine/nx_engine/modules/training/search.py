"""Which settings a search tries, which trials it ends early, and what the results say.

Nothing here reads a clock or a database, so the same search always tries the same settings.

The first trial has the recommended settings. The others are drawn by chance from the ranges.
With few trials that finds more than a grid, because each trial has a new value for every
setting: Bergstra and Bengio, https://jmlr.org/papers/v13/bergstra12a.html
"""

from __future__ import annotations

import math
import random
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import BaseModel, Field, model_validator

from nx_engine.contracts.training import (
    AdapterType,
    Event,
    RowsEvent,
    RunSpec,
    StepEvent,
    ValidationEvent,
)
from nx_engine.core.types import BigInt

from .choices import Choices, LaunchChoices
from .plan import Answer
from .rules import Recommendation, SettingValue

type Values = dict[str, SettingValue]
"""Field of the run file to its value."""

STEPS_BY_NAME = {"learning_rate": "log", "epochs": "even", "rank": "double", "dropout": "even"}
"""The settings that can be searched, and how their values are spread. Settings that change
the validation loss itself, such as the longest row or beta, are not in it: their losses could
not be compared."""

BEGIN_WITH = ("learning_rate", "rank")
"""Searched unless the user chooses others (proposed)."""

MOST_TRIALS = 200
FAILURES = 3
"""The search stops after this many failed trials in a row."""
KEPT = 3
"""The files of this many trials stay: the best ones. The numbers of all trials stay."""

OTHERS = 3
"""A trial is only compared when this many others have come as far (proposed)."""
NOT_BEFORE = 1 / 3
"""And only after this part of its steps, because the first steps say little (proposed)."""

SMALL_LEAD = 0.01
"""A lead of less than this part of the loss can be chance (proposed)."""


# --- What the user chooses ------------------------------------------------------------


class SearchRange(Choices):
    field: str
    """As it is written in the run file, such as `stages[0].settings.learning_rate`."""
    low: float
    high: float

    @model_validator(mode="after")
    def _in_order(self) -> SearchRange:
        if not (math.isfinite(self.low) and self.low < self.high and math.isfinite(self.high)):
            raise ValueError("the first number has to be lower than the second one")
        return self


class SearchChoices(Choices):
    launch: LaunchChoices
    """What every trial has in common. It has exactly one candidate."""
    ranges: Annotated[list[SearchRange], Field(min_length=1, max_length=len(STEPS_BY_NAME))]
    hours: Annotated[float, Field(gt=0, le=10_000)]
    """The most working time of all trials together."""
    most_micros: Annotated[BigInt, Field(gt=0)] | None = None
    """The most money for all trials together, in the currency of the plan. None means that
    only the time is limited."""
    most_trials: Annotated[int, Field(ge=2, le=MOST_TRIALS)] = 10
    seed: Annotated[int, Field(ge=0, le=2**32 - 1)] = 42
    """The same seed draws the same settings again."""

    @model_validator(mode="after")
    def _one_model(self) -> SearchChoices:
        if len(self.launch.candidates) != 1:
            raise ValueError("a search has exactly one base model")
        fields = [one.field for one in self.ranges]
        if len(set(fields)) < len(fields):
            raise ValueError("each setting can be searched only once")
        return self


class SearchSetting(Answer):
    """A setting that a search can change, with a range to begin with."""

    field: str
    low: float
    high: float
    safe_low: float
    safe_high: float
    chosen: bool
    """Part of the search unless the user leaves it out."""


def _name(field: str) -> str:
    return field.rpartition(".")[2]


def settings_to_search(advice: Recommendation) -> list[SearchSetting]:
    """The recommended value lies in the middle of each range (proposed)."""
    found = []
    for one in advice.settings:
        spread = STEPS_BY_NAME.get(_name(one.field))
        if spread is None or not isinstance(one.value, int | float):
            continue
        if one.safe_low is None or one.safe_high is None:
            continue
        value = float(one.value)
        if spread == "log":
            low, high = value / 5, value * 5
        elif spread == "double":
            low, high = value / 2, value * 2
        elif _name(one.field) == "epochs":
            low, high = value - 1, value + 1
        else:
            low, high = 0.0, one.safe_high
        found.append(
            SearchSetting(
                field=one.field,
                low=_short(max(low, one.safe_low)),
                high=_short(min(high, one.safe_high)),
                safe_low=one.safe_low,
                safe_high=one.safe_high,
                chosen=_name(one.field) in BEGIN_WITH,
            )
        )
    return found


# --- The next settings ----------------------------------------------------------------


def _short(value: float) -> float:
    """Two digits are enough for a try, and are easier to read."""
    return float(f"{value:.2g}")


def searchable(spec: RunSpec) -> Values:
    """Every field of a run file that a search can change, with its value."""
    parts: list[tuple[str, BaseModel]] = []
    if spec.adapter.type is not AdapterType.NONE:  # Without an adapter, its rank means nothing.
        parts.append(("adapter.", spec.adapter))
    parts += [(f"stages[{n}].settings.", stage.settings) for n, stage in enumerate(spec.stages)]
    found: Values = {
        f"{place}{name}": getattr(part, name)
        for place, part in parts
        for name in STEPS_BY_NAME
        if name in type(part).model_fields
    }
    return found


_POWERS = [int(2**n) for n in range(1, 11)]


def _draw(chance: random.Random, one: SearchRange) -> SettingValue:
    spread = STEPS_BY_NAME[_name(one.field)]
    if spread == "double":
        powers = [power for power in _POWERS if one.low <= power <= one.high]
        return chance.choice(powers or [round(one.low)])
    if spread == "log":
        value = math.exp(chance.uniform(math.log(one.low), math.log(one.high)))
    else:
        value = chance.uniform(one.low, one.high)
    return min(max(_short(value), one.low), one.high)


def next_values(
    number: int, ranges: Sequence[SearchRange], base: RunSpec, seed: int, tried: Sequence[Values]
) -> Values | None:
    """The settings of a trial, counted from 1. None when nothing new is left to try. They
    depend only on the arguments, so a search that was stopped goes on with the same ones."""
    if number == 1:
        first = searchable(base)
        return {one.field: first[one.field] for one in ranges}
    chance = random.Random(f"{seed}/{number}")
    for _ in range(100):
        values = {one.field: _draw(chance, one) for one in ranges}
        if values not in tried:
            return values
    return None


def highest(ranges: Sequence[SearchRange], base: RunSpec) -> Values:
    """The trial that needs the most time and memory. The estimate is for this one."""
    values: Values = {}
    first = searchable(base)
    for one in ranges:
        high = max(one.high, float(first[one.field]))
        values[one.field] = round(high) if STEPS_BY_NAME[_name(one.field)] == "double" else high
    return values


def changes_for(values: Values, base: RunSpec) -> dict[str, Any]:
    """The same as fields of the run file. Alpha keeps its share of the rank, so that a larger
    adapter does not also count more strongly."""
    changes: dict[str, Any] = dict(values)
    if (rank := values.get("adapter.rank")) is not None:
        alpha = round(base.adapter.alpha * float(rank) / base.adapter.rank)
        changes["adapter.alpha"] = min(4096, max(1, alpha))
    return changes


# --- Weak trials ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Course:
    """The validation loss of a trial in its last part."""

    checks: tuple[tuple[float, float], ...]
    """Which share of the steps was done, and the loss."""
    share: float
    """Of the steps that are done now."""

    def best_until(self, share: float) -> float | None:
        return min((loss for at, loss in self.checks if at <= share + 1e-9), default=None)

    @property
    def jump(self) -> float:
        """How much the loss changes from one check to the next, in the second half."""
        late = [loss for at, loss in self.checks if at >= 0.5]
        steps = [abs(b - a) for a, b in zip(late, late[1:], strict=False)]
        return statistics.median(steps) if steps else 0.0


def steps_of(events: Sequence[Event], stage: int) -> tuple[int, int | None]:
    """The steps that are done, and all of them. None before the worker knows it."""
    steps = [e for e in events if isinstance(e, StepEvent) and e.stage == stage]
    rows = [e for e in events if isinstance(e, RowsEvent) and e.stage == stage]
    if steps:
        return steps[-1].step, steps[-1].total_steps
    return 0, rows[-1].total_steps if rows else None


def course_of(events: Sequence[Event], stages: int) -> Course:
    """Only the last part counts, because its loss is what trials are compared by."""
    last = stages - 1
    done, total = steps_of(events, last)
    if not total:
        return Course((), 0.0)
    checks = {
        e.step: e.loss
        for e in events
        if isinstance(e, ValidationEvent) and e.stage == last and e.loss is not None
    }
    return Course(
        tuple((step / total, loss) for step, loss in sorted(checks.items())),
        done / total,
    )


def is_weak(now: Course, others: Sequence[Course]) -> bool:
    """After the median stopping rule of Google Vizier (section 3.2.2 of
    https://research.google/pubs/pub46180/): a trial ends when its best loss so far is higher
    than the median of the others at the same point. The paper takes the running average of the
    others, and this takes their best loss, because the best checkpoint is what counts here."""
    if not now.checks or now.checks[-1][0] < NOT_BEFORE:
        return False
    share = now.checks[-1][0]
    mine = now.best_until(share)
    then = [loss for one in others if (loss := one.best_until(share)) is not None]
    return len(then) >= OTHERS and mine is not None and mine > statistics.median(then)


# --- The results ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Tried:
    """A trial that has a loss."""

    run_id: str
    values: Values
    loss: float


def ranked(trials: Sequence[Tried]) -> list[list[Tried]]:
    """Trials with the same settings and other seeds belong together. The best settings come
    first, by the mean of their losses, and in each group the best trial."""
    groups: list[list[Tried]] = []
    for trial in trials:
        group = next((one for one in groups if one[0].values == trial.values), None)
        if group is None:
            groups.append([trial])
        else:
            group.append(trial)
    for group in groups:
        group.sort(key=lambda one: one.loss)
    return sorted(groups, key=lambda group: statistics.fmean(one.loss for one in group))


class Spread(Answer):
    """How much the results differ, and whether the lead of the best one means something."""

    lowest: float
    second: float
    """Of the settings in second place."""
    median: float
    highest: float
    seeds: list[float]
    """The losses of the best settings, one for each seed."""
    could_be_chance: bool
    detail: str
    next_step: str | None
    """None when the best settings were tried with more than one seed."""


def spread_of(trials: Sequence[Tried], best: Course) -> Spread | None:
    """None until two different settings have a result. `best` is the course of the best trial."""
    groups = ranked(trials)
    if len(groups) < 2:
        return None
    first, second = groups[0], groups[1]
    seeds = [one.loss for one in first]
    lead = statistics.fmean(one.loss for one in second) - statistics.fmean(seeds)
    if len(seeds) > 1:
        noise = max(seeds) - min(seeds)
        why = (
            f"With {len(seeds)} seeds, the best settings gave a loss from {min(seeds):.4f} to "
            f"{max(seeds):.4f}. The settings in second place are {lead:.4f} behind."
        )
    else:
        noise = max(best.jump, SMALL_LEAD * seeds[0])
        why = (
            f"The best trial has a loss of {seeds[0]:.4f}, and the second one of "
            f"{second[0].loss:.4f}. From one check to the next, the loss of the best trial "
            f"changes by about {best.jump:.4f}."
        )
    chance = lead <= noise
    losses = [one.loss for one in trials]
    return Spread(
        lowest=min(losses),
        second=second[0].loss,
        median=statistics.median(losses),
        highest=max(losses),
        seeds=seeds,
        could_be_chance=chance,
        detail=why
        + (
            " So the best settings could be better only by chance."
            if chance
            else " So the lead is larger than that."
        ),
        next_step=None if len(seeds) > 1 else "Try the best settings again with another seed.",
    )


# --- The budget -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Measured:
    """How long a trial took, for the plan of the next one."""

    epochs: float
    """Of all its parts, as planned."""
    share: float
    """Of its steps that it made."""
    seconds: float


def epochs_of(spec: RunSpec) -> float:
    return sum(stage.settings.epochs for stage in spec.stages)


def expected_seconds(epochs: float, measured: Sequence[Measured]) -> float | None:
    """A careful guess from the slowest trial so far. None before the first one. A trial that
    ended early says less, because loading the model took a large part of its time."""
    known = [one for one in measured if one.share > 0 and one.epochs > 0]
    long = [one for one in known if one.share >= 0.5] or known
    speeds = [one.seconds / (one.epochs * one.share) for one in long]
    return max(speeds) * epochs if speeds else None


def seconds_for(micros: int, planned: Mapping[str, int | None]) -> int | None:
    """How long the money lasts, at the price of the plan. None when the target is free or its
    price is not known."""
    seconds, cost = planned.get("high_seconds"), planned.get("cost_high_micros")
    if not seconds or not cost:
        return None
    return math.floor(micros * seconds / cost)
