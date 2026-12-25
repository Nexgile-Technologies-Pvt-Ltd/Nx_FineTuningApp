"""Contract of `publishing`: hand a model line of this computer to a team server (DSK-14, E02.2).

The transfer goes one way. The desktop app sends an export (E17.6) in parts, and from then on the copy on the server is
the official one. What was decided and measured on the desktop goes along to be read, and counts for nothing there.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalSlice:
    """One category of a test run of the desktop."""

    name: str
    cases: int
    passed: int


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalScore:
    """One test run of the desktop. Not official on the server."""

    run_id: str
    test_set_name: str
    test_set_version: int
    cases: int
    passed: int
    critical_failures: int
    has_blind_cases: bool
    finished_at: datetime | None
    slices: tuple[LocalSlice, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalDecision:
    """What somebody decided about the version on the desktop. Not official on the server."""

    what: str
    is_approved: bool
    reason: str
    decided_by: str
    decided_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class Origin:
    """Where a version on the server came from."""

    version_id: str
    """On the server."""
    line_id: str
    line_name_there: str
    """How the line is called on the desktop."""
    number_there: int
    published_by: str
    published_at: datetime
    notes: tuple[str, ...]
    """What did not come in as it was."""
    computer: str
    has_rows: bool
    """False when the training rows stayed on the desktop. The trail of the version ends there."""
    scores: tuple[LocalScore, ...]
    decisions: tuple[LocalDecision, ...]


class ArrivalNotFoundError(NotFoundError):
    """The upload has ended, was given up or belongs to somebody else."""

    code = "publishing.arrival_not_found"

    def __init__(self) -> None:
        super().__init__(
            "The server does not know this upload any more.", next_step="Publish the version again."
        )


class WrongPlaceError(ConflictError):
    """A part does not begin where the last one ended."""

    code = "publishing.wrong_place"

    def __init__(self, received: int) -> None:
        super().__init__(
            f"The server has {received} bytes of this upload.", next_step="Go on from there."
        )
        self.received = received


class PartDamagedError(InvalidError):
    """What arrived is not what was sent."""

    code = "publishing.part_damaged"

    def __init__(self, what: str = "A part of the upload") -> None:
        super().__init__(
            f"{what} arrived damaged.", next_step="Try again. If it happens again, ask IT."
        )


class ServerTooOldError(ConflictError):
    """The desktop has things that the server does not know yet."""

    code = "publishing.server_too_old"

    def __init__(self, app: str, server: str) -> None:
        super().__init__(
            f"The server has version {server}, and this app has version {app}.",
            next_step="Ask the person who runs the server to update it, then publish again.",
        )


class NotAllowedThereError(ConflictError):
    """The rules of the server do not allow the base model or a teacher."""

    code = "publishing.not_allowed_there"

    def __init__(self, reason: str, next_step: str) -> None:
        super().__init__(f"The server does not take this version. {reason}", next_step=next_step)


@runtime_checkable
class Publishing(Protocol):
    """What `publishing` offers the other modules."""

    def origin_of(self, version_id: str) -> Origin | None:
        """On a team server: where this version was published from. None when it was made here."""
        ...
