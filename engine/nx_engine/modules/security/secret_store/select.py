"""Which store this computer has.

The choice depends on the operating system only. No setting, file or environment
variable of the user can put a weaker store in its place. The one exception are the
stores for developers and automatic checks, and only a source checkout has them:
`NX_TEST_SECRET_STORE=memory` or `NX_TEST_SECRET_STORE=file:<full path>`.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path

from nx_engine.contracts.security import (
    SecretStoreState,
    SecretStoreStatus,
    SecretStoreUnavailableError,
)
from nx_engine.modules.security.secret_store.base import GuardedStore, OsStore

TEST_STORE_VARIABLE = "NX_TEST_SECRET_STORE"
_CODE_FOLDER = Path(__file__).resolve()


def choose_store(
    *,
    platform: str = sys.platform,
    environment: Mapping[str, str] = os.environ,
    code_folder: Path = _CODE_FOLDER,
) -> OsStore:
    kind, _, file = environment.get(TEST_STORE_VARIABLE, "").partition(":")
    if kind and is_source_checkout(code_folder):
        from nx_engine.modules.security.secret_store import for_tests

        if kind == "memory":
            return for_tests.MemoryStore()
        if kind == "file" and Path(file).is_absolute():
            return for_tests.ReadableFileStore(Path(file))
    if platform == "win32":
        from nx_engine.modules.security.secret_store.windows import WindowsStore

        return GuardedStore(WindowsStore())
    if platform == "darwin":
        from nx_engine.modules.security.secret_store.macos import MacosStore

        # The first use after an update can show a window of macOS. Give the user time.
        return GuardedStore(MacosStore(), time_limit=20.0)
    if platform == "linux":
        from nx_engine.modules.security.secret_store.linux import LinuxStore

        return GuardedStore(LinuxStore())
    return NoStore(platform)


def is_source_checkout(code_folder: Path) -> bool:
    """True only for a developer or an automatic check. An installed app has no `.git`
    above its code, and when in doubt the answer is no."""
    try:
        return any((folder / ".git").exists() for folder in code_folder.parents)
    except OSError:
        return False


class NoStore:
    """For a system that the app does not know."""

    max_length: int | None = None

    def __init__(self, platform: str) -> None:
        self.name = "No secret store"
        self._reason = f"The app does not know the secret store of this system ({platform})."

    def status(self) -> SecretStoreStatus:
        return SecretStoreStatus(
            state=SecretStoreState.UNAVAILABLE,
            name=self.name,
            reason=self._reason,
            next_step=SecretStoreUnavailableError.next_step,
        )

    def read(self, key: str) -> str | None:
        raise SecretStoreUnavailableError(self._reason)

    def write(self, key: str, value: str) -> None:
        raise SecretStoreUnavailableError(self._reason)

    def remove(self, key: str) -> None:
        raise SecretStoreUnavailableError(self._reason)

    def unlock(self) -> None:
        raise SecretStoreUnavailableError(self._reason)
