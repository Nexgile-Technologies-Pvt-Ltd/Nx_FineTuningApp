"""Small steps on the disk that have to survive a stop at any moment."""

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any


def save_json(path: Path, data: dict[str, Any]) -> None:
    """The old file stays until the new one is complete on the disk."""
    draft = path.with_name(path.name + ".new")
    with draft.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=2)
        file.flush()
        os.fsync(file.fileno())
    replace(draft, path)


def replace(new: Path, old: Path) -> None:
    os.replace(new, old)
    sync_folder(old.parent)


def sync_file(path: Path) -> None:
    with path.open("rb+") as file:
        os.fsync(file.fileno())


def sync_folder(folder: Path) -> None:
    """Windows cannot do this for a folder, and NTFS keeps a journal of renames itself."""
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            handle = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(handle)
            finally:
                os.close(handle)
