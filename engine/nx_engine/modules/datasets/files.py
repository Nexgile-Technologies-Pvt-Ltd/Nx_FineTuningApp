"""Keep exported files in the workspace folder, named by their digest.

`core.artifacts` (E01.5) will take over. Its calls have the same names, so this file then goes.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import BinaryIO

from nx_engine.core import db
from nx_engine.core.errors import NotFoundError
from nx_engine.core.ids import new_id


class WorkspaceFiles:
    @staticmethod
    def _folder() -> Path:
        folder = db.current().path.parent / "artifacts" / "datasets"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def put(self, stream: BinaryIO, kind: str) -> str:
        digest = hashlib.sha256()
        folder = self._folder()
        temporary = folder / f"{new_id()}.part"
        try:
            with temporary.open("wb") as file:
                while block := stream.read(1024 * 1024):
                    digest.update(block)
                    file.write(block)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(folder / digest.hexdigest())
        finally:
            temporary.unlink(missing_ok=True)
        return digest.hexdigest()

    def open(self, digest: str) -> BinaryIO:
        path = self._folder() / digest
        if len(digest) != 64 or not digest.isalnum() or not path.is_file():
            raise NotFoundError(
                "This exported file is not there any more.",
                next_step="Export the dataset again.",
                code="datasets.export_not_found",
            )
        return path.open("rb")
