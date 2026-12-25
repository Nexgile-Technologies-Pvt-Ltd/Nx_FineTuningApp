"""Readable copies for workers that cannot read encrypted files.

A model server or a training run opens weights by itself, so for that time a readable copy
lies on the disk. Only the user of the computer can open the folder, and the app deletes it
afterwards. What a deletion does not do: wipe the disk. On an SSD parts may stay readable
for somebody with special tools, until the disk uses the place again.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import stat
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Self

_log = logging.getLogger(__name__)


class Folder:
    def __init__(self, parent: Path) -> None:
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = parent / uuid.uuid4().hex
        # Since Python 3.12.4 this mode also sets the permissions on Windows.
        self.path.mkdir(mode=0o700)

    def close(self) -> None:
        _delete(self.path)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_error: object) -> None:
        self.close()


def empty(parent: Path) -> None:
    """Delete what an earlier run could not delete. Call it before any worker starts."""
    if parent.is_dir():
        for path in parent.iterdir():
            _delete(path)


def _delete(path: Path) -> None:
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
        return
    with contextlib.suppress(OSError):
        shutil.rmtree(path, onexc=_allow_and_repeat)
    if path.exists():
        # On Windows a program that still reads a file keeps it from being deleted.
        _log.warning("A private folder could not be emptied. The next start tries again.")


def _allow_and_repeat(repeat: Callable[..., Any], path: str, _error: BaseException) -> None:
    """A worker may have made a file read-only, and Windows does not delete those."""
    Path(path).chmod(stat.S_IRWXU)
    repeat(path)
