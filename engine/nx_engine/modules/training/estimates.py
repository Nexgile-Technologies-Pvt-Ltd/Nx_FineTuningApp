"""Memory, disk and time of the methods that `compute` does not know yet.

`compute` calculates LoRA and QLoRA, with answers and with pairs (DPO). For any other method this
file asks it for the nearest run that it knows, and corrects the parts that differ.
docs/decisions/E14.9.md has the measurements behind each number. The formulas can go to `compute`
one day, and then only `estimate` stays here.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from nx_engine.contracts.compute import (
    Compute,
    Estimate,
    EstimatePart,
    FitResult,
    Suggestion,
)
from nx_engine.contracts.datasets import Datasets, DatasetsError
from nx_engine.contracts.training import (
    AdapterType,
    Method,
    RunFileError,
    RunSpec,
    parse_run_spec,
)

from .data import contents_of

NEAR = 0.9
"""As in `compute`: above this share of the limit a run may not fit."""
GB = 1024**3

STAND_IN = {
    Method.KTO: Method.SFT,
    Method.CONTINUED_PRETRAINING: Method.SFT,
    Method.ORPO: Method.DPO,
}
"""The method whose memory is nearest: as many answers at the same time in the model."""

METHOD_TIME: Mapping[Method, tuple[float, float]] = {
    # Learning from a row takes about as long as reading it three times, or four times when the
    # step saves memory. KTO reads three times more, and ORPO once less than DPO.
    Method.KTO: (1.75, 2.0),
    Method.ORPO: (0.8, 1.0),
}
TUNING_TIME: Mapping[AdapterType, tuple[float, float]] = {
    # A step of a small model on a processor took 1.8 times as long with DoRA, and 0.9 to 1.0
    # times with all weights. The documentation of PEFT measured up to 2.4 for DoRA.
    AdapterType.DORA: (1.2, 2.4),
    AdapterType.NONE: (0.9, 1.5),
}


def estimate(compute: Compute, datasets: Datasets, spec: RunSpec, target_id: str) -> Estimate:
    """Raises what `Compute.estimate` raises."""
    if _is_known(spec):
        return compute.estimate(_as_json(spec), target_id)
    found = _corrected(compute, datasets, spec, target_id)
    if found.fit in (FitResult.DOES_NOT_FIT, FitResult.MAY_NOT_FIT):
        found = replace(found, suggestion=_suggest(compute, datasets, spec, target_id, found))
    return found


def _is_known(spec: RunSpec) -> bool:
    return spec.adapter.type is AdapterType.LORA and not any(
        stage.method in STAND_IN for stage in spec.stages
    )


def _as_json(spec: RunSpec) -> dict[str, Any]:
    return spec.model_dump(mode="json", by_alias=True)


def _corrected(compute: Compute, datasets: Datasets, spec: RunSpec, target_id: str) -> Estimate:
    whole = compute.estimate(_nearest(spec), target_id)
    if not whole.memory:
        return whole  # Nobody knows how large the model is.
    is_full = spec.adapter.type is AdapterType.NONE
    count = len(spec.stages)
    sizes = [
        _memory(
            whole if count == 1 else compute.estimate(_nearest(spec, number), target_id),
            spec,
            number,
        )
        for number in range(count)
    ]
    parts = max(sizes, key=_total)
    size, limit = _total(parts), whole.memory_limit_bytes
    parameters = _part(whole.memory, "weights") // 2
    disk = _large_files(whole.disk, parameters, spec) if is_full else list(whole.disk)
    disk_size = _total(disk)
    fit, headline = _fit(size, limit), _headline(size, limit)
    if whole.disk_free_bytes is not None and disk_size > whole.disk_free_bytes:
        fit = FitResult.DOES_NOT_FIT
        headline = (
            f"The disk is too full. The run writes about {_text(disk_size)}, and "
            f"{_text(whole.disk_free_bytes)} is free."
        )
    low, high = _time_factors(spec, datasets)
    time, cost = whole.time, whole.cost
    return replace(
        whole,
        fit=fit,
        headline=headline,
        memory=tuple(parts),
        memory_bytes=size,
        disk=tuple(disk),
        disk_bytes=disk_size,
        time=replace(
            time,
            low_seconds=_times(time.low_seconds, low),
            high_seconds=_times(time.high_seconds, high),
            basis=time.basis
            if time.high_seconds is None
            else f"{time.basis} For this method the time was changed by a factor of {low:.1f} to "
            f"{high:.1f}.",
        ),
        cost=replace(
            cost,
            low_micros=_times(cost.low_micros, low),
            high_micros=_times(cost.high_micros, high),
        ),
        suggestion=None,
    )


def _nearest(spec: RunSpec, only: int | None = None) -> dict[str, Any]:
    """The run file of the nearest run that `compute` knows. `only` takes one stage of it."""
    data = _as_json(spec)
    data["adapter"]["type"] = AdapterType.LORA.value
    for stage in data["stages"]:
        method = STAND_IN.get(Method(stage["method"]), Method(stage["method"]))
        stage["method"] = method.value
        if not method.compares:
            stage["settings"]["beta"] = None
    if only is not None:
        data["stages"] = [data["stages"][only]]
        if only > 0 and data["start_from"] is None:
            # It goes on from the stage before, and that needs a frozen copy of the adapter.
            data["start_from"] = {"run_id": "before", "adapter_digest": "sha256:" + "0" * 64}
    return data


# --- Memory and disk ------------------------------------------------------------------


def _memory(near: Estimate, spec: RunSpec, number: int) -> list[EstimatePart]:
    method, kind = spec.stages[number].method, spec.adapter.type
    parts = {part.name: part for part in near.memory}
    before = _total(near.memory)
    if method is Method.ORPO:
        parts.pop("reference", None)
    if method is Method.KTO and (number > 0 or spec.start_from) and (own := parts.get("adapters")):
        parts["reference"] = EstimatePart(
            name="reference",
            label="Reference adapter",
            bytes=own.bytes,
            formula="a frozen copy of the adapter that this method starts from",
        )
    if kind is AdapterType.NONE:
        _train_all_weights(parts)
    elif kind is AdapterType.DORA:
        _add_dora(parts, saves_memory=spec.stages[number].settings.gradient_checkpointing)
    overhead = parts.pop("overhead", None)
    if overhead is not None:
        # `compute` adds 5% of everything for the space between blocks of memory.
        more = _total(parts.values()) + overhead.bytes - before
        parts["overhead"] = replace(overhead, bytes=overhead.bytes + max(0, round(0.05 * more)))
    return list(parts.values())


def _train_all_weights(parts: dict[str, EstimatePart]) -> None:
    """Every weight in 32 bits, and for each of them a gradient and two numbers of AdamW."""
    parameters = parts["weights"].bytes // 2
    billions = f"{parameters / 1e9:.2f} billion parameters"
    parts.pop("adapters", None)
    new = {
        "weights": ("Model weights", 4, f"{billions} × 32 bits ÷ 8, because all of them train"),
        "gradients": ("Gradients", 4, "one 32-bit value for each parameter"),
        "optimiser": ("Optimiser", 8, "two 32-bit values for each parameter (AdamW)"),
    }
    others = {name: part for name, part in parts.items() if name not in new}
    parts.clear()
    for name, (label, width, formula) in new.items():
        size = parameters * width
        parts[name] = EstimatePart(name=name, label=label, bytes=size, formula=formula)
    parts.update(others)
    if step := parts.get("activations"):
        parts["activations"] = replace(
            step,
            bytes=step.bytes + parameters,
            formula=f"{step.formula}, and {_text(parameters)} while the gradients of the word "
            "table are added up",
        )


def _add_dora(parts: dict[str, EstimatePart], *, saves_memory: bool) -> None:
    """DoRA builds the whole changed weight of a layer for a moment, to see how large it is."""
    step = parts.get("activations")
    if step is None:
        return
    parameters = parts["weights"].bytes // 2
    more = 0.4 * step.bytes + parameters / 4 if saves_memory else 0.7 * step.bytes
    parts["activations"] = replace(
        step,
        bytes=step.bytes + round(more),
        formula=f"{step.formula}, and {_text(round(more))} for the size of each changed weight "
        "(DoRA)",
    )


def _large_files(
    disk: Sequence[EstimatePart], parameters: int, spec: RunSpec
) -> list[EstimatePart]:
    # The newest ones, the best one, and the one that is being written.
    count = (spec.checkpoints.keep + 2) * len(spec.stages)
    each = 12 * parameters
    own = {
        "checkpoints": EstimatePart(
            name="checkpoints",
            label="Checkpoints",
            bytes=each * count,
            formula=f"{count} checkpoints × {_text(each)}: every weight and two values of the "
            "optimiser for it, in 32 bits",
        ),
        "result": EstimatePart(
            name="result",
            label="Result",
            bytes=2 * parameters * len(spec.stages),
            formula=f"the whole model in 16 bits ({_text(2 * parameters)}) of each stage",
        ),
    }
    return [part for part in disk if part.name not in own] + list(own.values())


def _part(parts: Sequence[EstimatePart], name: str) -> int:
    return sum(part.bytes for part in parts if part.name == name)


def _total(parts: Any) -> int:
    return sum(part.bytes for part in parts)


def _fit(size: int, limit: int | None) -> FitResult:
    if limit is None:
        return FitResult.UNKNOWN
    if size > limit:
        return FitResult.DOES_NOT_FIT
    return FitResult.MAY_NOT_FIT if size > limit * NEAR else FitResult.FITS


def _headline(size: int, limit: int | None) -> str:
    needs = f"needs about {_text(size)} of memory"
    if limit is None:
        return f"This run {needs}. How much is free there is not known."
    free = f"{_text(limit)} is free"
    match _fit(size, limit):
        case FitResult.DOES_NOT_FIT:
            return f"This run does not fit. It {needs}, and only {free}."
        case FitResult.MAY_NOT_FIT:
            return (
                f"This run may not fit. It {needs}, and {free}. An estimate can be wrong by more "
                "than what is left."
            )
        case _:
            return f"This run {needs}, and {free}."


def _text(size: int) -> str:
    """As `compute` writes it, because both stand on one page."""
    return f"{size / GB:.1f} GB" if size >= GB else f"{size / 1024**2:.0f} MB"


# --- Time -----------------------------------------------------------------------------


def _time_factors(spec: RunSpec, datasets: Datasets) -> tuple[float, float]:
    """How much longer than the nearest run. Each stage counts with its rows and epochs."""
    tuning = TUNING_TIME.get(spec.adapter.type, (1.0, 1.0))
    sums, weight = [0.0, 0.0], 0.0
    for stage in spec.stages:
        rows, share = _rows(stage.dataset.version_id, stage.method, datasets)
        method = METHOD_TIME.get(stage.method, (1.0, 1.0))
        if stage.method is Method.CONTINUED_PRETRAINING:
            share *= _uncut(stage.dataset.version_id, stage.settings.max_length, datasets)
        own = rows * stage.settings.epochs
        weight += own
        for side in (0, 1):
            sums[side] += own * share * method[side] * tuning[side]
    return (sums[0] / weight, sums[1] / weight) if weight else tuning


def _rows(version_id: str, method: Method, datasets: Datasets) -> tuple[int, float]:
    """All training rows, which `compute` counts, and how many of them the worker gets as a part
    of that. A pair gives KTO two."""
    try:
        contents = contents_of(datasets.get_version(version_id), datasets)
    except DatasetsError:
        return 1, 1.0
    every = sum(contents.rows.values())
    return (every, contents.rows_for(method) / every) if every else (1, 1.0)


def _uncut(version_id: str, longest: int, datasets: Datasets) -> float:
    """A long text becomes several rows, and `compute` counts only the first of them."""
    try:
        lengths = contents_of(datasets.get_version(version_id), datasets).text_tokens
    except DatasetsError:
        return 1.0
    cut = sum(min(length, longest) for length in lengths)
    return sum(lengths) / cut if cut else 1.0


def _times(value: int | None, factor: float) -> int | None:
    return None if value is None else round(value * factor)


# --- A change that makes it fit -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Change:
    text: str
    fields: Mapping[str, object]


def _changes(spec: RunSpec, near: Suggestion | None) -> Iterator[_Change]:
    """From the one that changes the result least."""
    kind, bits = spec.adapter.type, spec.precision.weights_bits
    if near is not None and kind is not AdapterType.NONE:
        yield _Change(near.text.split(" Then it needs", 1)[0], near.changes)
    fewer = [(f"in {n} bits (QLoRA)", {"precision.weights_bits": n}) for n in (8, 4) if n < bits]
    if kind is AdapterType.LORA:
        for how, fields in fewer:
            yield _Change(f"Load the model {how}. The result can be a little weaker.", fields)
        return
    what = "all weights" if kind is AdapterType.NONE else "DoRA"
    lora = {"adapter.type": AdapterType.LORA.value}
    yield _Change(f"Train a LoRA adapter instead of {what}.", lora)
    for how, fields in fewer:
        yield _Change(f"Train a LoRA adapter instead of {what}, on a model {how}.", lora | fields)


def _suggest(
    compute: Compute, datasets: Datasets, spec: RunSpec, target_id: str, now: Estimate
) -> Suggestion | None:
    limit = now.memory_limit_bytes
    if limit is None:
        return None
    near = compute.estimate(_nearest(spec), target_id).suggestion
    for change in _changes(spec, near):
        data = _as_json(spec)
        for place, value in change.fields.items():
            _put(data, place.split("."), value)
        try:
            changed = parse_run_spec(data)
        except RunFileError:
            continue  # For example a batch of one row, which KTO cannot use.
        if _is_known(changed):
            found = compute.estimate(_as_json(changed), target_id)
        else:
            found = _corrected(compute, datasets, changed, target_id)
        if found.fit is FitResult.FITS:
            return Suggestion(
                text=f"{change.text} Then it needs about {_text(found.memory_bytes)}.",
                changes=change.fields,
                memory_bytes=found.memory_bytes,
            )
    return None


def _put(data: Any, place: Sequence[str], value: object) -> None:
    for name in place[:-1]:
        data = data[int(name) if name.isdigit() else name]
    data[place[-1]] = value
