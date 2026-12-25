"""What the stores of objects have in common: Amazon S3 and what speaks its language, Azure
Blob Storage and Google Cloud Storage.

Such a store has no folders. It has long names, and people put a ``/`` in them. The list comes
in pages, and there is no list of changes, so each sync lists every name. That costs one
question for a thousand files or more, and no file that has not changed is read again.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote, unquote
from xml.etree import ElementTree

import httpx

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.archives import is_system_name
from nx_engine.modules.sources.connectors.base import (
    Access,
    ConnectionProblemError,
    ItemChangedError,
    ItemProblemError,
    Place,
    PlaceKind,
    ReadStream,
    Scan,
    SourceItem,
)
from nx_engine.modules.sources.connectors.web import Body, Web
from nx_engine.modules.sources.problems import Problem, ProblemCode, no_permission

#: Hadoop and older tools mark a folder with an empty file of this name.
_FOLDER_MARK = "_$folder$"
_CONTROL = re.compile(r"[\x00-\x1f\x7f\ud800-\udfff\ufffe\uffff]")
#: So many files are opened to find out whether the app may read at all.
_TRIED_FILES = 3


@dataclass(frozen=True, slots=True)
class StoredObject:
    """One line of the list."""

    key: str
    size: int | None
    version: str | None
    """As ``_only`` wants it."""
    modified_at: datetime | None = None
    created_at: datetime | None = None
    is_folder: bool = False
    problem: Problem | None = None

    @property
    def is_marker(self) -> bool:
        """It only looks like a folder, and holds nothing."""
        return self.is_folder or (not self.size and self.key.endswith(("/", _FOLDER_MARK)))


@dataclass(frozen=True, slots=True)
class ListPage:
    objects: Sequence[StoredObject]
    folders: Sequence[str]
    """What the names have in common up to the next ``/``. Only when it was asked for."""
    following: str | None
    """Give it back to get the next page. ``None`` on the last one."""


class ObjectStore(ABC):
    """Lists and reads one bucket or container, or the names in it that start the same."""

    #: How people call the store in a sentence.
    service: str
    place_kind: PlaceKind

    def __init__(self, access: Access, web: Web, *, place: str, prefix: str) -> None:
        self._access = access
        self._web = web
        self._place = place
        self._prefix = prefix
        self._cut_off: set[str] = set()

    # What each store does in its own way

    @abstractmethod
    def _page(
        self,
        place: str,
        prefix: str,
        after: str | None,
        *,
        by_folder: bool = False,
        limit: int | None = None,
    ) -> ListPage: ...

    @abstractmethod
    def _address(self, key: str) -> str: ...

    def _only(self, key: str, version: str) -> tuple[str, dict[str, str]]:
        """The address and the headers that ask for one version, and get the status 412 when
        there is another one meanwhile."""
        return self._address(key), {"If-Match": version}

    @abstractmethod
    def _all_places(self) -> list[Place]:
        """Every bucket or container, if the app may know them."""

    @abstractmethod
    def _problem_of(self, response: httpx.Response, key: str) -> Problem:
        """Why the store did not give out one file."""

    @abstractmethod
    def _place_settings(self, place: str, prefix: str) -> dict[str, str]: ...

    # The connector

    def check(self) -> None:
        """Lists the first page, and opens a few files of it. Somebody can have the right to
        list and not the right to read, and it is better to hear that once than for each file."""
        first = [
            item for item in self._page(*self._chosen(), None).objects if _is_worth_opening(item)
        ]
        tried = {0, len(first) // 2, len(first) - 1} if first else set[int]()
        refused: list[Problem] = []
        for number in sorted(tried)[:_TRIED_FILES]:
            item = first[number]
            one_byte = {"Range": "bytes=0-0"}
            with self._web.stream(self._address(item.key), headers=one_byte) as response:
                if response.is_success:
                    return
                response.read()
                refused.append(self._problem_of(response, item.key))
        if refused and all(found.code is ProblemCode.NO_PERMISSION for found in refused):
            more = refused[0].message if refused[0].message != no_permission().message else ""
            raise ConnectionProblemError(
                f"The app may list the files in “{self._place}”, but not read them. {more}".strip(),
                refused[0].next_step,
                code="not_allowed",
            )

    def list_items(self) -> Iterator[SourceItem]:
        found = 0
        for page in self._pages(*self._chosen()):
            for item in page.objects:
                if not item.is_marker:
                    found += 1
                    yield _describe(item)
            self._access.found(found)

    def list_changes(self, marker: str | None) -> Scan:
        """There is no list of changes, so this always lists everything."""
        return Scan(self.list_items(), full=True)

    def refresh_item(self, item: SourceItem) -> SourceItem | None:
        key = _key_of(item)
        place, _ = self._chosen()
        # The list tells the same as before, and needs no other permission. A name comes before
        # all longer names that start with it.
        for page in self._pages(place, key, limit=1):
            for found in page.objects:
                return _describe(found) if found.key == key else None
        return None

    @contextmanager
    def open_item(self, item: SourceItem) -> Iterator[ReadStream]:
        key = _key_of(item)
        # Only the version from the list. When there is another one meanwhile, ask again.
        address, headers = (
            self._only(key, item.version) if item.version else (self._address(key), {})
        )
        try:
            with self._web.stream(address, headers=headers) as response:
                if response.status_code == httpx.codes.PRECONDITION_FAILED:
                    raise ItemChangedError(item.path)
                if response.is_error or response.is_redirect:
                    response.read()
                    raise ItemProblemError(self._problem_of(response, key))
                yield Body(response, as_stored=True)
        except httpx.TransportError as error:
            if item.id in self._cut_off:
                raise ItemProblemError(problems.interrupted()) from error
            self._cut_off.add(item.id)
            raise ItemChangedError(item.path) from error

    def list_places(self, inside: str | None, search: str = "") -> Sequence[Place]:
        """Buckets or containers, and then what looks like folders in them."""
        if inside is None:
            return self._start()
        _, _, rest = inside.partition("/")
        place, _, prefix = rest.partition("/")
        folders: set[str] = set()
        for page in self._pages(place, prefix, by_folder=True):
            folders.update(page.folders)
        return [
            Place(
                id=f"{PlaceKind.FOLDER}/{place}/{folder}",
                kind=PlaceKind.FOLDER,
                name=_CONTROL.sub("�", folder[len(prefix) :].rstrip("/")) or "/",
                settings=self._place_settings(place, folder),
            )
            for folder in sorted(folders)
        ]

    def close(self) -> None:
        self._web.close()

    # Inside

    def _start(self) -> list[Place]:
        try:
            return self._all_places()
        except ConnectionProblemError:
            if not self._place:
                raise
            # Somebody named one place and the app may know only this one.
            name = f"{self._place}/{self._prefix}" if self._prefix else self._place
            return [
                Place(
                    id=f"{self.place_kind}/{self._place}/{self._prefix}",
                    kind=self.place_kind,
                    name=name,
                    settings=self._place_settings(self._place, self._prefix),
                )
            ]

    def _place_line(self, name: str, **more: str) -> Place:
        return Place(
            id=f"{self.place_kind}/{name}/",
            kind=self.place_kind,
            name=name,
            settings={**self._place_settings(name, ""), **more},
        )

    def _chosen(self) -> tuple[str, str]:
        if not self._place:
            raise ConnectionProblemError(
                f"No {self.place_kind} is chosen for this source yet.",
                f"Open the source and choose a {self.place_kind}.",
                code="no_place",
            )
        return self._place, self._prefix

    def _pages(
        self, place: str, prefix: str, *, by_folder: bool = False, limit: int | None = None
    ) -> Iterator[ListPage]:
        after: str | None = None
        while True:
            page = self._page(place, prefix, after, by_folder=by_folder, limit=limit)
            yield page
            if page.following is None:
                return
            if page.following == after:
                raise self._ended_too_early()
            after = page.following

    def _ended_too_early(self) -> ConnectionProblemError:
        """Without the end of the list, missing files would look deleted."""
        return ConnectionProblemError(
            f"{self.service} ended the list of files too early.",
            "Sync again. If this happens again, ask whoever runs the store to look at it.",
            code="answer_not_understood",
        )


def read_xml(response: httpx.Response, service: str) -> ElementTree.Element:
    found = _parse(response)
    if found is None:
        raise ConnectionProblemError(
            f"{service} gave an answer that the app does not understand.",
            "Check the address of the store, and whether a proxy or a sign-in page of your "
            "network answers in its place.",
            code="answer_not_understood",
        )
    return found


def error_of(response: httpx.Response, header: str = "") -> dict[str, str]:
    """The parts of an error, by name. ``Code`` is always there, and can be empty."""
    found = _parse(response)
    parts = {} if found is None else {part.tag: (part.text or "").strip() for part in found}
    code = parts.get("Code") or response.headers.get(header or "x-amz-error-code", "")
    return {**parts, "Code": code}


def text_of(parent: ElementTree.Element, name: str) -> str | None:
    found = parent.find(name)
    return None if found is None else found.text


def number_of(parent: ElementTree.Element, name: str) -> int | None:
    text = text_of(parent, name) or ""
    return int(text) if text.isdecimal() else None


def encode_key(key: str) -> str:
    """For an address. Only the letters, digits and signs that never need another form."""
    return quote(key, safe="/")


def _parse(response: httpx.Response) -> ElementTree.Element | None:
    try:
        text = response.content.decode("utf-8-sig")
        if "<!DOCTYPE" in text or "<!ENTITY" in text:
            return None  # Neither store sends this. It can make a small answer very large.
        root = ElementTree.fromstring(text)  # noqa: S314 - see the line above
    except (UnicodeDecodeError, ElementTree.ParseError):
        return None
    for part in root.iter():
        # Some stores name a namespace and others do not.
        part.tag = part.tag.rpartition("}")[2]
    return root


def _describe(item: StoredObject) -> SourceItem:
    path = _CONTROL.sub("�", item.key).rstrip("/") or "/"
    return SourceItem(
        id=quote(item.key, safe="/"),
        path=path,
        size=item.size,
        version=item.version,
        created_at=item.created_at,
        modified_at=item.modified_at,
        problem=item.problem or _problem(item, path),
    )


def _problem(item: StoredObject, path: str) -> Problem | None:
    if is_system_name(path.rpartition("/")[2]):
        return problems.system_file()
    if not {".", ".."}.isdisjoint(item.key.split("/")):
        # In an address, these mean another place.
        return problems.strange_name()
    return problems.empty() if item.size == 0 else None


def _is_worth_opening(item: StoredObject) -> bool:
    return not item.is_marker and item.problem is None and _describe(item).problem is None


def _key_of(item: SourceItem) -> str:
    return unquote(item.id)
