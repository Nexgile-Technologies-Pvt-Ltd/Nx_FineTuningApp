"""Stand-in for `desktop`. There is never an update, and a backup holds nothing real."""

from __future__ import annotations

import tempfile
from datetime import UTC, datetime
from pathlib import Path

from nx_engine.contracts.desktop import BackupCopy, RunAtWork, UpdateFile, UpdateServerAwayError
from nx_engine.contracts.security import Secret


class FakeDesktop:
    """Plays a computer without a network."""

    restored: tuple[datetime, str] | None = None

    def open_update_file(self, address: str, name: str, start: int = 0) -> UpdateFile:
        raise UpdateServerAwayError(address)

    def copy_for_backup(self) -> BackupCopy:
        folder = Path(tempfile.mkdtemp(prefix="nx-"))
        database = folder / "copy.db"
        database.write_bytes(b"MADE-UP DATABASE")
        now = datetime.now(UTC)
        return BackupCopy(
            folder=folder,
            name="Made-up workspace",
            created_at=now,
            database=database,
            made_at=now,
            recovery_key=Secret("MADE-UP-RECOVERY-KEY"),
            key_file="{}",
            own_key_file="{}",
        )

    def training_at_work(self) -> tuple[RunAtWork, ...]:
        return ()

    def pause_waiting_run(self, run_id: str) -> None: ...

    def note_restored(self, made_at: datetime, app_version: str) -> None:
        self.restored = (made_at, app_version)
