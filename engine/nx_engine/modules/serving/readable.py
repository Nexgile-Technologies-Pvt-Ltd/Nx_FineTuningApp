"""Weights of the user are readable only while a program needs them (DSK-12).

A model server can only read plain files. So a file that is made from the weights of the user has a
folder of its own. It is opened before a server starts, and locked again after the last one of them
has ended.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import threading
from collections import Counter, defaultdict
from collections.abc import Callable
from pathlib import Path

from nx_engine.contracts.security import EncryptionMissingError, SecurityError, WorkspaceFiles

log = logging.getLogger(__name__)


class Readable:
    """Counts who uses a folder, because two model servers can use the same adapter."""

    def __init__(self, files: Callable[[], WorkspaceFiles]) -> None:
        self._files = files
        self._users: Counter[Path] = Counter()
        self._locks: defaultdict[Path, threading.Lock] = defaultdict(threading.Lock)
        """One for each folder, because a large model takes seconds."""

    def open(self, folder: Path) -> None:
        """Call `close` once for each `open` that worked. Raises OSError, or SecurityError when a
        file was changed."""
        with self._locks[folder]:
            if not self._users[folder] and folder.is_dir():
                # On a team server without a key, no file is locked.
                with contextlib.suppress(EncryptionMissingError):
                    self._files().unlock_folder(folder)
            self._users[folder] += 1

    def close(self, folder: Path) -> None:
        with self._locks[folder]:
            self._users[folder] -= 1
            if self._users[folder] <= 0:
                del self._users[folder]
                self._lock(folder)

    def clear(self, folder: Path) -> None:
        """An empty folder for a new file. What was there is of no use any more."""
        with self._locks[folder]:
            if not self._users[folder]:
                shutil.rmtree(folder, ignore_errors=True)
            folder.mkdir(0o700, parents=True, exist_ok=True)

    def delete(self, folder: Path) -> bool:
        """Waits until it is locked, if that is happening now. False when a program holds a file
        open, which counts only on Windows."""
        with self._locks[folder]:
            if folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)
            return not folder.exists()

    def lock_unused(self, root: Path) -> None:
        """After a crash or a power cut one of them can still be readable."""
        for folder in [path for path in root.glob("*") if path.is_dir()]:
            with self._locks[folder]:
                if not self._users[folder]:
                    self._lock(folder)

    def _lock(self, folder: Path) -> None:
        if not folder.is_dir():
            return
        try:
            self._files().lock_folder(folder)
        except EncryptionMissingError:
            return  # `security` tells the operator that all files there stay readable.
        except (OSError, SecurityError) as error:
            # Such as a full disk. The app can make the file again, so it is better gone.
            log.warning("A model could not be locked: %s. It is deleted.", type(error).__name__)
            shutil.rmtree(folder, ignore_errors=True)
