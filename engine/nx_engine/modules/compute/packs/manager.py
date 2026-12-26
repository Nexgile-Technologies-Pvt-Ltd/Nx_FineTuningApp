"""What a user can do with packs: see them, install, update, repair and remove them.

An installation runs in the background, one for each kind. `status` says how far it is.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from nx_engine.contracts.compute import (
    ComputeError,
    InstalledPack,
    OperatingSystem,
    PackError,
    PackKind,
    PackMissingError,
    PackProgress,
    PackState,
    PackStatus,
    PackVersion,
    ProbeReport,
)
from nx_engine.contracts.security import (
    AuditResult,
    EgressPurpose,
    EgressRefusedError,
    Security,
    SecurityError,
)
from nx_engine.core.ids import new_id
from nx_engine.modules.compute.memory import text
from nx_engine.modules.compute.packs.bundle import read_bundle, write_bundle
from nx_engine.modules.compute.packs.files import free_space
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.manifest import SignedManifest, architecture
from nx_engine.modules.compute.packs.progress import CancelledError, Work
from nx_engine.modules.compute.packs.store import NAMES, PackStore

CHECK_AGAIN_AFTER = 30.0
"""Seconds until `status` looks at the files again. A pack has tens of thousands of them."""


@dataclass(slots=True)
class _Task:
    """One installation or repair in the background."""

    id: str = field(default_factory=new_id)
    progress: PackProgress = field(default_factory=lambda: PackProgress(step="Starting"))
    stop: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None

    def work(self) -> Work:
        def report(step: str, done: int, total: int) -> None:
            self.progress = PackProgress(step=step, done_bytes=done, total_bytes=total)

        return Work(report=report, is_cancelled=self.stop.is_set)


@dataclass(frozen=True, slots=True)
class _Ending:
    """Why the last task of this kind did not finish."""

    reason: str
    next_step: str


class PackBusyError(PackError):
    code = "compute.pack_busy"
    next_step = "Wait until it has ended, or cancel it."


class Packs:
    def __init__(
        self,
        store: PackStore,
        lists: PackLists,
        probe: Callable[[], ProbeReport],
        security: Callable[[], Security],
        *,
        used_by: Callable[[PackKind, str], Sequence[str]] = lambda kind, version: (),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """`used_by` names the runs that still need a version."""
        self.store = store
        self._lists = lists
        self._probe = probe
        self._security = security
        self._used_by = used_by
        self._clock = clock
        self._lock = threading.Lock()
        self._tasks: dict[PackKind, _Task] = {}
        self._endings: dict[PackKind, _Ending] = {}
        self._damaged: dict[tuple[PackKind, str], tuple[float, int]] = {}

    # --- what there is ---

    def all(self) -> list[PackStatus]:
        return [self.status(kind) for kind in PackKind]

    def status(self, kind: PackKind) -> PackStatus:
        versions = self._versions(kind)
        offered = self._offered(kind)
        state, reason, next_step = self._state(kind, versions, offered)
        on_disk = sum(version.bytes for version in versions)
        missing = None
        if offered and offered.manifest.version not in [v.version for v in versions]:
            missing = self.store.downloads.missing_bytes(offered.manifest.parts)
        status = PackStatus(
            kind=kind,
            name=NAMES[kind],
            state=state,
            installed_versions=tuple(version.version for version in versions),
            newest_version=offered.manifest.version if offered else None,
            download_bytes=missing,
            installed_bytes=on_disk or (offered.manifest.installed_size if offered else None),
            versions=tuple(versions),
            hosts=hosts_of(offered) if offered else (),
            licences=_licences(offered) if offered else (),
            reason=reason,
            next_step=next_step,
        )
        task = self._tasks.get(kind)
        if task is None:
            return status
        return replace(
            status,
            state=PackState.INSTALLING,
            progress=task.progress,
            job_id=task.id,
            reason=None,
            next_step=None,
        )

    def _state(
        self, kind: PackKind, versions: Sequence[PackVersion], offered: SignedManifest | None
    ) -> tuple[PackState, str | None, str | None]:
        ending = self._endings.get(kind)
        reason, next_step = (ending.reason, ending.next_step) if ending else (None, None)
        damaged = [version for version in versions if version.damaged_files]
        if damaged:
            count, version = damaged[-1].damaged_files, damaged[-1].version
            return (
                PackState.DAMAGED,
                f"{count} files of version {version} are missing or changed. "
                "An antivirus program may have removed them.",
                "Choose Repair. It loads only these files again.",
            )
        if versions:
            return PackState.READY, reason, next_step
        if offered is None:
            if ending is None:
                reason, next_step = self._why_not(kind)
            return PackState.NOT_AVAILABLE, reason, next_step
        if ending is None:
            try:
                self.store.check_before(offered.manifest)
            except PackError as error:
                return PackState.NOT_INSTALLED, error.detail, error.next_step
        return PackState.NOT_INSTALLED, reason, next_step

    def _why_not(self, kind: PackKind) -> tuple[str, str]:
        machine = self._probe().machine
        name = {"windows": "Windows", "macos": "macOS", "linux": "Linux"}.get(machine.os, "this")
        system = f"{name} on {architecture(machine) or 'this processor'}"
        if kind is PackKind.TRAINER_MLX:
            return "This pack is only for Macs with Apple Silicon.", "Use a GPU server."
        if kind is PackKind.TRAINER:
            if machine.os is OperatingSystem.MACOS:
                return "Macs do not work with NVIDIA GPUs.", "Use the pack for Apple Silicon."
            return f"There is no training software for {system}.", "Use a GPU server."
        if kind is PackKind.GPU_SERVER:
            return (
                "This pack is only for Linux with an NVIDIA GPU.",
                "You do not need it here. The pack “Model server” runs models on this computer.",
            )
        return (
            f"This version of the app has no pack of this kind for {system}.",
            "Update the app, or install the pack from a file.",
        )

    def _versions(self, kind: PackKind) -> list[PackVersion]:
        found = []
        for version in self.store.versions(kind):
            try:
                size = self.store.size(kind, version)
            except PackError:
                size = 0
            found.append(
                PackVersion(
                    version=version,
                    bytes=size,
                    damaged_files=self._damage(kind, version),
                    used_by=tuple(self._used_by(kind, version)),
                )
            )
        return found

    def _damage(self, kind: PackKind, version: str) -> int:
        at, count = self._damaged.get((kind, version), (float("-inf"), 0))
        if self._clock() - at < CHECK_AGAIN_AFTER:
            return count
        try:
            self.store.manifest(kind, version)
            count = len(self.store.damaged_files(kind, version))
        except PackError:
            count = 1  # The list of files itself is damaged, or not signed by us.
        self._damaged[kind, version] = (self._clock(), count)
        return count

    def _offered(self, kind: PackKind) -> SignedManifest | None:
        return self._lists.for_computer(kind, self._probe().machine)

    def require(self, kind: PackKind, version: str | None = None) -> InstalledPack:
        if kind in self._tasks and version not in self.store.versions(kind):
            raise PackMissingError(
                f"The add-on pack “{NAMES[kind]}” is being installed.",
                next_step="Wait until the installation has ended.",
            )
        return self.store.require(kind, version)

    # --- changes ---

    def install(self, kind: PackKind, *, from_file: Path | None = None) -> PackStatus:
        """Install the newest version, or the one in a file. What can be known before the
        download is checked here, so that the answer comes at once."""
        if from_file is not None:
            if not from_file.is_file():
                raise PackError(
                    f"The file “{from_file.name}” cannot be found.",
                    next_step="Check that the drive is connected, or choose another file.",
                )

            def install(work: Work) -> str:
                with self.store.alone():
                    signed = read_bundle(from_file, self.store.downloads, self._lists.keys, work)
                    if signed.manifest.kind is not kind:
                        raise PackError(
                            f"This file holds the pack “{NAMES[signed.manifest.kind]}”.",
                            next_step=f"Choose a file with the pack “{NAMES[kind]}”.",
                        )
                    return self.store.install(signed, work).version

            return self._start(kind, "installed", {"source": "file"}, install)

        offered = self._offered(kind)
        if offered is None:
            reason, next_step = self._why_not(kind)
            raise PackError(reason, next_step=next_step)
        self.store.check_before(offered.manifest)
        allow_hosts(self._security(), offered)
        details = {"source": "network", "version": offered.manifest.version}
        return self._start(
            kind, "installed", details, lambda work: self.store.install(offered, work).version
        )

    def save(self, kind: PackKind, target: Path) -> PackStatus:
        """Load the newest version and write it into one file, for a computer without
        internet. The other computer checks it as if it had loaded it itself."""
        offered = self._offered(kind)
        if offered is None:
            reason, next_step = self._why_not(kind)
            raise PackError(reason, next_step=next_step)
        if not target.parent.is_dir():
            raise PackError(
                f"The folder “{target.parent.name}” cannot be found.",
                next_step="Check that the drive is connected, or choose another folder.",
            )
        size = offered.manifest.download_size
        for folder, needed in (
            (self.store.folder, self.store.downloads.missing_bytes(offered.manifest.parts)),
            (target.parent, size),
        ):
            free = free_space(folder)
            if free < needed:
                raise PackError(
                    f"There is not enough space on the disk. {text(needed)} is needed, and "
                    f"{text(free)} is free.",
                    next_step=f"Free at least {text(needed - free)}, then try again.",
                )
        allow_hosts(self._security(), offered)

        def write(work: Work) -> str:
            with self.store.alone():
                write_bundle(offered, self.store.downloads, target, work)
            return offered.manifest.version

        return self._start(kind, "saved", {"version": offered.manifest.version}, write)

    def repair(self, kind: PackKind, version: str) -> PackStatus:
        if version not in self.store.versions(kind):
            raise PackMissingError(f"{NAMES[kind]} {version} is not installed.")
        allow_hosts(self._security(), self.store.manifest(kind, version))
        return self._start(
            kind,
            "repaired",
            {"version": version},
            lambda work: self.store.repair(kind, version, work).version,
        )

    def cancel(self, kind: PackKind) -> PackStatus:
        """Stop the installation. What was loaded and checked is kept for the next time."""
        task = self._tasks.get(kind)
        if task:
            task.stop.set()
        return self.status(kind)

    def remove(self, kind: PackKind, version: str) -> PackStatus:
        if kind in self._tasks:
            raise PackBusyError(f"The add-on pack “{NAMES[kind]}” is being installed.")
        audit = self._security().audit
        users = self._used_by(kind, version)
        if not users:
            audit.record("compute.pack_removed", "pack", kind.value, {"version": version})
        self.store.remove(kind, version, in_use=users)
        self._damaged.pop((kind, version), None)
        self._endings.pop(kind, None)
        return self.status(kind)

    def close(self, seconds: float = 5.0) -> None:
        """Stop what is being installed, before the engine ends."""
        tasks = list(self._tasks.values())
        for task in tasks:
            task.stop.set()
        until = time.monotonic() + seconds
        for task in tasks:
            if task.thread:
                task.thread.join(max(until - time.monotonic(), 0.0))

    def wait(self, kind: PackKind, seconds: float | None = None) -> PackStatus:
        """Wait for the end of an installation. For tests and scripts."""
        task = self._tasks.get(kind)
        if task and task.thread:
            task.thread.join(seconds)
        return self.status(kind)

    def _start(
        self,
        kind: PackKind,
        verb: str,
        details: Mapping[str, str],
        action: Callable[[Work], str],
    ) -> PackStatus:
        """Do it in the background. `action` returns the version."""
        task = _Task()
        audit = self._security().audit

        def record(result: AuditResult, **more: str) -> None:
            audit.record(
                f"compute.pack_{verb}", "pack", kind.value, {**details, **more}, result=result
            )

        def run() -> None:
            try:
                version = action(task.work())
                self._endings.pop(kind, None)
                record(AuditResult.SUCCEEDED, version=version)
            except CancelledError:
                self._endings[kind] = _Ending(
                    "The installation was cancelled.", "Install it again. What was loaded is kept."
                )
                record(AuditResult.CANCELLED)
            except (ComputeError, SecurityError) as error:
                self._endings[kind] = _Ending(error.detail, error.next_step)
                record(AuditResult.FAILED, code=error.code)
            except Exception as error:
                # The type is enough for support. The words could hold a path with a name.
                self._endings[kind] = _Ending(
                    f"The installation ended with an error that the app does not know "
                    f"({type(error).__name__}).",
                    "Try again. If it happens again, send the diagnostics file to support.",
                )
                record(AuditResult.FAILED, code=type(error).__name__)
            finally:
                for version in self.store.versions(kind):
                    self._damaged.pop((kind, version), None)
                with self._lock:
                    del self._tasks[kind]

        with self._lock:
            if kind in self._tasks:
                raise PackBusyError(f"The add-on pack “{NAMES[kind]}” is being installed already.")
            record(AuditResult.STARTED)
            self._endings.pop(kind, None)
            task.thread = threading.Thread(target=run, name=f"pack-{kind.value}", daemon=True)
            self._tasks[kind] = task
        task.thread.start()
        return self.status(kind)


def allow_hosts(security: Security, signed: SignedManifest) -> None:
    """The user saw these addresses and pressed the button, so they are allowed now.
    A rule of the company still wins: then this raises the refusal."""
    for host in hosts_of(signed):
        try:
            # "*.hf.co" stands for all names there.
            address = host.replace("*", "files", 1)
            security.egress.check(f"https://{address}/", EgressPurpose.PACK_DOWNLOAD)
        except EgressRefusedError as refusal:
            if not refusal.can_be_allowed:
                raise
            security.egress.allow(host, 443, EgressPurpose.PACK_DOWNLOAD, note="Add-on packs")


def hosts_of(signed: SignedManifest) -> tuple[str, ...]:
    parts = signed.manifest.parts
    return tuple(
        sorted({host for p in parts for host in (urlsplit(p.url).hostname or "", *p.passes_on_to)})
    )


def _licences(signed: SignedManifest) -> tuple[str, ...]:
    names = {part.licence for part in signed.manifest.parts}
    return tuple(sorted(names, key=lambda name: ("proprietary" not in name.lower(), name)))
