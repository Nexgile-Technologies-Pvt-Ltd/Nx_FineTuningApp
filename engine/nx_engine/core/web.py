"""Helpers for the routes of a module, and the one format for errors."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Annotated, Any

from fastapi import Depends, Query
from fastapi.responses import JSONResponse
from pydantic import Field

from .errors import AppError
from .types import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, ContractModel, PageRequest

PROBLEM_JSON = "application/problem+json"


class Problem(ContractModel):
    """An error, as `application/problem+json` (RFC 9457)."""

    type: str = "about:blank"
    title: str
    status: int
    code: str = Field(description="Stable name of the error. Safe to test for in code.")
    detail: str = Field(description="What went wrong, in plain sentences.")
    next_step: str = Field(description="What the person can do about it.")


_mask: Callable[[str], str] = str


def use_mask(mask: Callable[[str], str]) -> None:
    """Let `mask` hide secrets in every error text. The module `security` calls this when it starts."""
    global _mask
    _mask = mask


def problem(status: int, title: str, code: str, detail: str, next_step: str) -> JSONResponse:
    """Return an error in the one format that every route uses."""
    body = _problem(status, title, code, detail, next_step)
    return JSONResponse(body.model_dump(mode="json"), status_code=status, media_type=PROBLEM_JSON)


def _problem(status: int, title: str, code: str, detail: str, next_step: str) -> Problem:
    return Problem(
        title=title, status=status, code=code, detail=_mask(detail), next_step=_mask(next_step)
    )


def as_problem(error: AppError) -> Problem:
    """Return an error as data, for a route that reports it inside a normal answer."""
    return _problem(error.status, error.title, error.code, error.detail, error.next_step)


def problem_from(error: Exception) -> JSONResponse | None:
    """Turn an error with `code`, `detail` and `next_step` into an answer. Return None for any other error."""
    code, detail = getattr(error, "code", None), getattr(error, "detail", None)
    if not (isinstance(code, str) and isinstance(detail, str) and hasattr(error, "next_step")):
        return None
    status = getattr(error, "status", None)
    if not isinstance(status, int):
        status = status_for(code)
    title = getattr(error, "title", None) or _TITLES.get(status, "This did not work")
    return problem(status, title, code, detail, error.next_step or "Go back and try another way.")


# The first pattern that fits decides. An error class with its own `status` never gets here.
_STATUS_BY_NAME = (
    (re.compile(r"not_found|unknown"), 404),
    (re.compile(r"conflict|in_use|busy|frozen|archived|already|not_ready|state"), 409),
    (re.compile(r"unavailable|not_available|locked|unreachable|loading|not_running|missing"), 503),
    (re.compile(r"refused|not_allowed|not_trusted|required|limit|not_passed|not_released"), 403),
)
_TITLES = {
    400: "This did not work",
    403: "The app refused this",
    404: "Not found",
    409: "This clashes with something that already exists",
    503: "Not available",
}


def status_for(code: str) -> int:
    """Return the HTTP status that the name of an error suggests."""
    name = code.rpartition(".")[2]
    return next((status for pattern, status in _STATUS_BY_NAME if pattern.search(name)), 400)


def _page_request(
    cursor: Annotated[str | None, Query(description="`next_cursor` of the page before")] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
) -> PageRequest:
    return PageRequest(cursor=cursor, limit=limit)


PageQuery = Annotated[PageRequest, Depends(_page_request)]
"""Use as the type of a route parameter to accept `?cursor=&limit=`."""


def route_of(scope: Mapping[str, Any]) -> str:
    """The pattern of the address, such as `/api/v1/hello/greetings/{greeting_id}`.

    For logs and figures, because the address itself may hold a name. A route in a router of a router knows only the
    end of its pattern, so this asks FastAPI for the whole one.
    """
    whole = scope.get("fastapi", {}).get("effective_route_context")
    path = getattr(whole, "path", None) or getattr(scope.get("route"), "path", None)
    return str(path or "unknown")
