"""Connections of the core of a team server: to its database, its storage, its trace collector and its gateways.

The admin of the server names the first three when the server is installed, and the last ones belong to the
installation, so no user has to allow them. `security` stops every connection that nobody declared, so it gives a way
to declare these.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from typing import Any

type Permit = Callable[[str], AbstractContextManager[Any]]
"""Gets the name or address of a computer. Within the block, this thread may connect to it."""

_permit: Permit | None = None


def use_permit(permit: Permit | None) -> None:
    """Say how a connection is declared. `security` calls this when it starts."""
    global _permit
    _permit = permit


def connecting(host: str) -> AbstractContextManager[Any]:
    """Connect to this computer only within this block."""
    return _permit(host) if _permit else nullcontext()
