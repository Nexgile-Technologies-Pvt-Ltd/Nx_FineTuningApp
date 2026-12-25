"""Keeps the files of versions in the workspace until ``core.artifacts`` (#27) does it.

It uses the layout that docs/architecture.md gives: one file for each content, named by its
SHA-256 digest. Nothing is encrypted here yet. That comes with ``core.artifacts``.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

from nx_engine.modules.registry.ports import FileState

_DIGEST = re.compile(r"[0-9a-f]{64}")
_BLOCK = 1024 * 1024


class FolderFiles:
    def __init__(self, folder: Callable[[], Path]) -> None:
        self._folder = folder

    def exists(self, digest: str) -> bool:
        return self._path(digest).is_file()

    def check(self, digest: str) -> FileState:
        try:
            with self._path(digest).open("rb") as stream:
                found = hashlib.file_digest(stream, "sha256").hexdigest()
        except FileNotFoundError:
            return FileState.MISSING
        return FileState.OK if found == digest else FileState.CHANGED

    def open(self, digest: str) -> BinaryIO:
        return self._path(digest).open("rb")

    def put(self, stream: BinaryIO, kind: str) -> str:
        """A file appears under its digest only when all of it is on the disk."""
        folder = self._folder()
        folder.mkdir(parents=True, exist_ok=True)
        number, name = tempfile.mkstemp(prefix="part-", dir=folder)
        part = Path(name)
        try:
            digest = hashlib.sha256()
            with os.fdopen(number, "wb") as target:
                while block := stream.read(_BLOCK):
                    digest.update(block)
                    target.write(block)
                target.flush()
                os.fsync(target.fileno())
            path = self._path(digest.hexdigest())
            path.parent.mkdir(exist_ok=True)
            part.replace(path)
            return digest.hexdigest()
        finally:
            part.unlink(missing_ok=True)

    def _path(self, digest: str) -> Path:
        if not _DIGEST.fullmatch(digest):
            raise ValueError("a file is named by its SHA-256 digest")
        return self._folder() / digest[:2] / digest
