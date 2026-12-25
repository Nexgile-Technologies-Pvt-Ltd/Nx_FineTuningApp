"""What the key of an agent opens, and what a person has to confirm first.

The list names every route that the tools of `nxft mcp` use, and the door opens no other one. So an agent that
finds its key and leaves the tools aside can do no more than with them. A route that approves something, shows
the blind test, makes a test set or changes a setting is not here, and a new route of the app is closed until
somebody adds it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from starlette.routing import compile_path

_API: Final = "/api/v1"
LOCAL_COMPUTER: Final = "local"
"""The ID of the graphics card in this computer. A run there costs nothing but power."""

OPEN: Final = frozenset(
    f"{method} {_API}{path}"
    for method, path in (
        # Look around
        ("GET", "/core/health"),
        ("GET", "/core/jobs/{job_id}"),
        ("GET", "/projects"),
        ("GET", "/projects/{project_id}/lines"),
        ("GET", "/projects/lines/{line_id}"),
        ("GET", "/sources/documents"),
        ("GET", "/sources/documents/{document_id}/text"),
        ("GET", "/datasets/versions"),
        ("GET", "/datasets/versions/{version_id}"),
        ("GET", "/datasets/versions/{version_id}/rows"),
        ("GET", "/training/options"),
        ("GET", "/training/runs"),
        ("GET", "/training/runs/{run_id}"),
        ("GET", "/registry/versions"),
        ("GET", "/registry/versions/{version_id}"),
        ("GET", "/registry/gates"),
        ("GET", "/registry/gates/{gate_id}"),
        ("GET", "/evaluation/test-sets"),
        ("GET", "/evaluation/test-sets/{test_set_id}/cases"),
        ("GET", "/evaluation/versions/{version_id}/check"),
        ("GET", "/evaluation/versions/{version_id}/gate"),
        # Prepare data
        ("POST", "/sources/uploads"),
        ("PUT", "/sources/uploads/{source_id}/{batch_id}/file"),
        ("POST", "/sources/uploads/{source_id}/{batch_id}/finish"),
        ("POST", "/datasets/files"),
        ("POST", "/datasets/versions"),
        ("POST", "/datasets/versions/{version_id}/imports"),
        ("POST", "/datasets/versions/{version_id}/split"),
        ("POST", "/datasets/versions/{version_id}/overlaps/check"),
        ("POST", "/datasets/versions/{version_id}/freeze"),
        # Train. `/plan` starts nothing.
        ("POST", "/training/plan"),
        # Opens the question whether a version may be released. A person answers it.
        ("POST", "/registry/versions/{version_id}/release"),
        # Ask a person, and say which tool is used
        ("POST", "/api/agent-calls"),
        ("POST", "/api/projects/{project_id}/errands"),
        ("GET", "/api/errands/{errand_id}"),
    )
)  # fmt: skip


class ErrandKind(StrEnum):
    """Why a person has to confirm it."""

    MONEY = "money"
    DELETES = "deletes"


LAUNCH: Final = f"POST {_API}/training/launches"
TEST: Final = f"POST {_API}/evaluation/versions/{{version_id}}/check"
DELETE_DATASET: Final = f"DELETE {_API}/datasets/versions/{{version_id}}"

AFTER_A_YES: Final[Mapping[str, ErrandKind]] = {
    LAUNCH: ErrandKind.MONEY,
    TEST: ErrandKind.MONEY,
    DELETE_DATASET: ErrandKind.DELETES,
}
"""Routes that the key opens too, once for each yes of a person."""


@dataclass(frozen=True, slots=True)
class Found:
    route: str
    ids: Mapping[str, str]


def find(method: str, path: str) -> Found | None:
    """The route of a call, or None when it is not for an agent."""
    for route, pattern in _PATTERNS:
        if route.startswith(f"{method} ") and (match := pattern.match(path)):
            return Found(route, match.groupdict())
    return None


def needs_a_yes(route: str, body: Any) -> ErrandKind | None:
    """Why a person has to confirm this call, or None when it can go on."""
    if route == LAUNCH and _is_free(body):
        return None
    return AFTER_A_YES.get(route)


def _is_free(launch: Any) -> bool:
    """A run on this computer, without a setting that the plan calls unusual and wants confirmed."""
    choices = launch.get("choices") if isinstance(launch, dict) else None
    return (
        isinstance(choices, dict)
        and choices.get("target_id") == LOCAL_COMPUTER
        and not launch.get("confirmed_unusual")
    )


_PATTERNS: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (route, compile_path(route.partition(" ")[2])[0]) for route in sorted(OPEN | set(AFTER_A_YES))
)
