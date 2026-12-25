"""Copies of the pages that the user has read on a team server, for the time without a network.

They are encrypted with the key of the workspace. They lie beside the database, so that they do not get into a
backup, and that signing out removes them as a whole.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import shutil
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from nx_engine.contracts.desktop import CopiesLeftError
from nx_engine.contracts.security import Security
from nx_engine.core import host, registry
from nx_engine.core.ids import new_id

FOLDER = "team-servers"
KEEP_FOR = 7 * 24 * 3600
"""(proposed) Seconds. After a week without the server, the user has to connect again. It also limits how long
somebody who has lost their access can go on reading without a network."""
MOST_BYTES = 100_000_000
"""(proposed) For each server. The oldest copies go first."""
MOST_IN_ONE = 2_000_000
"""(proposed) A page is smaller. Whatever is larger, such as a file, is no page."""
TIDY_EVERY = 50
"""Copies written between two looks at the size of the folder."""

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class Copy:
    made_at: datetime
    content_type: str
    content: bytes


class Copies:
    def __init__(self) -> None:
        self._written = 0
        self._lock = threading.Lock()

    @staticmethod
    def _folder(server_id: str) -> Path:
        return host.workspace().folder / FOLDER / server_id

    @staticmethod
    def _name(page: str) -> str:
        return hashlib.sha256(page.encode("utf-8", "surrogateescape")).hexdigest()

    def put(self, server_id: str, page: str, content_type: str, content: bytes) -> None:
        """Never raises: without a copy, the user only cannot read this page without a network."""
        folder, name = self._folder(server_id), self._name(page)
        head = json.dumps({"made_at": time.time(), "content_type": content_type}).encode()
        partial = folder / f"{name}.{new_id()}.part"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            with partial.open("wb") as file:
                writer = registry.get(Security).files.writer(file)
                writer.write(head + b"\n")
                writer.write(content)
                writer.finish(name)
            os.replace(partial, folder / name)
        except Exception as error:
            _log.warning("A copy of a server page was not saved (%s).", type(error).__name__)
            with contextlib.suppress(OSError):
                partial.unlink(missing_ok=True)
            return
        with self._lock:
            self._written += 1
            is_time = self._written % TIDY_EVERY == 1
        if is_time:
            self._tidy(folder)

    def get(self, server_id: str, page: str) -> Copy | None:
        name = self._name(page)
        try:
            with (self._folder(server_id) / name).open("rb") as file:
                content = registry.get(Security).files.reader(file, name).read()
            head, _, body = content.partition(b"\n")
            found = json.loads(head)
            made_at = float(found["made_at"])
        except FileNotFoundError:
            return None
        except Exception as error:
            _log.warning("A copy of a server page cannot be read (%s).", type(error).__name__)
            return None
        if not 0 <= time.time() - made_at + 60 <= KEEP_FOR:
            return None
        return Copy(
            made_at=datetime.fromtimestamp(made_at, UTC),
            content_type=str(found["content_type"]),
            content=body,
        )

    def drop(self, server_id: str, page: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            (self._folder(server_id) / self._name(page)).unlink()

    def clear(self, server_id: str) -> None:
        """Raises `CopiesLeftError` when something stays, because the user relies on it."""
        folder = self._folder(server_id)
        for wait in (0.1, 0.3, 1.0, None):
            try:
                shutil.rmtree(folder)
            except FileNotFoundError:
                return
            except OSError as error:  # Windows does not remove a file that somebody reads.
                if wait is None:
                    raise CopiesLeftError from error
                time.sleep(wait)

    def _tidy(self, folder: Path) -> None:
        try:
            found = [(it.stat(), it) for it in folder.iterdir() if it.is_file()]
            found.sort(key=lambda it: it[0].st_mtime, reverse=True)
            size, now = 0, time.time()
            for state, file in found:
                size += state.st_size
                if size > MOST_BYTES or now - state.st_mtime > KEEP_FOR:
                    file.unlink(missing_ok=True)
        except OSError as error:
            _log.warning("Old copies of server pages were not removed (%s).", type(error).__name__)
