"""Small helpers for files: long paths on Windows, digests, and calm deletes."""

from __future__ import annotations

import errno
import hashlib
import os
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path


def native(path: Path) -> str:
    """A path that also works beyond 260 characters on Windows, whatever its settings."""
    if sys.platform != "win32":
        return str(path.absolute())
    # Windows takes such a path as it is, also a ".." in it, which no file can have as its name.
    text = os.path.abspath(path)
    if text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def sha256(path: Path) -> str:
    with open(native(path), "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def is_disk_full(error: OSError) -> bool:
    # 112 is ERROR_DISK_FULL, 39 is ERROR_HANDLE_DISK_FULL.
    return error.errno in (errno.ENOSPC, errno.EDQUOT) or getattr(error, "winerror", None) in (
        39,
        112,
    )


def patiently(action: Callable[[], None], *, tries: int = 6, wait: float = 0.2) -> None:
    """Antivirus programs lock a new file for a moment on Windows. Try again then."""
    for attempt in range(tries):
        try:
            return action()
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(wait * 2**attempt)


def remove_tree(folder: Path) -> None:
    """Remove a folder and all that is in it, also write-protected files."""

    def make_writable(function: Callable[[str], object], path: str, _: BaseException) -> None:
        if not os.path.lexists(path):
            return
        os.chmod(os.path.dirname(path), 0o700)
        if not os.path.islink(path):
            os.chmod(path, 0o700)
        function(path)

    if folder.is_symlink():
        folder.unlink()
    elif folder.exists():
        patiently(lambda: shutil.rmtree(native(folder), onexc=make_writable))


def free_space(folder: Path) -> int:
    for place in (folder, *folder.parents):
        if place.exists():
            return shutil.disk_usage(place).free
    return shutil.disk_usage(Path.cwd()).free
