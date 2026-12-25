"""The training software on a server: the same signed packs as on this computer.

This computer loads and checks the parts and sends them, because many servers have no
internet (#135). The server unpacks them. Each step looks at what is there already, so an
installation goes on after a break.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from nx_engine.contracts.compute import (
    Machine,
    PackError,
    PackKind,
    PackMissingError,
    TargetUnreachableError,
)
from nx_engine.modules.compute.memory import text
from nx_engine.modules.compute.packs.download import Downloader
from nx_engine.modules.compute.packs.files import free_space
from nx_engine.modules.compute.packs.lists import PackLists
from nx_engine.modules.compute.packs.manifest import Manifest, SignedManifest
from nx_engine.modules.compute.packs.progress import Work
from nx_engine.modules.compute.packs.store import INSTALLED, NAMES, newest_last
from nx_engine.modules.compute.packs.unpack import rules_for
from nx_engine.modules.compute.servers.link import Copy, Link, Upload
from nx_engine.modules.compute.servers.ssh import HostKeyError, SignInError

KIND = PackKind.TRAINER
"""The only pack that a server needs for runs."""
PLACE = f"packs/{KIND.value}"
ARRIVED = "packs/arrived"
SPARE_BYTES = 1024**3
RETRY_SECONDS = 600.0
"""How long an installation waits for a server that does not answer (proposed)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ServerPack:
    """One version of the training software on a server."""

    version: str
    bytes: int
    files: int
    damaged_files: int = 0


@dataclass(slots=True)
class Unpacked:
    """What this installation has unpacked so far."""

    files: dict[str, int] = field(default_factory=dict)
    parts: set[str] = field(default_factory=set)


def installed(link: Link) -> list[ServerPack]:
    """The versions on the server, the newest last."""
    found = []
    for version in newest_last(link.ask("folders", path=PLACE)[0]["names"]):
        state = _state(link, version)
        if state:
            found.append(
                ServerPack(
                    version=version,
                    bytes=state["size"],
                    files=state["files"],
                    damaged_files=state["damaged"],
                )
            )
    return found


def python(link: Link, name: str, version: str) -> str:
    """The Python of this version. Raises PackMissingError and PackError."""
    state = _state(link, version)
    if state is None:
        raise PackMissingError(
            f"The training software {version} is not installed on {name}.",
            next_step="Open Compute, choose the server, and install the training software. Then "
            "resume the run.",
        )
    if state["damaged"]:
        raise PackError(
            f"{state['damaged']} files of the training software on {name} are missing or changed.",
            next_step="Open Compute, choose the server, and install the training software again. "
            "Then resume the run.",
        )
    return f"{PLACE}/{version}/{state['programs']['python']}"


def _state(link: Link, version: str) -> dict[str, Any] | None:
    if version.endswith(".new"):
        return None
    found = link.ask("installed", path=f"{PLACE}/{version}", list_name=INSTALLED)[0]
    return found if found["found"] else None


def remove(link: Link, version: str) -> None:
    # Without its list a pack does not count as installed, whatever happens after this step.
    link.remove(f"{PLACE}/{version}/{INSTALLED}")
    link.remove(f"{PLACE}/{version}")


def sending(link: Link, manifest: Manifest, downloads: Downloader) -> Iterator[int]:
    """Sends the parts that are not there yet, and says about once a second how many bytes
    have arrived."""
    there = link.files(ARRIVED)
    copy = Upload(
        [
            Copy(here=downloads.place(part), there=f"{ARRIVED}/{part.sha256}", size=part.size)
            for part in manifest.parts
            if there.get(part.sha256) != part.size
        ]
    )
    before = manifest.download_size - copy.total
    while not copy.step(link, 1.0):
        yield before + copy.done


def unpacking(link: Link, manifest: Manifest, unpacked: Unpacked) -> Iterator[int]:
    """Unpacks one part after the other, and says before each one how many bytes are done."""
    target = f"{PLACE}/{manifest.version}"
    if not unpacked.parts:
        remove(link, manifest.version)
        link.remove(f"{target}.new")
    for part in manifest.parts:
        yield sum(p.size for p in manifest.parts if p.sha256 in unpacked.parts)
        if part.sha256 in unpacked.parts:
            continue
        answer = link.ask(
            "unpack",
            path=f"{ARRIVED}/{part.sha256}",
            sha256=part.sha256,
            to=f"{target}.new",
            rules=rules_for(manifest, part)._asdict(),
        )[0]
        unpacked.files.update(answer["files"])
        unpacked.parts.add(part.sha256)
    missing = [name for name, path in manifest.programs.items() if path not in unpacked.files]
    if missing:
        raise PackError(f"The pack does not contain its program “{missing[0]}”.")
    content = {"programs": dict(manifest.programs), "files": unpacked.files}
    if _state(link, manifest.version) is None:
        link.write(f"{target}.new/{INSTALLED}", json.dumps(content).encode())
        link.ask("rename", path=f"{target}.new", to=target)
    link.remove(ARRIVED)


class Installation:
    """Brings one pack to one server."""

    def __init__(
        self,
        signed: SignedManifest,
        downloads: Downloader,
        open_link: Callable[[], Link],
        *,
        name: str,
        wait: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._manifest = signed.manifest
        self._downloads = downloads
        self._open = open_link
        self._name = name
        self._wait = wait
        self._clock = clock
        self._unpacked = Unpacked()
        self._was_there = False

    def run(self, work: Work) -> str:
        """Returns the version."""
        self._there(work, self._check)
        self._downloads.fetch(self._manifest.parts, work)
        self._there(work, self._send)
        self._there(work, self._unpack)
        self._downloads.forget(self._manifest.parts)
        return self._manifest.version

    def _there(self, work: Work, step: Callable[[Link, Work], None]) -> None:
        """One step on the server, again and again while the connection breaks."""
        lost_at: float | None = None
        while True:
            work.go_on()
            try:
                with self._open() as link:
                    self._was_there, lost_at = True, None
                    return step(link, work)
            except (HostKeyError, SignInError):
                raise
            except TargetUnreachableError:
                if not self._was_there:
                    raise
                now = self._clock()
                lost_at = lost_at if lost_at is not None else now
                if now - lost_at > RETRY_SECONDS:
                    raise
                work.report(f"The connection to {self._name} was lost. Trying again", 0, 0)
                self._wait(5.0)

    def _check(self, link: Link, work: Work) -> None:
        manifest = self._manifest
        here = self._downloads.missing_bytes(manifest.parts)
        if free_space(self._downloads.folder) < here + SPARE_BYTES:
            raise PackError(
                f"There is not enough space on this computer. {text(here + SPARE_BYTES)} is needed "
                "until the software has been sent.",
                next_step="Free some space, then try again.",
            )
        arrived = sum(link.files(ARRIVED).values())
        needed = manifest.download_size - arrived + manifest.installed_size + SPARE_BYTES
        free = link.ask("disk")[0]["free"]
        if free < needed:
            raise PackError(
                f"There is not enough space on {self._name}. {text(needed)} is needed, and "
                f"{text(free)} is free.",
                next_step="Free some space on the server, then try again.",
            )

    def _send(self, link: Link, work: Work) -> None:
        for done in sending(link, self._manifest, self._downloads):
            work.go_on()
            work.report(f"Sending to {self._name}", done, self._manifest.download_size)

    def _unpack(self, link: Link, work: Work) -> None:
        for done in unpacking(link, self._manifest, self._unpacked):
            work.go_on()
            work.report(f"Unpacking on {self._name}", done, self._manifest.download_size)


def offered(lists: PackLists, machine: Machine) -> SignedManifest:
    """The training software for this server. Raises PackError."""
    found = lists.for_computer(KIND, machine)
    if found is None:
        raise PackError(
            f"This app has no “{NAMES[KIND]}” for this server ({machine.architecture}).",
            next_step="Use a server with a 64-bit Intel or AMD processor, or update the app.",
        )
    needs_gpu = found.manifest.gpu is not None
    if needs_gpu and not any(gpu.can_train for gpu in machine.gpus):
        problem = next((gpu for gpu in machine.gpus if gpu.problem), None)
        raise PackError(
            (problem and problem.problem) or "This server has no NVIDIA GPU that can train.",
            next_step=(problem and problem.next_step) or "Choose another server.",
        )
    return found
