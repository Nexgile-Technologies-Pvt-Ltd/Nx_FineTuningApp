"""One open connection to a server or to a pod: requests to `helper.py`, and files in both
directions.

A transfer that was cut off goes on where it stopped, also after a restart of the app: the
unfinished file stays on its side, and both sides compare the digest of what is there.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import os
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from types import TracebackType
from typing import IO, Any, Protocol, Self

from nx_engine.contracts.compute import ComputeError, TargetUnreachableError
from nx_engine.contracts.security import OpenConnection
from nx_engine.modules.compute.memory import text
from nx_engine.modules.compute.packs import archives
from nx_engine.modules.compute.packs.files import is_disk_full, native
from nx_engine.modules.compute.servers.ssh import Ssh, Way, explain

HELPER = Path(__file__).with_name("helper.py")
ARCHIVES = Path(archives.__file__)
"""The helper needs its code to unpack the parts of a pack."""
READY = b"nx-helper-ready"
"""The first line of the helper. It is not imported, because it needs Linux."""
PIECE = 1 << 20
AT_ONCE = 8
"""Pieces that are on the way before the first answer has to be back. Without this, each
piece would wait for the length of the line."""
MOST_GREETING = 64 * 1024
_START = "import sys;exec(compile(sys.stdin.buffer.read({size}),'nx','exec'))"
"""Fits in double quotes of every shell."""


class NoPythonError(ComputeError):
    code = "compute.server_without_python"
    next_step = "Install Python 3 on the server, for example with “sudo apt install python3”."


class NotLinuxError(ComputeError):
    code = "compute.server_not_linux"
    next_step = "Choose a server with Linux. Runs on GPU servers need it."


class ServerDiskFullError(ComputeError):
    code = "compute.server_disk_full"
    next_step = "Free some space on the server, then resume the run."


class RefusedError(ComputeError):
    """The helper did not do it. `reason` is its word for why."""

    code = "compute.server_refused"

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


class Line(Protocol):
    """What requests and answers go through: a running `ssh`, or a connection of a pod."""

    requests: IO[bytes]
    answers: IO[bytes]

    def why(self) -> str:
        """What is known about the end of the line."""
        ...

    def close(self) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class Hello:
    """What the server says first."""

    root: str
    """The folder of the app there."""
    boot: str
    user: str
    system: str
    architecture: str
    python: str
    cores: int | None = None


@dataclass(slots=True)
class _Due:
    """An answer that the server still owes."""

    answer: tuple[dict[str, Any], bytes] | None = None


def helper_code() -> bytes:
    """All that runs at the other end."""
    return ARCHIVES.read_bytes() + b"\n" + HELPER.read_bytes()


class Link:
    """Not for several threads at once: each user of a server opens one."""

    def __init__(
        self,
        line: Line,
        connection: OpenConnection,
        explain: Callable[[str], TargetUnreachableError],
    ) -> None:
        self._line = line
        self._connection = connection
        self._explain = explain
        self._open = True
        self._due: deque[_Due] = deque()
        self.hello = Hello(root="", boot="", user="", system="", architecture="", python="")

    @classmethod
    def open(cls, ssh: Ssh, way: Way, folder: str) -> Link:
        """Raises TargetUnreachableError, NoPythonError and EgressRefusedError."""
        code = helper_code()
        start = _START.format(size=len(code))
        shell, connection = ssh.open(way, f'python3 -u -c "{start}"')
        return cls.over(shell, connection, lambda said: explain(said, way), code, folder)

    @classmethod
    def over(
        cls,
        line: Line,
        connection: OpenConnection,
        explain: Callable[[str], TargetUnreachableError],
        first: bytes,
        folder: str,
    ) -> Link:
        """`first` ends with the code of the helper. A Python at the other end waits for it."""
        link = cls(line, connection, explain)
        try:
            link._send(first)
            link._wait_for_greeting()
            link.hello = Hello(**link.ask("hello", folder=folder)[0])
        except BaseException:
            link.close()
            raise
        return link

    def _wait_for_greeting(self) -> None:
        """Some servers print something at each sign-in, also without a terminal."""
        seen = 0
        with contextlib.suppress(OSError):
            while line := self._line.answers.readline(MOST_GREETING):
                if line.strip() == READY:
                    return
                seen += len(line)
                if seen > MOST_GREETING:
                    break
        said = self._line.why()
        if "nx-helper: this is" in said or "is not recognized" in said:
            raise NotLinuxError("This server does not run Linux.")
        if "python3" in said and "not found" in said:
            raise NoPythonError("The server has no Python 3, which the app needs there.")
        if "SyntaxError" in said:
            raise NoPythonError(
                "The Python of the server is too old.",
                next_step="Install Python 3.6 or later on the server.",
            )
        raise self._lost(said)

    # --- requests ---

    def ask(self, do: str, data: bytes = b"", **values: Any) -> tuple[dict[str, Any], bytes]:
        """Raises TargetUnreachableError when the connection is lost, and RefusedError."""
        return self._wait(self._request(do, data, values))

    def many(self, requests: Iterator[tuple[str, bytes, dict[str, Any]]]) -> Iterator[bytes]:
        """The answers in the same order, with several requests on the way."""
        waiting: deque[_Due] = deque()
        for do, data, values in requests:
            waiting.append(self._request(do, data, values))
            if len(waiting) == AT_ONCE:
                yield self._wait(waiting.popleft())[1]
        while waiting:
            yield self._wait(waiting.popleft())[1]

    def _wait(self, wanted: _Due) -> tuple[dict[str, Any], bytes]:
        """The server answers in order. Answers for others that come first are kept."""
        while wanted.answer is None:
            self._due.popleft().answer = self._answer()
        answer, data = wanted.answer
        if "refused" in answer:
            if answer.get("errno") in (errno.ENOSPC, errno.EDQUOT):
                raise ServerDiskFullError("The disk of the server is full.")
            raise RefusedError(answer["refused"], f"The server refused: {answer['detail'][:200]}.")
        return answer, data

    def _request(self, do: str, data: bytes, values: dict[str, Any]) -> _Due:
        head = json.dumps({"do": do, "bytes": len(data), **values}).encode()
        self._send(head + b"\n" + data)
        due = _Due()
        self._due.append(due)
        return due

    def _send(self, data: bytes) -> None:
        try:
            self._line.requests.write(data)
            self._line.requests.flush()
        except (OSError, ValueError):
            raise self._lost(self._line.why()) from None
        self._connection.count(sent=len(data))

    def _answer(self) -> tuple[dict[str, Any], bytes]:
        try:
            line = self._line.answers.readline()
            answer = json.loads(line) if line.endswith(b"\n") else {}
            size = answer.pop("bytes", 0)
            data = self._line.answers.read(size) if size else b""
        except OSError:
            raise self._lost(self._line.why()) from None
        if not line.endswith(b"\n") or len(data) != size:
            raise self._lost(self._line.why())
        self._connection.count(received=len(line) + size)
        return answer, data

    def _lost(self, said: str) -> TargetUnreachableError:
        self._open = False
        return self._explain(said)

    @property
    def is_open(self) -> bool:
        return self._open

    def close(self) -> None:
        self._open = False
        self._line.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()

    # --- shorter names for what is needed often ---

    def write(self, path: str, data: bytes) -> None:
        self.ask("write", data, path=path)

    def files(self, path: str) -> dict[str, int]:
        """Every file below a folder with its size."""
        return dict(self.ask("list", path=path)[0]["files"])

    def remove(self, path: str) -> dict[str, int]:
        """Returns the files that are left, which should be none."""
        return dict(self.ask("remove", path=path)[0]["files"])


# --- files -----------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Copy:
    """One file with its two places."""

    here: Path
    there: str
    size: int
    executable: bool = False


class Transfer:
    """Copies files in small steps, so that the caller can look at other things meanwhile.

    `step` works for about `seconds` and says whether all is done. When the connection is
    lost it raises, and `step` with a new link goes on where it was."""

    def __init__(self, files: Sequence[Copy]) -> None:
        self._waiting = deque(files)
        self.total = sum(file.size for file in files)
        self.done = 0
        self._now: Iterator[int] | None = None
        self._link: Link | None = None

    @property
    def words(self) -> str:
        return f"{text(self.done)} of {text(self.total)}"

    def step(self, link: Link, seconds: float) -> bool:
        if link is not self._link:
            self._link, self._now = link, None
        until = time.monotonic() + seconds
        while self._waiting:
            file = self._waiting[0]
            before = self.total - sum(one.size for one in self._waiting)
            if self._now is None:
                self._now = self._copy(link, file)
            for arrived in self._now:
                self.done = before + arrived
                if time.monotonic() > until:
                    return False
            self._now = None
            self._waiting.popleft()
            self.done = before + file.size
        return True

    def run(
        self, link: Link, report: Callable[[int, int], None] = lambda done, total: None
    ) -> None:
        """All of it, with a report about once a second."""
        while not self.step(link, 1.0):
            report(self.done, self.total)
        report(self.total, self.total)

    def _copy(self, link: Link, file: Copy) -> Iterator[int]:
        """Yields how much of the file has arrived."""
        raise NotImplementedError


class Upload(Transfer):
    def _copy(self, link: Link, file: Copy) -> Iterator[int]:
        digest = hashlib.sha256()
        with open(native(file.here), "rb") as source:
            before = link.ask("part", path=file.there)[0]
            at = before["size"]
            if at:
                for block in _blocks(source, at):
                    digest.update(block)
                if digest.hexdigest() != before["sha256"]:
                    at, digest = 0, hashlib.sha256()
                source.seek(at)
            place = at

            def pieces() -> Iterator[tuple[str, bytes, dict[str, Any]]]:
                nonlocal place
                while piece := source.read(PIECE):
                    digest.update(piece)
                    yield "put", piece, {"path": file.there, "at": place}
                    place += len(piece)

            for _ in link.many(pieces()):
                at = min(at + PIECE, place)
                yield at
        try:
            link.ask(
                "finish",
                path=file.there,
                size=place,
                sha256=digest.hexdigest(),
                executable=file.executable,
            )
        except RefusedError as refusal:
            raise TransferError(file.here.name) from refusal
        yield place


class Download(Transfer):
    def _copy(self, link: Link, file: Copy) -> Iterator[int]:
        if _is_same(link, file):  # From the last time, such as a checkpoint after a pause.
            yield file.size
            return
        part = file.here.with_name(file.here.name + ".part")
        digest = hashlib.sha256()
        at = 0
        try:
            os.makedirs(native(part.parent), exist_ok=True)
            with open(native(part), "ab+") as target:
                target.seek(0)
                for block in _blocks(target, file.size):
                    digest.update(block)
                    at += len(block)
                target.truncate(at)
                target.seek(at)

                def pieces() -> Iterator[tuple[str, bytes, dict[str, Any]]]:
                    for place in range(at, file.size, PIECE):
                        count = min(PIECE, file.size - place)
                        yield "get", b"", {"path": file.there, "at": place, "count": count}

                arrived = at
                for piece in link.many(pieces()):
                    digest.update(piece)
                    target.write(piece)
                    arrived += len(piece)
                    yield arrived
            wanted = link.ask("digest", path=file.there)[0]["sha256"]
            if digest.hexdigest() != wanted:
                os.remove(native(part))
                raise TransferError(file.here.name)
            os.replace(native(part), native(file.here))
        except OSError as error:
            if is_disk_full(error):
                raise ComputeError(
                    f"The disk of this computer is full. {text(file.size - at)} more is needed.",
                    next_step="Free some space, then resume the run. What was copied is kept.",
                ) from None
            raise ComputeError(
                f"“{file.here.name}” cannot be written ({error.strerror or 'unknown reason'})."
            ) from None
        yield file.size


class TransferError(ComputeError):
    code = "compute.transfer_changed"
    next_step = "Try again. If it happens again, check the disks of both computers."

    def __init__(self, name: str) -> None:
        super().__init__(f"“{name}” arrived with other content than it was sent with.")


def _is_same(link: Link, file: Copy) -> bool:
    if not file.here.is_file() or file.here.stat().st_size != file.size:
        return False
    with open(native(file.here), "rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    return bool(link.ask("digest", path=file.there)[0]["sha256"] == digest)


def _blocks(file: Any, size: int) -> Iterator[bytes]:
    """The first `size` bytes."""
    while size > 0 and (block := file.read(min(PIECE, size))):
        size -= len(block)
        yield block


def files_below(folder: Path, to: str) -> list[Copy]:
    """Every file of a folder, for a folder on the server."""
    found = []
    for place in sorted(folder.rglob("*")):
        if place.is_file():
            there = str(PurePosixPath(to) / place.relative_to(folder).as_posix())
            found.append(Copy(here=place, there=there, size=place.stat().st_size))
    return found
