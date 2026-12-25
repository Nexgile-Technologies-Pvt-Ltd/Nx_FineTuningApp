"""Routes of `desktop`. The app adds `/api/v1/desktop` in front of each path."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import StreamingResponse

from nx_engine.contracts.desktop import Desktop
from nx_engine.core import registry

router = APIRouter()


@router.get(
    "/updates/file",
    response_class=StreamingResponse,
    openapi_extra={
        "x-right": "desktop_only",
        "x-internal": "The app checks what comes and installs it.",
    },
)
def get_update_file(
    address: Annotated[str, Query(max_length=2000)],
    name: Annotated[str, Query(max_length=300)],
    start: Annotated[int, Query(ge=0)] = 0,
) -> StreamingResponse:
    """Pass on one file from the update address. 206 says that it begins at `start`."""
    file = registry.get(Desktop).open_update_file(address, name, start)
    return StreamingResponse(
        file.chunks,
        status_code=206 if file.start else 200,
        media_type="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )
