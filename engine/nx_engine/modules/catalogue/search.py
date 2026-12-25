"""Filters for the list of models (CAT-1), and whether a model runs on this computer."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from nx_engine.contracts.catalogue import ModelEntry, ModelKind, ModelUse
from nx_engine.contracts.compute import (
    Compute,
    ComputeError,
    FitResult,
    Method,
    ModelShape,
    Workload,
)
from nx_engine.modules.catalogue.gate import terms_of

CHAT_BITS = 4
"""The smallest weights that the app serves. A model that is too large with them is too large."""


class RunsHere(StrEnum):
    YES = "yes"
    PERHAPS = "perhaps"
    """The estimate is close to the limit."""

    NO = "no"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True, kw_only=True)
class Answer:
    """Whether a model can answer on this computer, and why."""

    result: RunsHere
    reason: str
    needed_bytes: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelFilter:
    """Fields that are None or empty do not filter. Several values of one field mean "or"."""

    text: str = ""
    kinds: Sequence[ModelKind] = ()
    uses: Sequence[ModelUse] = ()
    licences: Sequence[str] = ()
    publishers: Sequence[str] = ()
    origins: Sequence[str] = ()
    min_parameters: int | None = None
    max_parameters: int | None = None


def matches(entry: ModelEntry, wanted: ModelFilter) -> bool:
    """An unknown fact never matches a filter on that fact."""
    text = wanted.text.strip().casefold()
    if text and not any(
        text in name.casefold()
        for name in (entry.id, entry.name, entry.repository or "", *entry.aliases)
    ):
        return False
    if wanted.kinds and entry.kind not in wanted.kinds:
        return False
    if wanted.uses and entry.use not in wanted.uses:
        return False
    if wanted.licences and not {item.name for item in terms_of(entry)} & set(wanted.licences):
        return False
    if wanted.publishers and entry.publisher.value not in wanted.publishers:
        return False
    if wanted.origins and entry.origin_country.value not in wanted.origins:
        return False
    size = entry.parameters.value
    if wanted.min_parameters is not None and (size is None or size < wanted.min_parameters):
        return False
    return wanted.max_parameters is None or (size is not None and size <= wanted.max_parameters)


def shape_of(entry: ModelEntry) -> ModelShape | None:
    """What `compute` needs to estimate memory. None when the size is unknown."""
    if entry.parameters.value is None:
        return None
    details = entry.architecture
    if details is None:
        return ModelShape(parameters=entry.parameters.value)
    return ModelShape(
        parameters=entry.parameters.value,
        layers=details.layers,
        hidden_size=details.hidden_size,
        attention_heads=details.attention_heads,
        key_value_heads=details.key_value_heads,
        intermediate_size=details.intermediate_size,
        vocabulary_size=details.vocabulary_size,
        architecture=details.name,
    )


def runs_here(entry: ModelEntry, compute: Compute) -> Answer:
    if entry.kind is ModelKind.HOSTED:
        return Answer(result=RunsHere.NO, reason="It runs only at its provider.")
    shape = shape_of(entry)
    if shape is None:
        return Answer(result=RunsHere.UNKNOWN, reason="The size of this model is unknown.")
    try:
        estimate = compute.estimate(
            Workload(model=shape, method=Method.CHAT, weight_bits=CHAT_BITS)
        )
    except ComputeError as error:
        return Answer(result=RunsHere.UNKNOWN, reason=error.detail)
    result = {
        FitResult.FITS: RunsHere.YES,
        FitResult.MAY_NOT_FIT: RunsHere.PERHAPS,
        FitResult.DOES_NOT_FIT: RunsHere.NO,
        FitResult.UNKNOWN: RunsHere.UNKNOWN,
    }[estimate.fit]
    return Answer(result=result, reason=estimate.headline, needed_bytes=estimate.memory_bytes)


@dataclass(frozen=True, slots=True, kw_only=True)
class Facets:
    """The values that the filters offer."""

    licences: tuple[str, ...]
    publishers: tuple[str, ...]
    origins: tuple[str, ...]


def facets(entries: Iterable[ModelEntry]) -> Facets:
    listed = list(entries)
    return Facets(
        licences=_sorted(item.name for entry in listed for item in terms_of(entry)),
        publishers=_sorted(entry.publisher.value for entry in listed),
        origins=_sorted(entry.origin_country.value for entry in listed),
    )


def _sorted(values: Iterable[str | None]) -> tuple[str, ...]:
    return tuple(sorted({value for value in values if value}, key=str.casefold))
