"""The training software for the pods. It is loaded once, to the disk of this app, and each run
gets a copy from there. So the pods need no way outside."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path

from nx_engine.contracts.compute import ComputeError, PackError, PackMissingError
from nx_engine.contracts.security import EgressPurpose, Security, SecurityError
from nx_engine.modules.compute.memory import text
from nx_engine.modules.compute.packs.bundle import read_bundle
from nx_engine.modules.compute.packs.download import Downloader
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.manager import allow_hosts, hosts_of
from nx_engine.modules.compute.packs.manifest import SignedManifest
from nx_engine.modules.compute.packs.progress import Work

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class Stock:
    """What of it is here."""

    version: str
    size_bytes: int
    missing_bytes: int
    hosts: Sequence[str]
    """Where the rest comes from. Empty when the installation has it in a file."""
    step: str | None = None
    """What it does now, while it loads."""
    problem: str | None = None
    """Why the last try failed."""
    next_step: str | None = None


class Supply:
    """For all threads. Several runs can wait for the same software."""

    def __init__(
        self,
        security: Callable[[], Security],
        loader: Downloader,
        lists: PackLists,
        from_file: Path | None,
    ) -> None:
        self.loader = loader
        self._security = security
        self._lists = lists
        self._from_file = from_file
        self._lock = threading.Lock()
        self._work: threading.Thread | None = None
        self._words = ""
        self._error: ComputeError | None = None
        self._last_error: ComputeError | None = None
        """The same, for the screen. It stays until the next try."""
        self._closing = threading.Event()

    def close(self) -> None:
        self._closing.set()

    def stock(self, signed: SignedManifest) -> Stock:
        missing = self.loader.missing_bytes(signed.manifest.parts)
        with self._lock:
            is_loading = self._work is not None and self._work.is_alive()
            error = self._last_error if missing and not is_loading else None
            return Stock(
                version=signed.manifest.version,
                size_bytes=signed.manifest.download_size,
                missing_bytes=missing,
                hosts=() if self._from_file else hosts_of(signed),
                step=self._words if is_loading else None,
                problem=error.detail if error else None,
                next_step=error.next_step if error else None,
            )

    def require(self, signed: SignedManifest) -> None:
        """Before a run goes into the queue. What it can load by itself later may be missing."""
        if self._from_file or not self.loader.missing_bytes(signed.manifest.parts):
            return
        allowed = {
            rule.host
            for rule in self._security().egress.rules()
            if rule.purpose is EgressPurpose.PACK_DOWNLOAD and rule.port == 443
        }
        if not all(_is_in(host, allowed) for host in hosts_of(signed)):
            raise PackMissingError(
                "The cluster has no training software yet.",
                next_step="Ask an admin of this server to load it: open Compute, choose "
                "Cluster, then “Allow and load”.",
            )

    def load(self, signed: SignedManifest) -> None:
        """An admin saw the addresses and pressed the button. Goes on in the background."""
        if not self._from_file:
            try:
                allow_hosts(self._security(), signed)
            except SecurityError as refusal:
                raise PackError(refusal.detail, next_step=refusal.next_step) from None
        if self.loader.missing_bytes(signed.manifest.parts):
            self._begin(signed)

    def bring(self, signed: SignedManifest) -> Iterator[str]:
        """Until all of it is here. Says about once a second how far it is."""
        while self.loader.missing_bytes(signed.manifest.parts) and not self._closing.is_set():
            with self._lock:
                error, self._error = self._error, None
            if error is not None:
                raise error
            work = self._begin(signed)
            yield self._words
            work.join(1.0)

    def _begin(self, signed: SignedManifest) -> threading.Thread:
        with self._lock:
            if self._work is None or not self._work.is_alive():
                self._words = "Loading the training software"
                self._error = self._last_error = None
                self._work = threading.Thread(
                    target=self._load, args=(signed,), name="cluster-software", daemon=True
                )
                self._work.start()
            return self._work

    def _load(self, signed: SignedManifest) -> None:
        def report(words: str, done: int, total: int) -> None:
            self._words = f"Loading the training software: {text(done)} of {text(total)}"

        try:
            work = Work(report, self._closing.is_set)
            if self._from_file:
                self._read(self._from_file, signed, work)
            self.loader.fetch(signed.manifest.parts, work)
        except (ComputeError, SecurityError) as error:
            self._error = ComputeError(error.detail, next_step=error.next_step)
        except Exception:
            if not self._closing.is_set():
                log.exception("The training software for the cluster could not be loaded")
                self._error = ComputeError("The training software could not be loaded.")
        self._last_error = self._error

    def _read(self, file: Path, signed: SignedManifest, work: Work) -> None:
        found = read_bundle(file, self.loader, self._lists.keys, work).manifest
        wanted = signed.manifest
        if (found.kind, found.version) != (wanted.kind, wanted.version):
            raise PackError(
                f"The file with the training software has version {found.version}, and this app "
                f"needs version {wanted.version}.",
                next_step="Ask the administrator of this server for the right file. The setting "
                "`cluster.software` names it.",
            )


def _is_in(host: str, allowed: set[str]) -> bool:
    return host in allowed or any(
        rule.startswith("*.") and host.endswith(rule[1:]) for rule in allowed
    )
