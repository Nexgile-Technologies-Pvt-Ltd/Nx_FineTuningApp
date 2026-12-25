"""Where the files of a model come from: Hugging Face, a private address, or a folder."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from http import HTTPStatus
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

import httpx

from nx_engine.modules.catalogue.weights.choice import SourceFile
from nx_engine.modules.catalogue.weights.problems import (
    AccessNeededError,
    AddressError,
    ModelFilesError,
)

HUGGING_FACE = "https://huggingface.co"
PIECE = 1024 * 1024
TIMEOUT = httpx.Timeout(60.0, connect=20.0)
MOST_SMALL = 50 * 1024 * 1024
"""The largest file that is read into memory while the app looks at a model (proposed)."""

SMALL_TRIES = 4
_REPOSITORY = re.compile(r"[A-Za-z0-9][\w.-]*(/[A-Za-z0-9][\w.-]*)?")
_REVISION = re.compile(r"[A-Za-z0-9][\w./-]{0,199}")
_COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_RESET = re.compile(r";t=(\d+)")

type Client = Callable[[], AbstractContextManager[httpx.Client]]
"""Gives `security.egress.client(EgressPurpose.MODEL_DOWNLOAD)`."""


class BusyError(AddressError):
    """Too many requests, or the server has a problem of its own. It may work later."""

    def __init__(self, detail: str, wait: float | None = None) -> None:
        super().__init__(detail, next_step="Try again later. What was loaded is kept.")
        self.wait = wait
        """Seconds that the server asks for."""


@dataclass(frozen=True, slots=True)
class Stream:
    begins_at: int
    """0 when the server cannot continue in the middle of a file."""

    pieces: Iterator[bytes]


class Source(Protocol):
    """One fixed state of a model at its source."""

    @property
    def files(self) -> Sequence[SourceFile]: ...

    @property
    def link(self) -> str:
        """In front of a file name it gives the place where a person can read that file."""
        ...

    def small(self, name: str) -> bytes:
        """The content of a small file."""
        ...

    def open(self, name: str, start: int = 0) -> AbstractContextManager[Stream]: ...


# --- Hugging Face, and servers that speak like it ---------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Hub:
    """A server with the interface of Hugging Face: its API for models and `/resolve/` for files."""

    url: str
    client: Client
    token: Callable[[], str | None] = lambda: None
    wait: Callable[[float], None] = time.sleep

    @property
    def name(self) -> str:
        return httpx.URL(self.url).host

    def snapshot(self, repository: str, revision: str | None = None) -> Snapshot:
        """The files of a repository at one commit. Without a revision it is the newest one."""
        check_names(repository, revision)
        path = f"/api/models/{repository}"
        if revision:
            path += f"/revision/{quote(revision, safe='')}"
        found = self._json(f"{path}?blobs=true", repository)
        commit = str(found.get("sha") or "")
        if not _COMMIT.fullmatch(commit):
            raise AddressError(f"{self.name} does not say which version of {repository} it has.")
        card = found.get("cardData")
        return Snapshot(
            hub=self,
            repository=repository,
            commit=commit,
            files=tuple(_source_file(item) for item in found.get("siblings") or ()),
            card=card if isinstance(card, dict) else {},
            owner=str(found.get("author") or repository.split("/")[0]),
        )

    def newest(self, repository: str) -> str:
        """The commit that the publisher shows now."""
        return self.snapshot(repository).commit

    def _json(self, path: str, repository: str) -> dict[str, Any]:
        def ask() -> dict[str, Any]:
            with self.client() as http:
                answer = http.get(f"{self.url}{path}", headers=self.headers(), timeout=TIMEOUT)
                self.check(answer, repository)
                found = answer.json()
            if not isinstance(found, dict):
                raise ValueError
            return found

        try:
            return self.patiently(ask)
        except ValueError:
            raise AddressError(
                f"{self.name} did not answer like Hugging Face does.",
                next_step="Check the address. It has to end where “/api/models/” begins.",
            ) from None

    def headers(self) -> dict[str, str]:
        """`httpx` leaves the token out when a redirect leads to another host."""
        token = self.token()
        return {
            "Accept-Encoding": "identity",
            **({"Authorization": f"Bearer {token}"} if token else {}),
        }

    def patiently[T](self, action: Callable[[], T]) -> T:
        """For small requests: try again when the line breaks or the server is busy."""
        for attempt in range(1, SMALL_TRIES + 1):
            pause = 2.0 ** (attempt - 1)
            try:
                return action()
            except BusyError as error:
                if attempt == SMALL_TRIES or (error.wait or 0) > 60:
                    raise
                pause = max(error.wait or 0, pause)
            except httpx.TransportError as error:
                if attempt == SMALL_TRIES or has_bad_certificate(error):
                    raise address_error(f"{self.name}: {in_words(error)}.", error) from error
            self.wait(pause)
        raise AssertionError("the last try either returns or raises")

    def check(self, answer: httpx.Response, repository: str) -> None:
        """Turn a refusal into words. The text of the server is not shown."""
        status = answer.status_code
        if answer.is_success:
            return
        code = answer.headers.get("x-error-code", "")
        if status in (401, 403):
            raise self._access(repository, gated=code == "GatedRepo")
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            raise BusyError(f"{self.name} limits how much may be loaded now.", _pause(answer))
        if status >= 500 or status == HTTPStatus.REQUEST_TIMEOUT:
            raise BusyError(f"{self.name} has a problem of its own (answer {status}).")
        if status in (404, 410):
            raise AddressError(
                f"{self.name} has no model “{repository}”, or not in this version.",
                next_step="Check the spelling, with the name of the owner in front: owner/model.",
            )
        raise AddressError(f"{self.name} did not give the model (answer {status}).")

    def _access(self, repository: str, *, gated: bool) -> AccessNeededError:
        has_token = self.token() is not None
        if self.url != HUGGING_FACE:
            return AccessNeededError(
                f"{self.name} refused the token."
                if has_token
                else f"{self.name} asks for a token.",
                next_step="Create a token there that may read this model, then enter it at the address.",
            )
        page = f"{HUGGING_FACE}/{repository}"
        if gated:
            detail = (
                "Your account does not have access to this model yet."
                if has_token
                else "The publisher asks everybody to accept the terms of this model first."
            )
        else:
            detail = (
                f"“{repository}” does not exist on Hugging Face, or your token may not read it."
                if has_token
                else f"“{repository}” does not exist on Hugging Face, or it is not public."
            )
        steps = [f"Open {page}, sign in and accept the terms."] if gated else []
        if not has_token:
            steps.append(f"Create a token of the type “Read” at {HUGGING_FACE}/settings/tokens.")
            steps.append("Enter the token here. The app keeps it in the secret store.")
        elif gated:
            steps.append("Some publishers check each request, which can take days. Then try again.")
        else:
            steps.append("Check the spelling, and which models your token may read.")
        return AccessNeededError(
            detail, next_step=" ".join(f"{n}. {step}" for n, step in enumerate(steps, 1))
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Snapshot:
    """A repository at one commit. The commit names the content, so it cannot change."""

    hub: Hub
    repository: str
    commit: str
    files: Sequence[SourceFile]
    card: Mapping[str, Any] = field(default_factory=dict)
    owner: str = ""

    @property
    def link(self) -> str:
        return f"{self.hub.url}/{self.repository}/blob/{self.commit}/"

    def small(self, name: str) -> bytes:
        def read() -> bytes:
            with self.open(name) as stream:
                found = bytearray()
                for piece in stream.pieces:
                    found += piece
                    if len(found) > MOST_SMALL:
                        raise ModelFilesError(f"“{name}” is too large.")
                return bytes(found)

        return self.hub.patiently(read)

    @contextmanager
    def open(self, name: str, start: int = 0) -> Iterator[Stream]:
        headers = self.hub.headers()
        if start:
            headers["Range"] = f"bytes={start}-"
        with (
            self.hub.client() as http,
            http.stream(
                "GET", self._address(name), headers=headers, timeout=TIMEOUT, follow_redirects=True
            ) as answer,
        ):
            if answer.status_code == HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE:
                yield Stream(0, iter(()))
                return
            self.hub.check(answer, self.repository)
            begins = start if answer.status_code == HTTPStatus.PARTIAL_CONTENT else 0
            yield Stream(begins, answer.iter_bytes())

    def described(self, name: str) -> SourceFile:
        """Ask for the size and the digest of one file. Some mirrors leave them out of the list."""

        def ask() -> SourceFile:
            with self.hub.client() as http:
                answer = http.head(self._address(name), headers=self.hub.headers(), timeout=TIMEOUT)
                if not answer.is_redirect:
                    self.hub.check(answer, self.repository)
                size = answer.headers.get("x-linked-size")
                if size is None and not answer.is_redirect:
                    size = answer.headers.get("content-length")
                tag = answer.headers.get("x-linked-etag", "").removeprefix("W/").strip('"')
            return SourceFile(
                name=name,
                size=int(size) if size and size.isdigit() else None,
                sha256=tag if _SHA256.fullmatch(tag) else None,
            )

        return self.hub.patiently(ask)

    def _address(self, name: str) -> str:
        return f"{self.hub.url}/{self.repository}/resolve/{self.commit}/{quote(name)}"


def check_names(repository: str, revision: str | None) -> None:
    if not _REPOSITORY.fullmatch(repository) or ".." in repository or len(repository) > 200:
        raise AddressError(
            "This is not the name of a model.",
            next_step="Enter the owner and the model, for example “ibm-granite/granite-4.2-3b”.",
        )
    if revision and (not _REVISION.fullmatch(revision) or ".." in revision):
        raise AddressError(
            "This is not a version of a model.",
            next_step="Enter a commit, a tag or a branch, or leave the field empty.",
        )


def _source_file(item: Mapping[str, Any]) -> SourceFile:
    large = item.get("lfs") if isinstance(item.get("lfs"), dict) else None
    size = item.get("size")
    sha256 = str((large or {}).get("sha256") or "")
    git_id = str(item.get("blobId") or "")
    return SourceFile(
        name=str(item.get("rfilename") or ""),
        size=size if type(size) is int else None,
        sha256=sha256 if _SHA256.fullmatch(sha256) else None,
        # For a large file, Git keeps only a pointer, and this would be the ID of that.
        git_id=git_id if large is None and _COMMIT.fullmatch(git_id) else None,
    )


def _pause(answer: httpx.Response) -> float | None:
    """How long a busy server asks us to wait."""
    after = answer.headers.get("retry-after", "")
    if after.isdigit():
        return float(after)
    reset = _RESET.search(answer.headers.get("ratelimit", ""))
    return float(reset[1]) if reset else None


def has_bad_certificate(error: httpx.TransportError) -> bool:
    """Waiting does not help then."""
    return isinstance(error, httpx.ConnectError) and "CERTIFICATE" in str(error).upper()


def address_error(detail: str, error: httpx.TransportError) -> AddressError:
    if has_bad_certificate(error):
        return AddressError(
            detail,
            next_step="Ask your IT team for the certificate of your company, and add it under "
            "Security. Then try again.",
        )
    return AddressError(detail)


def in_words(error: httpx.TransportError) -> str:
    if isinstance(error, httpx.TimeoutException):
        return "it did not answer in time"
    if isinstance(error, httpx.ConnectError):
        if has_bad_certificate(error):
            return "its certificate is not trusted on this computer"
        return "it cannot be reached"
    return "the connection broke off"


# --- a folder --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class Folder:
    """Files that the user brought to this computer."""

    path: Path
    files: Sequence[SourceFile]

    @classmethod
    def at(cls, path: Path) -> Folder:
        if not path.is_absolute():
            raise AddressError(
                "This is not a complete path.",
                next_step="Enter the path from its beginning, for example C:\\Models\\my-model.",
            )
        try:
            files = [*_files_in(path, "")]
            for inner in sorted(path.iterdir()):
                if inner.is_dir() and not inner.name.startswith("."):
                    files += _files_in(inner, f"{inner.name}/")
        except (FileNotFoundError, NotADirectoryError):
            raise AddressError(
                "There is no folder with this path.", next_step="Check the path, then try again."
            ) from None
        except OSError as error:
            raise AddressError(
                f"The folder cannot be read ({error.strerror or 'unknown reason'}).",
                next_step="Check that the app may read it, then try again.",
            ) from error
        return cls(path=path, files=tuple(files))

    @property
    def link(self) -> str:
        return ""

    def small(self, name: str) -> bytes:
        path = self.path / name
        if path.stat().st_size > MOST_SMALL:
            raise ModelFilesError(f"“{name}” is too large.")
        return path.read_bytes()

    @contextmanager
    def open(self, name: str, start: int = 0) -> Iterator[Stream]:
        with (self.path / name).open("rb") as file:
            file.seek(start)
            yield Stream(start, iter(lambda: file.read(PIECE), b""))


def _files_in(folder: Path, before: str) -> list[SourceFile]:
    return [
        SourceFile(name=before + path.name, size=path.stat().st_size)
        for path in sorted(folder.iterdir())
        if path.is_file()
    ]


def with_sizes(source: Source, names: Sequence[str]) -> list[SourceFile]:
    """The files with these names. A size that the list leaves out is asked for."""
    known = {file.name: file for file in source.files}
    found = []
    for name in names:
        file = known[name]
        if isinstance(source, Snapshot) and (
            file.size is None or (file.sha256 is None and file.git_id is None)
        ):
            asked = source.described(name)
            file = replace(file, size=file.size or asked.size, sha256=file.sha256 or asked.sha256)
        found.append(file)
    return found
