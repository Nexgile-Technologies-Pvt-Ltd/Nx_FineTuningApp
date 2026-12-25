"""Says where a model would run, before anything is sent to it (DSK-4): whether the step works without a connection,
and what is missing."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from nx_engine.contracts.catalogue import Catalogue, CatalogueError
from nx_engine.contracts.compute import Compute, ComputeError, PackKind
from nx_engine.contracts.llm import Llm, Place


class Needs(StrEnum):
    NOTHING = "nothing"
    """It runs on this computer."""
    FILES = "files"
    """It could run here, and its files are not complete."""
    PACK = "pack"
    """It could run here, and the add-on pack with the model server is not installed."""
    CONNECTION = "connection"
    """The texts go to another computer."""
    SET_UP = "set_up"
    """Nothing can run it yet."""


@dataclass(frozen=True, slots=True)
class ModelPlace:
    needs: Needs
    detail: str
    next_step: str = ""


def model_place(model_id: str, llm: Llm, catalogue: Catalogue, compute: Compute) -> ModelPlace:
    route = llm.find_route(model_id)
    if route.place is Place.NOWHERE:
        return ModelPlace(Needs.SET_UP, route.detail, route.next_step)
    if route.place is Place.CONNECTION:
        needs = Needs.NOTHING if route.stays_here else Needs.CONNECTION
        return ModelPlace(needs, route.detail)
    pack = _missing_pack(compute)
    try:
        catalogue.local_files(model_id)
    except CatalogueError as error:
        if pack is None:
            return ModelPlace(Needs.FILES, error.detail, error.next_step)
        # The user sees both at once, and can load both while there is a connection.
        return ModelPlace(
            Needs.FILES, f"{error.detail} {pack.detail}", f"{error.next_step} {pack.next_step}"
        )
    return pack or ModelPlace(Needs.NOTHING, route.detail)


def _missing_pack(compute: Compute) -> ModelPlace | None:
    """`serving` runs a model with one of these two packs."""
    for kind in (PackKind.GPU_SERVER, PackKind.MODEL_SERVER):
        try:
            compute.require_pack(kind)
        except ComputeError as error:
            missing = ModelPlace(Needs.PACK, error.detail, error.next_step)
        else:
            return None
    return missing
