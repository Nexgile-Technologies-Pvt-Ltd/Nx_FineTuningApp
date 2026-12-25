"""Downloads the parts of a pack. A download that breaks off goes on where it stopped.

The company's proxy and certificates come with the client, which belongs to
`security.egress`. A proxy that changes certificates can therefore be allowed, and it
still cannot change a file: each part has to match its digest from the signed list.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from pathlib import Path

import httpx

from nx_engine.contracts.compute import PackError, PackNotTrustedError
from nx_engine.modules.compute.memory import text
from nx_engine.modules.compute.packs.files import is_disk_full, native, sha256
from nx_engine.modules.compute.packs.manifest import Part
from nx_engine.modules.compute.packs.progress import NO_REPORT, Work

ClientFactory = Callable[[], AbstractContextManager[httpx.Client]]
"""Gives `security.egress.client(EgressPurpose.PACK_DOWNLOAD)`."""

TRIES = 5
CHUNK = 1024 * 1024
TIMEOUT = httpx.Timeout(30.0, connect=15.0)


class Downloader:
    """Keeps parts in `folder`, each under its digest. Unfinished ones end in `.partial`."""

    def __init__(self, folder: Path, client: ClientFactory, *, wait: Callable[[float], None]):
        self.folder = folder
        self._client = client
        self._wait = wait

    def place(self, part: Part) -> Path:
        return self.folder / part.sha256

    def missing_bytes(self, parts: Sequence[Part]) -> int:
        """What still has to be loaded."""
        total = 0
        for part in parts:
            if not self.place(part).exists():
                try:
                    total += part.size - self._partial(part).stat().st_size
                except FileNotFoundError:  # Not begun, or finished in this moment.
                    total += 0 if self.place(part).exists() else part.size
        return max(total, 0)

    def fetch(self, parts: Sequence[Part], work: Work = NO_REPORT) -> None:
        """Load and check all parts. Raises PackError or PackNotTrustedError."""
        self.folder.mkdir(parents=True, exist_ok=True)
        total = sum(part.size for part in parts)
        before = 0
        for part in parts:
            if not self.place(part).exists():
                self._fetch_one(part, before, total, work)
            before += part.size
            work.report("Downloading", before, total)

    def _partial(self, part: Part) -> Path:
        return self.folder / f"{part.sha256}.partial"

    def _fetch_one(self, part: Part, before: int, total: int, work: Work) -> None:
        partial = self._partial(part)
        reason = "the connection broke off"
        for attempt in range(TRIES):
            work.go_on()
            size = partial.stat().st_size if partial.exists() else 0
            if size > part.size:
                partial.unlink()
                size = 0
            try:
                if size < part.size:
                    self._stream(part, partial, size, before, total, work)
            except (httpx.TransportError, httpx.StreamError) as error:
                reason = _in_words(error)
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                if status < 500 and status not in (408, 416, 429):
                    raise PackError(
                        f"“{part.name}” is not at its address any more (answer {status}).",
                        next_step="Update the app to get a newer list, or install from a file.",
                    ) from None
                if status == 416:
                    partial.unlink(missing_ok=True)
                reason = f"the server answered {status}"
            except OSError as error:
                raise _disk_error(error, part.size - size) from None
            if partial.exists() and partial.stat().st_size == part.size:
                self._accept(part, partial)
                return
            self._wait(min(2.0**attempt, 20.0))
        raise PackError(
            f"The download of “{part.name}” stopped: {reason}.",
            next_step="Try again. It goes on where it stopped.",
        )

    def _stream(
        self, part: Part, partial: Path, size: int, before: int, total: int, work: Work
    ) -> None:
        headers = {"Accept-Encoding": "identity"}
        if size:
            headers["Range"] = f"bytes={size}-"
        with (
            self._client() as client,
            client.stream(
                "GET", part.url, headers=headers, timeout=TIMEOUT, follow_redirects=True
            ) as answer,
        ):
            answer.raise_for_status()
            if size and answer.status_code != httpx.codes.PARTIAL_CONTENT:
                size = 0  # This server always starts from the beginning.
            with open(native(partial), "ab" if size else "wb") as file:
                # Without a size, each piece is written when it arrives. A size would hold
                # back up to that much, and lose it when the line breaks.
                for chunk in answer.iter_raw():
                    file.write(chunk)
                    size += len(chunk)
                    if size > part.size:
                        break
                    work.report("Downloading", before + size, total)
                    work.go_on()

    def _accept(self, part: Part, partial: Path) -> None:
        if sha256(partial) != part.sha256:
            partial.unlink()
            raise PackNotTrustedError(
                f"“{part.name}” is not the file that the list names. It was deleted.",
                next_step=(
                    "Try again. If it happens again, a program or a server on the way changes "
                    "the file. Ask your IT team, or install from a file."
                ),
            )
        partial.replace(self.place(part))

    def add(self, part: Part, source: Callable[[int], bytes], work: Work = NO_REPORT) -> None:
        """Copy a part from a file instead of the network. The same check applies."""
        self.folder.mkdir(parents=True, exist_ok=True)
        partial = self._partial(part)
        digest = hashlib.sha256()
        size = 0
        try:
            with open(native(partial), "wb") as file:
                while chunk := source(CHUNK):
                    work.go_on()
                    size += len(chunk)
                    if size > part.size:
                        break
                    digest.update(chunk)
                    file.write(chunk)
        except OSError as error:
            partial.unlink(missing_ok=True)
            raise _disk_error(error, part.size) from None
        if size != part.size or digest.hexdigest() != part.sha256:
            partial.unlink(missing_ok=True)
            raise PackNotTrustedError(f"“{part.name}” in this file was changed.")
        partial.replace(self.place(part))

    def forget(self, parts: Sequence[Part]) -> None:
        for part in parts:
            self.place(part).unlink(missing_ok=True)
            self._partial(part).unlink(missing_ok=True)


def _in_words(error: Exception) -> str:
    if isinstance(error, httpx.ConnectTimeout | httpx.ReadTimeout):
        return "the server did not answer in time"
    if isinstance(error, httpx.ConnectError):
        return "the server cannot be reached"
    return "the connection broke off"


def _disk_error(error: OSError, needed: int) -> PackError:
    if is_disk_full(error):
        return PackError(
            f"The disk is full. About {text(needed)} more is needed.",
            next_step="Free some space, then try again. What was loaded is kept.",
        )
    return PackError(
        f"The pack cannot be written to the disk ({error.strerror or 'unknown reason'}).",
        next_step="Check that the app may write to its data folder, then try again.",
    )
