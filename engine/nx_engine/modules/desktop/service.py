"""What `desktop` does."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from nx_engine.contracts.compute import Compute
from nx_engine.contracts.desktop import (
    BackupCopy,
    BackupNotReadyError,
    Desktop,
    RunAtWork,
    UpdateFile,
)
from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.contracts.training import RunNotFoundError, StepEvent, Training
from nx_engine.core import host, registry
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.modules.desktop.managed import from_environment
from nx_engine.modules.desktop.servers.service import TeamServersService
from nx_engine.modules.desktop.updates import open_file


def create() -> Desktop:
    """Return the implementation of this module's contract. The registry calls this once."""
    return DesktopService()


def can_back_up() -> bool:
    """Whether `core` and `security` have what makes the copy and the key for it.

    Asked for on #1 (`Host.back_up`) and #20 (`Security.key_for_backup`). Backups switch themselves on
    when both are there. Then this function and its route go away.
    """
    return hasattr(host.Host, "back_up") and hasattr(Security, "key_for_backup")


def _how_far(training: Training, run_id: str) -> RunAtWork:
    try:
        events = training.events(run_id)
    except RunNotFoundError:  # A run of `compute` alone.
        return RunAtWork(run_id=run_id)
    step = next((event for event in reversed(events) if isinstance(event, StepEvent)), None)
    return RunAtWork(
        run_id=run_id,
        step=step.step if step else None,
        total_steps=step.total_steps if step else None,
        seconds=events[-1].elapsed_s if events else None,
        seconds_left=step.time_left_s if step else None,
    )


class DesktopService:
    def __init__(self) -> None:
        self.managed = from_environment()
        self.servers = TeamServersService(self.managed)

    def open_update_file(self, address: str, name: str, start: int = 0) -> UpdateFile:
        client = registry.get(Security).egress.client(EgressPurpose.APP_UPDATE)
        return open_file(client, address, name, start)

    def copy_for_backup(self) -> BackupCopy:
        if not can_back_up():
            raise BackupNotReadyError
        # Not checked by mypy until both functions are there.
        current: Any = host.current()
        security: Any = registry.get(Security)
        workspace = host.workspace()
        # Before the copy, so that the backup tells about itself, and never one without an entry.
        security.audit.record("desktop.backup_started", "workspace", workspace.id)
        copy, key = current.back_up(), security.key_for_backup()
        return BackupCopy(
            folder=workspace.folder,
            name=workspace.name,
            created_at=workspace.created_at,
            database=copy.file,
            made_at=copy.made_at,
            recovery_key=key.recovery_key,
            key_file=key.key_file,
            own_key_file=key.own_key_file,
        )

    def training_at_work(self) -> tuple[RunAtWork, ...]:
        try:
            compute, training = registry.get(Compute), registry.get(Training)
        except ModuleNotAvailableError:
            return ()
        found = (compute.run_at_work(target.id) for target in compute.targets())
        return tuple(_how_far(training, run.id) for run in found if run is not None)

    def pause_waiting_run(self, run_id: str) -> None:
        registry.get(Compute).pause(run_id)

    def note_restored(self, made_at: datetime, app_version: str) -> None:
        details = {"backup_made_at": made_at.isoformat(), "app_version": app_version}
        registry.get(Security).audit.record(
            "desktop.backup_restored", "workspace", host.workspace().id, details
        )
