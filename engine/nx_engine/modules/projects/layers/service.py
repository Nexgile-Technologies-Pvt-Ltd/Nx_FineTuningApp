"""What each adapter of a model line changed, layer by layer. Opens a file only after `registry`
has checked it: every byte, the signature, and that the version is not damaged."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from functools import lru_cache

from nx_engine.contracts.catalogue import Catalogue, CatalogueError
from nx_engine.contracts.projects import ProjectsError
from nx_engine.contracts.registry import FileRole, LoadPurpose, Registry, Version
from nx_engine.core import artifacts, registry

from ..service import ProjectsService
from .measure import Change, NotMeasurableError, Part, combined, measure
from .tensors import BadTensorsError, Tensors
from .views import AdapterChange, LayerChange, LayerChanges, LayerVersion, ModuleChange, Unmeasured

MOST_SETTINGS = 1_000_000
"""The settings of an adapter are a few kilobytes."""
MOST_VERSIONS = 500


class NotOnThisLineError(ProjectsError):
    code = "projects.version_not_on_line"
    status = 404
    next_step = "Load the page again, and choose one of the versions in the list."


class OtherBaseModelError(ProjectsError):
    code = "projects.other_base_model"
    status = 409
    next_step = "Choose two versions that were trained on the same revision of the same model."


class AdapterUnreadableError(ProjectsError):
    code = "projects.adapter_unreadable"
    status = 422
    next_step = "Make the version again from its run."


def read(
    service: ProjectsService, line_id: str, version_id: str | None, against_id: str | None
) -> LayerChanges:
    line = service.get_line(line_id)
    versions = {it.id: it for it in _versions(line.id)}
    chosen = [_find(versions, it) for it in dict.fromkeys((version_id, against_id)) if it]
    if len(chosen) == 2 and chosen[0].base.digest != chosen[1].base.digest:
        raise OtherBaseModelError(
            f"{chosen[0].name} was trained on {_base(chosen[0])}, and {chosen[1].name} on "
            f"{_base(chosen[1])}. The same layer is not the same thing in both, so their changes "
            "cannot be compared."
        )
    return LayerChanges(
        line_id=line.id,
        versions=[
            LayerVersion(
                version_id=it.id,
                name=it.name,
                base_name=it.base.name,
                base_digest=it.base.digest,
                is_adapter=it.is_adapter,
            )
            for it in sorted(versions.values(), key=lambda it: it.number, reverse=True)
        ],
        changes=[_change_of(it) for it in chosen],
        is_sample_data=registry.current().source("registry") == "fake",
    )


def _versions(line_id: str) -> list[Version]:
    known = registry.get(Registry)
    page = known.list_versions(line_id)
    found = list(page.items)
    while page.next_cursor is not None and len(found) < MOST_VERSIONS:
        page = known.list_versions(line_id, cursor=page.next_cursor)
        found.extend(page.items)
    return found


def _find(versions: dict[str, Version], version_id: str) -> Version:
    if version_id not in versions:
        raise NotOnThisLineError("This model line has no such version.")
    return versions[version_id]


def _base(version: Version) -> str:
    return f"{version.base.name}, revision {version.base.revision[:12]}"


def _change_of(version: Version) -> AdapterChange:
    empty = AdapterChange(
        version_id=version.id,
        name=version.name,
        base_name=version.base.name,
        total=None,
        layers=[],
        layers_known=False,
        outside=[],
        not_measured=[],
        unmeasured=None,
    )
    if not version.is_adapter:
        return empty.model_copy(update={"unmeasured": _whole_model(version)})
    # Nothing is put on a model here, so the base model is the one that the version names.
    permit = registry.get(Registry).check_load(
        version.id, LoadPurpose.EVALUATION, base_digest=version.base.digest
    )
    weights = [file for file in permit.files if file.role is FileRole.ADAPTER]
    settings = [file for file in permit.files if file.role is FileRole.ADAPTER_CONFIG]
    if len(weights) != 1 or len(settings) != 1:
        return empty.model_copy(
            update={
                "unmeasured": Unmeasured(
                    reason=f"{version.name} does not hold one adapter with its settings.",
                    needs="The chart needs one file with the adapter, and one with its settings.",
                    parent_version_id=None,
                )
            }
        )
    try:
        change = _measured(weights[0].digest, settings[0].digest)
    except BadTensorsError as problem:
        raise AdapterUnreadableError(
            f"The adapter of {version.name} cannot be read: {problem}."
        ) from problem
    except NotMeasurableError as problem:
        needs = "The chart would need the weights of the base model beside the adapter."
        unmeasured = Unmeasured(reason=str(problem), needs=needs, parent_version_id=None)
        return empty.model_copy(update={"unmeasured": unmeasured})
    count = _layers_of(version, change)
    return empty.model_copy(
        update={
            "total": change.total,
            "layers": _layers(change.parts, count),
            "layers_known": count is not None,
            "outside": _modules(part for part in change.parts if part.layer is None),
            "not_measured": list(change.not_measured),
        }
    )


def _whole_model(version: Version) -> Unmeasured:
    return Unmeasured(
        reason=f"{version.name} holds whole weights and no adapter. It was fully tuned, or its "
        "adapter was merged into the model.",
        needs="The chart would need the adapter as it was before the merge, or the weights of the "
        "base model to compare with.",
        parent_version_id=version.parent_version_id,
    )


@lru_cache(maxsize=32)
def _measured(weights_digest: str, settings_digest: str) -> Change:
    """A file with this digest never changes. It is checked before every use all the same."""
    with artifacts.open(settings_digest) as file:
        raw = file.read(MOST_SETTINGS + 1)
    try:
        settings = json.loads(raw) if len(raw) <= MOST_SETTINGS else None
    except (ValueError, RecursionError):
        settings = None
    if not isinstance(settings, dict):
        raise BadTensorsError("its settings are not readable")
    with artifacts.open(weights_digest) as file:
        return measure(Tensors(file), settings)


def _layers_of(version: Version, change: Change) -> int | None:
    """How many layers the base model has. None when nobody knows, or when it cannot be right."""
    try:
        details = registry.get(Catalogue).get_model(version.base.model_id).architecture
    except CatalogueError:
        return None
    highest = max((part.layer for part in change.parts if part.layer is not None), default=-1)
    return details.layers if details and details.layers > highest else None


def _layers(parts: Sequence[Part], count: int | None) -> list[LayerChange]:
    found: dict[int, list[Part]] = {}
    for part in parts:
        if part.layer is not None:
            found.setdefault(part.layer, []).append(part)
    if not found:
        return []
    return [
        LayerChange(
            layer=layer,
            size=combined(part.size for part in found[layer]) if layer in found else None,
            modules=_modules(found.get(layer, [])),
        )
        for layer in range(count if count is not None else max(found) + 1)
    ]


def _modules(parts: Iterable[Part]) -> list[ModuleChange]:
    return [
        ModuleChange(module=part.module, size=part.size, rank=part.rank)
        for part in sorted(parts, key=lambda part: -part.size)
    ]
