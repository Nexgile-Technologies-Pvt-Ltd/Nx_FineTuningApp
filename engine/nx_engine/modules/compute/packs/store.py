"""Keeps the packs of this computer: install, check, repair, update and remove.

    <packs folder>/
      downloads/                      parts that are loaded but not unpacked yet
      trainer/2026.12.1/              one version of one pack, complete and checked
        pack.json, pack.sig           the signed list
        installed.json                each file with its size and digest
        python/ ...                   the content
      trainer/2026.12.1.new/          being unpacked. Never used, removed at the next try

Everything is below one folder of the user. Nothing needs administrator rights, and
nothing outside this folder is changed, so removing the folder removes the pack.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from nx_engine.contracts.compute import (
    InstalledPack,
    PackError,
    PackKind,
    PackMissingError,
    PackNotTrustedError,
    ProbeReport,
)
from nx_engine.modules.compute.memory import text
from nx_engine.modules.compute.packs.download import ClientFactory, Downloader
from nx_engine.modules.compute.packs.files import (
    free_space,
    is_disk_full,
    native,
    patiently,
    remove_tree,
    sha256,
)
from nx_engine.modules.compute.packs.manifest import (
    Manifest,
    SignedManifest,
    TrustedKeys,
    architecture,
    open_manifest,
)
from nx_engine.modules.compute.packs.progress import NO_REPORT, CancelledError, Work
from nx_engine.modules.compute.packs.unpack import unpack

LIST, SIGNATURE, INSTALLED = "pack.json", "pack.sig", "installed.json"
NAMES = {
    PackKind.TRAINER: "Training on NVIDIA GPUs",
    PackKind.TRAINER_MLX: "Training on Apple Silicon",
    PackKind.MODEL_SERVER: "Model server",
    PackKind.GPU_SERVER: "Model server for GPU servers",
    PackKind.DOCUMENTS: "Document reader",
}


@dataclass(frozen=True, slots=True)
class FileRecord:
    size: int
    sha256: str
    changed_ns: int
    """The time of the last change. While it and the size stay, the digest stays too."""
    part: str
    """The digest of the part it came from, for "repair"."""


class PackStore:
    def __init__(
        self,
        folder: Path,
        client: ClientFactory,
        keys: TrustedKeys,
        *,
        probe: Callable[[], ProbeReport] | None = None,
        wait: Callable[[float], None] = time.sleep,
    ) -> None:
        self.folder = folder
        self.downloads = Downloader(folder / "downloads", client, wait=wait)
        self._keys = keys
        self._probe = probe
        self._lock = threading.RLock()

    @contextmanager
    def alone(self) -> Iterator[None]:
        """Packs share some of their parts, and an installation deletes its downloads when it ends. So whoever puts
        parts there and needs them afterwards does both in here."""
        with self._lock:
            yield

    # --- what is there ---

    def root(self, kind: PackKind, version: str) -> Path:
        return self.folder / kind.value / version

    def versions(self, kind: PackKind) -> list[str]:
        """The installed versions, the newest last."""
        place = self.folder / kind.value
        if not place.is_dir():
            return []
        found = [f for f in place.iterdir() if (f / INSTALLED).is_file()]
        found = [f for f in found if not f.name.endswith((".new", ".old"))]
        return newest_last(f.name for f in found)

    def manifest(self, kind: PackKind, version: str) -> SignedManifest:
        """The list of an installed version. Its signature is checked each time."""
        root = self.root(kind, version)
        try:
            raw, signature = (root / LIST).read_bytes(), (root / SIGNATURE).read_bytes()
        except OSError:
            raise PackMissingError(f"{NAMES[kind]} {version} is not installed.") from None
        signed = open_manifest(raw, signature, self._keys)
        if (signed.manifest.kind, signed.manifest.version) != (kind, version):
            raise PackNotTrustedError("This folder holds the list of another pack.")
        return signed

    def require(self, kind: PackKind, version: str | None = None) -> InstalledPack:
        """The pack, after a quick check of each file. Raises PackMissingError, or
        PackError when a file is missing or changed."""
        versions = self.versions(kind)
        if not versions or (version is not None and version not in versions):
            wanted = f" {version}" if version else ""
            raise PackMissingError(f"The add-on pack “{NAMES[kind]}”{wanted} is not installed.")
        version = version or versions[-1]
        manifest = self.manifest(kind, version).manifest
        damaged = self.damaged_files(kind, version)
        if damaged:
            raise PackError(
                f"{len(damaged)} files of the add-on pack “{NAMES[kind]}” are missing or "
                f"changed, for example “{damaged[0]}”.",
                next_step="Open Compute, choose Add-on packs, then Repair.",
            )
        root = self.root(kind, version)
        return InstalledPack(
            kind=kind,
            version=version,
            root=root,
            programs={name: root / path for name, path in manifest.programs.items()},
        )

    def damaged_files(self, kind: PackKind, version: str, *, thorough: bool = False) -> list[str]:
        """Files that are missing or changed. The quick check reads a file again only when
        its size or time differs. The thorough one reads them all."""
        root = self.root(kind, version)
        damaged = []
        for path, record in self._installed(kind, version).items():
            try:
                state = os.stat(native(root / path))
            except OSError:
                damaged.append(path)
                continue
            same = (state.st_size, state.st_mtime_ns) == (record.size, record.changed_ns)
            if (thorough or not same) and (
                state.st_size != record.size or sha256(root / path) != record.sha256
            ):
                damaged.append(path)
        return damaged

    def size(self, kind: PackKind, version: str) -> int:
        return sum(record.size for record in self._installed(kind, version).values())

    def _installed(self, kind: PackKind, version: str) -> dict[str, FileRecord]:
        try:
            data = json.loads((self.root(kind, version) / INSTALLED).read_bytes())
            return {path: FileRecord(*values) for path, values in data["files"].items()}
        except (OSError, ValueError, KeyError, TypeError):
            raise PackError(
                f"The list of files of “{NAMES[kind]}” is damaged.",
                next_step="Open Compute, choose Add-on packs, then remove the pack and install it.",
            ) from None

    # --- changes ---

    def check_before(self, manifest: Manifest) -> None:
        """Everything that can be known before the download. Raises PackError."""
        if self._probe is not None:
            _check_computer(manifest, self._probe())
        missing = self.downloads.missing_bytes(manifest.parts)
        needed = missing + manifest.installed_size
        free = free_space(self.folder)
        if free < needed:
            raise PackError(
                f"There is not enough space on the disk. {text(needed)} is needed, and "
                f"{text(free)} is free.",
                next_step=f"Free at least {text(needed - free)}, then try again.",
            )

    def install(self, signed: SignedManifest, work: Work = NO_REPORT) -> InstalledPack:
        """Load what is missing, check it, unpack it, and make it ready in one step.

        Another version of the same pack stays, because an old run may need it."""
        manifest = signed.manifest
        with self._lock:
            if manifest.version in self.versions(manifest.kind):
                if not self.damaged_files(manifest.kind, manifest.version):
                    return self.require(manifest.kind, manifest.version)
                return self.repair(manifest.kind, manifest.version, work)
            self.check_before(manifest)
            self.downloads.fetch(manifest.parts, work)
            target = self.root(manifest.kind, manifest.version)
            fresh = target.with_name(target.name + ".new")
            remove_tree(fresh)
            try:
                files = self._unpack_all(manifest, fresh, work)
                self._save(fresh, signed, files)
                patiently(lambda: os.replace(native(fresh), native(target)))
            except OSError as error:
                remove_tree(fresh)
                raise _write_error(error, manifest.installed_size) from None
            except (PackError, CancelledError):
                remove_tree(fresh)
                raise
            self.downloads.forget(manifest.parts)
            return self.require(manifest.kind, manifest.version)

    def _unpack_all(self, manifest: Manifest, root: Path, work: Work) -> dict[str, FileRecord]:
        files: dict[str, FileRecord] = {}
        done = 0
        for part in manifest.parts:
            work.go_on()
            for path in unpack(manifest, part, self.downloads.place(part), root):
                files[path] = _record(root / path, part.sha256)
            done += part.size
            work.report("Unpacking", done, manifest.download_size)
        for name, path in manifest.programs.items():
            if path not in files:
                raise PackError(f"The pack does not contain its program “{name}”.")
        return files

    def _save(self, root: Path, signed: SignedManifest, files: Mapping[str, FileRecord]) -> None:
        (root / LIST).write_bytes(signed.raw)
        (root / SIGNATURE).write_bytes(signed.signature)
        self._save_installed(root, files)

    @staticmethod
    def _save_installed(root: Path, files: Mapping[str, FileRecord]) -> None:
        data = {
            "files": {
                path: [record.size, record.sha256, record.changed_ns, record.part]
                for path, record in sorted(files.items())
            }
        }
        temporary = root / f"{INSTALLED}.new"
        temporary.write_text(json.dumps(data), encoding="utf-8")
        patiently(lambda: os.replace(temporary, root / INSTALLED))

    def repair(
        self, kind: PackKind, version: str, work: Work = NO_REPORT, *, thorough: bool = True
    ) -> InstalledPack:
        """Bring back files that are missing or changed, and only those."""
        with self._lock:
            manifest = self.manifest(kind, version).manifest
            files = self._installed(kind, version)
            damaged = set(self.damaged_files(kind, version, thorough=thorough))
            parts = [p for p in manifest.parts if any(files[d].part == p.sha256 for d in damaged)]
            root = self.root(kind, version)
            if parts:
                self.downloads.fetch(parts, work)
                try:
                    for part in parts:
                        mine = {d for d in damaged if files[d].part == part.sha256}
                        place = self.downloads.place(part)
                        for path in unpack(manifest, part, place, root, wanted=mine):
                            files[path] = _record(root / path, part.sha256)
                except OSError as error:
                    raise _write_error(error, manifest.installed_size) from None
                self._save_installed(root, files)
                self.downloads.forget(parts)
            return self.require(kind, version)

    def remove(self, kind: PackKind, version: str, *, in_use: Sequence[str] = ()) -> None:
        """Remove one version with every file. `in_use` names what still runs with it."""
        if in_use:
            raise PackError(
                f"The pack is in use by {', '.join(in_use)}.",
                next_step="Wait until this has ended, or stop it. Then remove the pack.",
            )
        with self._lock:
            target = self.root(kind, version)
            try:
                parts = self.manifest(kind, version).manifest.parts
            except PackError:
                parts = ()  # A damaged pack can be removed too.
            going = target.with_name(target.name + ".old")
            remove_tree(going)
            if target.exists():
                try:
                    # After this step the pack is gone for everybody, even if a file resists.
                    patiently(lambda: os.replace(native(target), native(going)))
                    remove_tree(going)
                except OSError as error:
                    raise PackError(
                        f"A file of the pack cannot be deleted ({error.strerror}).",
                        next_step="Close the program that uses it, then remove the pack again.",
                    ) from None
            self.downloads.forget(parts)
            self._remove_when_empty(target.parent, self.downloads.folder)

    def clean_up(self) -> None:
        """At the start of the engine: remove what an interrupted step left behind."""
        with self._lock:
            for kind in PackKind:
                place = self.folder / kind.value
                if place.is_dir():
                    for folder in place.iterdir():
                        if folder.name.endswith((".new", ".old")):
                            remove_tree(folder)
                    self._remove_when_empty(place)

    @staticmethod
    def _remove_when_empty(*folders: Path) -> None:
        for folder in folders:
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()


def newest_last(versions: Iterable[str]) -> list[str]:
    return sorted(versions, key=_order)


def _order(version: str) -> tuple[tuple[int, int | str], ...]:
    """2026.12.10 comes after 2026.12.9."""
    pieces = version.replace("-", ".").replace("+", ".").split(".")
    return tuple((1, int(p)) if p.isdigit() else (0, p) for p in pieces)


def _record(path: Path, part: str) -> FileRecord:
    state = os.stat(native(path))
    return FileRecord(state.st_size, sha256(path), state.st_mtime_ns, part)


def _write_error(error: OSError, needed: int) -> PackError:
    if is_disk_full(error):
        return PackError(
            f"The disk is full. The pack needs {text(needed)} after unpacking.",
            next_step="Free some space, then try again. What was loaded is kept.",
        )
    return PackError(f"The pack cannot be unpacked ({error.strerror or 'unknown reason'}).")


def _check_computer(manifest: Manifest, report: ProbeReport) -> None:
    machine = report.machine
    if (machine.os, architecture(machine)) != (
        manifest.platform.os,
        manifest.platform.architecture,
    ):
        raise PackError(
            f"This pack is for {manifest.platform.os.value} on "
            f"{manifest.platform.architecture}, and this computer is different.",
            next_step="Choose the pack for this computer.",
        )
    if manifest.gpu is None:
        return
    cards = [gpu for gpu in machine.gpus if gpu.vendor is manifest.gpu.vendor]
    if not cards:
        raise PackError(
            f"This pack needs a GPU from {manifest.gpu.vendor.value.upper()}, and none was found.",
            next_step="Check the computer again, or send your runs to a GPU server.",
        )
    needed = manifest.gpu.minimum_driver
    if needed is None or any(_major(gpu.driver_version) >= int(needed) for gpu in cards):
        return
    problem = next((gpu.problem for gpu in cards if gpu.problem), None)
    version = cards[0].driver_version or "unknown"
    raise PackError(
        f"This pack needs the driver {needed} or later. "
        + (problem or f"This computer has version {version}."),
        next_step=f"Install the NVIDIA driver {needed} or later, then try again. "
        "Nothing was downloaded.",
    )


def _major(driver: str | None) -> int:
    first = (driver or "").split(".")[0]
    return int(first) if first.isdigit() else 0
