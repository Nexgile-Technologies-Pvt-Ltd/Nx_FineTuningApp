"""What all places have in common."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Protocol

from nx_engine.contracts.serving import NotTrustedError, ServingError

ADAPTER = "nx-adapter"
"""The folder of the adapter, inside the folder of its base model."""
BLOCK = 1 << 20

type Cancelled = Callable[[], bool]
type Sent = Callable[[int], None]
"""Called with the bytes that have arrived there since the last call."""


class PlaceError(ServingError):
    """Something at the other place did not work."""

    code = "serving.place"
    next_step = "Try again. If it happens again, show this message to the administrator there."
    code_there: str | None = None
    """What the place itself calls this error."""


class PlaceNotFoundError(ServingError):
    code = "serving.place_not_found"
    status = 404
    next_step = "Go back to the list of places and choose one that is there."


class PlaceRightsError(PlaceError):
    """The account lacks a permission, and the text names it."""

    code = "serving.place_rights"

    def __init__(
        self, detail: str, *, permission: str | None = None, next_step: str | None = None
    ) -> None:
        super().__init__(detail, next_step=next_step)
        self.permission = permission


class PlaceUnreachableError(PlaceError):
    """Nobody answers there now. Trying again can help."""

    code = "serving.place_unreachable"
    next_step = "Check your connection and the address of the place, then try again."


class RefusedThereError(PlaceError):
    """The place itself does not take this model."""

    code = "serving.place_refused"


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    """One thing that speaks against sending a version to a place."""

    text: str
    next_step: str
    link: str | None = None
    """The rule in the documentation of the place."""
    stops: bool = True
    """False: a person has to know it, and can go on."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PackageFile:
    name: str
    """Such as "config.json", or "nx-adapter/adapter_config.json"."""
    sha256: str
    size: int
    open: Callable[[], BinaryIO] = field(repr=False)

    def blocks(self, size: int, is_cancelled: Cancelled) -> Iterator[bytes]:
        """The whole file, in blocks. After the last one it raises NotTrustedError when it is not
        the file that was checked. So a caller finishes a file only after the loop has ended."""
        digest = hashlib.sha256()
        with self.open() as stream:
            while not is_cancelled():
                parts, missing = [], size
                while missing and (part := stream.read(min(missing, BLOCK))):
                    parts.append(part)
                    missing -= len(part)
                if not parts:
                    if digest.hexdigest() != self.sha256:
                        raise NotTrustedError(
                            f"“{self.name}” is not the file that belongs to this version.",
                            next_step="Check the files of this version in the registry.",
                        )
                    return
                block = b"".join(parts)
                digest.update(block)
                yield block
        raise StoppedError


class StoppedError(Exception):
    """Somebody has cancelled the work."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Facts:
    """What decides whether a place takes a model."""

    architecture: str
    config: Mapping[str, Any]
    is_adapter: bool
    adapter_rank: int | None = None
    weights_bytes: int
    context_tokens: int | None = None
    tokenizer_class: str | None = None
    has_chat_template: bool = False
    written_with: str | None = None
    """The version of the library "transformers" that has written the files."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SentFile:
    """One file, as it lies there."""

    name: str
    sha256: str
    size: int
    mark: str | None = None
    """What the place itself says about the content. For a large file in Amazon S3 that is not
    its SHA-256, but one over the SHA-256 of its parts."""


def digest_of(files: Iterable[PackageFile | SentFile]) -> str:
    """One digest for the whole copy: the SHA-256 of the list "<sha256>  <name>", by name. The
    program `sha256sum` writes this list, so everybody can calculate it again."""
    lines = "".join(f"{it.sha256}  {it.name}\n" for it in sorted(files, key=lambda it: it.name))
    return hashlib.sha256(lines.encode()).hexdigest()


@dataclass(slots=True, eq=False)
class Copy:
    """One copy at a place, while somebody works on it."""

    id: str
    name: str
    """What it is called there."""
    version_id: str
    facts: Facts
    files: dict[str, SentFile] = field(default_factory=dict)
    """Those that have arrived."""
    things: dict[str, str] = field(default_factory=dict)
    """What was made there beside the files, such as an endpoint, with its name or address. A thing
    leaves this list when it is gone, so what is in here can still be removed."""
    notes: dict[str, str] = field(default_factory=dict)
    """What the app has to know about them later."""
    key: str = field(default="", repr=False)
    """For a model server that has no other way to know the app."""
    waits_for: str | None = None
    """What takes so long now, in words."""
    save: Callable[[], None] = lambda: None
    """Called after each change of `files`, `things` and `notes`, so that nothing there is
    forgotten when the app ends."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Question:
    """One request, in the form of OpenAI's interface."""

    operation: str
    """Such as "v1/completions"."""
    body: Mapping[str, Any]
    in_pieces: bool


class Answer(Protocol):
    @property
    def status(self) -> int: ...

    @property
    def kind(self) -> str:
        """Its content type."""
        ...

    def pieces(self) -> Iterator[bytes]: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class WholeAnswer:
    status: int
    data: bytes
    kind: str = "application/json"

    def pieces(self) -> Iterator[bytes]:
        yield self.data


class Target(Protocol):
    """One place that can be used now, with its account."""

    def missing_rights(self) -> Sequence[str]:
        """The permissions that the account lacks, as far as the place tells it before the work
        starts. Raises PlaceError when nobody answers, or when the account is not valid."""
        ...

    def send(
        self, copy: Copy, files: Sequence[PackageFile], sent: Sent, is_cancelled: Cancelled
    ) -> None:
        """Bring all files there. One that arrived before is not sent again."""
        ...

    def start(self, copy: Copy, is_cancelled: Cancelled) -> None:
        """Make a model that answers from the files, and wait for it."""
        ...

    def ask(self, copy: Copy, question: Question) -> AbstractContextManager[Answer]:
        """Raises PlaceError. Many threads can do this at the same time."""
        ...

    def differences(self, copy: Copy, is_cancelled: Cancelled) -> Sequence[str]:
        """What is not as the app has left it, each in a sentence. It compares the digests."""
        ...

    def remove(self, copy: Copy) -> Sequence[str]:
        """Everything that belongs to this copy. Returns what is left, each with the reason.
        `files` and `things` are empty when the app can do nothing more. It can be called again.
        Raises PlaceUnreachableError when nobody answers."""
        ...

    def close(self) -> None: ...
