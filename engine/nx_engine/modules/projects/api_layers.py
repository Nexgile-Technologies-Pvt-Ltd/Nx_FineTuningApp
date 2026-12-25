"""The route for the layers that an adapter changed."""

from __future__ import annotations

from fastapi import APIRouter

from nx_engine.core.types import Id

from .layers import service as layers
from .layers.views import LayerChanges
from .service import current

router = APIRouter()


@router.get(
    "/lines/{line_id}/layers",
    openapi_extra={"x-right": "look"},
)
def get_layers(
    line_id: Id, version_id: Id | None = None, against_id: Id | None = None
) -> LayerChanges:
    """Return how much one or two adapters changed each layer of their base model.

    Without a version it returns only what can be chosen, and opens no file.
    """
    return layers.read(current(), line_id, version_id, against_id)
