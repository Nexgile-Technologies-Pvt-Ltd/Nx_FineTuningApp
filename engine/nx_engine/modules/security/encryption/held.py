"""The key of a team server, for as long as the customer lets the app use it.

Whatever needs the key asks here each time, and nobody keeps a copy. So all of it stops at the same moment
when the customer takes the key back, and goes on when the key is there again.
"""

from __future__ import annotations

from datetime import datetime
from typing import Final

from nx_engine.contracts.security import ServerKeyLockedError
from nx_engine.core.types import utc_now
from nx_engine.modules.security.encryption.keys import WorkspaceKey


class HeldKey:
    def __init__(self, key: WorkspaceKey) -> None:
        self.id: Final = key.id
        self._key: WorkspaceKey | None = key
        self.problem: ServerKeyLockedError | None = None
        self.locked_at: datetime | None = None

    def get(self) -> WorkspaceKey:
        """Raises ServerKeyLockedError while the customer does not let the app use the key."""
        if self._key is None:
            assert self.problem
            raise ServerKeyLockedError(self.problem.detail, next_step=self.problem.next_step)
        return self._key

    def for_files(self) -> bytes:
        return self.get().derive("files")

    def lock(self, problem: ServerKeyLockedError) -> None:
        self.problem, self._key = problem, None
        self.locked_at = self.locked_at or utc_now()

    def open(self, key: WorkspaceKey) -> None:
        if key.id != self.id:
            raise ValueError("this is the key of another server")
        self._key = key
        self.problem = self.locked_at = None
