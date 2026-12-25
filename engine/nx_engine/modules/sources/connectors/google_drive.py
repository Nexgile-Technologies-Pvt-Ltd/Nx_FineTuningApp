"""Google Drive: My Drive, a shared drive, or one folder in them.

Files that somebody uploaded come as they are. The documents of Google have no content of their
own to download, so Google exports them: texts, slides and drawings as PDF, which has pages, and
tables for Excel. The choices and the pages of Google behind them are in
``docs/decisions/E08.8.md``.
"""

from __future__ import annotations

import hashlib
from collections import deque
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any, ClassVar
from urllib.parse import quote

import httpx

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.archives import is_system_name
from nx_engine.modules.sources.connectors import google
from nx_engine.modules.sources.connectors.base import (
    Access,
    ConnectionProblemError,
    ItemChangedError,
    ItemProblemError,
    Person,
    Place,
    PlaceKind,
    ReadStream,
    Scan,
    SourceItem,
)
from nx_engine.modules.sources.connectors.google_drive_permissions import (
    FIELDS as PERMISSION_FIELDS,
)
from nx_engine.modules.sources.connectors.google_drive_permissions import DrivePermissions
from nx_engine.modules.sources.connectors.permissions import Known, Permissions, Who
from nx_engine.modules.sources.connectors.web import (
    BearerAuth,
    Body,
    Breaks,
    GivesTokens,
    Web,
    read_json,
)
from nx_engine.modules.sources.problems import Problem, ProblemCode

SERVICE = "Google Drive"
HOST = "www.googleapis.com"
SCOPES = ("https://www.googleapis.com/auth/drive.readonly",)
MY_DRIVE = "root"
"""Google takes this in place of the ID of the first folder."""
_API = f"https://{HOST}/drive/v3"
_GOOGLE = "application/vnd.google-apps."
_FOLDER = f"{_GOOGLE}folder"
_SHORTCUT = f"{_GOOGLE}shortcut"
_LINK_ELSEWHERE = f"{_GOOGLE}external-shortcut"
#: What Google exports, and the ending that the file gets. See
#: https://developers.google.com/workspace/drive/api/guides/ref-export-formats
_EXPORTS = {
    f"{_GOOGLE}document": ("application/pdf", ".pdf"),
    f"{_GOOGLE}presentation": ("application/pdf", ".pdf"),
    f"{_GOOGLE}drawing": ("application/pdf", ".pdf"),
    f"{_GOOGLE}spreadsheet": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".xlsx",
    ),
}
_OTHER_KINDS = {
    "form": "a form of Google Forms",
    "site": "a site of Google Sites",
    "map": "a map of Google My Maps",
    "script": "a program of Google Apps Script",
    "vid": "a video of Google Vids",
    "jam": "a board of Google Jamboard",
}
_EXPORT_LIMIT = "10 MB"
_ON_A_PAGE = "1000"
_DRIVES_ON_A_PAGE = "100"
_FIELDS = (
    "id,name,mimeType,size,trashed,parents,createdTime,modifiedTime,webViewLink,"
    "owners(displayName),lastModifyingUser(permissionId,emailAddress,displayName),"
    "md5Checksum,sha256Checksum,headRevisionId,capabilities(canDownload),"
    "shortcutDetails(targetId,targetMimeType,targetResourceKey)"
)
_ALSO_SHARED = {"supportsAllDrives": "true"}
_NO_RIGHT = frozenset(
    {
        "cannotDownloadFile",
        "insufficientFilePermissions",
        "appNotAuthorizedToFile",
        "forbidden",
        "domainPolicy",
    }
)


class GoogleDriveConnector:
    kind: ClassVar[str] = "google_drive"

    def __init__(
        self,
        access: Access,
        tokens: GivesTokens,
        *,
        drive: str = "",
        folder: str = "",
        reader: Callable[[], str] | None = None,
    ) -> None:
        """``reader`` is the email address of the service account, for the advice to share a
        folder with it. A person has their own drive, and no address is needed."""
        self._access = access
        self._tokens = tokens
        self._drive = drive
        self._folder = folder
        self._reader = reader
        self._web = Web(
            access,
            service=SERVICE,
            auth=BearerAuth(tokens, host=HOST, service=SERVICE),
            is_busy=google.is_busy,
        )
        self._kinds: dict[str, str] = {}
        """What Google calls the kind of a file, by its ID. It says how to get the content."""
        self._keys: dict[str, str] = {}
        """Some shared files only open together with a key, and a shortcut knows it."""
        self._breaks = Breaks()

    def check(self) -> None:
        found = self._ask(f"{_API}/files/{quote(self._start())}", {"fields": "mimeType,trashed"})
        if found.get("mimeType") != _FOLDER or found.get("trashed"):
            raise self._no_place()
        self._page({"q": _in_folder(self._start()), "pageSize": "1"})

    def list_items(self) -> Iterator[SourceItem]:
        folders: dict[str, str] = {}
        files: set[str] = set()
        shortcuts: list[tuple[str, Mapping[str, Any]]] = []
        for folder, entry in self._everything(folders):
            path = f"{folder}{_name(entry)}"
            if entry["mimeType"] == _SHORTCUT:
                shortcuts.append((path, entry))
            elif entry["id"] not in files:
                files.add(entry["id"])
                yield self._describe(entry, path)
        for path, entry in shortcuts:
            item = self._follow(path, entry, folders, files)
            files.add(item.id)
            yield item

    def list_changes(self, marker: str | None) -> Scan:
        """Always lists everything. Google has a list of changes, but it covers a whole drive
        and says nothing about the files in a folder that was moved."""
        return Scan(self.list_items(), full=True)

    def refresh_item(self, item: SourceItem) -> SourceItem | None:
        response = self._web.get(
            f"{_API}/files/{quote(item.id)}",
            {"fields": _FIELDS, **_ALSO_SHARED},
            self._key_for(item.id),
        )
        if response.status_code == httpx.codes.NOT_FOUND:
            return None
        if response.is_error:
            raise ItemProblemError(self._problem_of(response))
        entry = read_json(response, SERVICE)
        return None if entry.get("trashed") else self._describe(entry, item.path)

    @contextmanager
    def open_item(self, item: SourceItem) -> Iterator[ReadStream]:
        if item.id not in self._kinds:
            raise ItemChangedError(item.path)  # Ask for it, to know how to get its content.
        address = f"{_API}/files/{quote(item.id)}"
        export = _EXPORTS.get(self._kinds[item.id])
        question = {"alt": "media", **_ALSO_SHARED}
        if export is not None:
            address, question = f"{address}/export", {"mimeType": export[0]}
        with (
            self._breaks.explained(item),
            self._web.stream(address, question, self._key_for(item.id)) as response,
        ):
            if not response.is_success:
                response.read()
                raise ItemProblemError(self._problem_of(response))
            body = _Checked(response)
            yield body
        if export is None:
            changed = body.digests is not None and item.version not in body.digests
        else:
            latest = self.refresh_item(item)
            changed = latest is None or latest.version != item.version
        if changed:
            raise ItemChangedError(item.path)

    def list_places(self, inside: str | None, search: str = "") -> Sequence[Place]:
        """My Drive, the shared drives and the folders that others shared. Then folders."""
        if inside is not None:
            _, drive, folder = inside.split("/", 2)
            return self._folders(_in_folder(folder), drive)
        places = [] if self._reader is not None else [_drive_line("", MY_DRIVE, "My Drive")]
        places += sorted(self._shared_drives(), key=lambda place: place.name.casefold())
        return [*places, *self._folders("sharedWithMe = true", "")]

    def list_permissions(self, wanted: Mapping[str, str]) -> Iterator[tuple[str, Permissions]]:
        permissions = DrivePermissions(self._web, api=_API, key_for=self._key_for)
        folders: dict[str, str] = {}
        files: list[Mapping[str, Any]] = []
        elsewhere: list[str] = []
        for _, entry in self._everything(folders, PERMISSION_FIELDS):
            target = entry.get("shortcutDetails") or {}
            if entry["id"] in wanted:
                files.append(entry)
            elif target.get("targetId") in wanted:
                elsewhere.append(str(target["targetId"]))
                if target.get("targetResourceKey"):
                    self._keys[elsewhere[-1]] = str(target["targetResourceKey"])
        for entry in files:
            yield entry["id"], permissions.of(entry, folders)
        for file in set(elsewhere) - {entry["id"] for entry in files}:
            question = {"fields": PERMISSION_FIELDS, **_ALSO_SHARED}
            response = self._web.get(f"{_API}/files/{quote(file)}", question, self._key_for(file))
            if response.is_success:
                yield file, permissions.of(read_json(response, SERVICE), folders)

    def look_up(self, people: Sequence[Who]) -> Iterator[tuple[Who, Known]]:
        """Google tells this only to an administrator, in another service."""
        yield from ()

    def close(self) -> None:
        self._web.close()
        self._tokens.close()

    # The list

    def _everything(
        self, folders: dict[str, str], fields: str = _FIELDS
    ) -> Iterator[tuple[str, Mapping[str, Any]]]:
        """Each file with the names of its folders before it, such as ``Claims/2026/``. The IDs
        and the names of all folders are in ``folders`` when it ends."""
        start = self._start()
        folders[start] = ""
        if start == self._drive:
            yield from self._whole_drive(folders, fields)
            return
        waiting = deque([(start, "")])
        found = 0
        while waiting:
            # One folder for each question. Google allows several, but then it can leave out
            # files without saying so, and they would look deleted. See the decisions.
            folder, path = waiting.popleft()
            for entry in self._list(_in_folder(folder), self._drive, fields):
                if entry["mimeType"] != _FOLDER:
                    found += 1
                    yield path, entry
                elif entry["id"] not in folders:
                    folders[entry["id"]] = _name(entry)
                    waiting.append((entry["id"], f"{path}{_name(entry)}/"))
            self._access.found(found)

    def _whole_drive(
        self, folders: dict[str, str], fields: str
    ) -> Iterator[tuple[str, Mapping[str, Any]]]:
        """Google lists a shared drive in one go, in any order."""
        files: list[Mapping[str, Any]] = []
        inner: dict[str, Mapping[str, Any]] = {}
        for entry in self._list("trashed = false", self._drive, fields):
            if entry["mimeType"] == _FOLDER:
                inner[entry["id"]] = entry
            else:
                files.append(entry)
                self._access.found(len(files))
        folders.update({id_: _name(entry) for id_, entry in inner.items()})
        paths = {self._drive: ""}

        def path_of(folder: str) -> str:
            way: list[str] = []
            while folder not in paths and folder in inner and folder not in way:
                way.append(folder)
                folder = _parent(inner[folder])
            path = paths.get(folder, "")
            for below in reversed(way):
                path = paths[below] = f"{path}{_name(inner[below])}/"
            return path

        for entry in files:
            yield path_of(_parent(entry)), entry

    def _list(self, query: str, drive: str, fields: str = _FIELDS) -> Iterator[Mapping[str, Any]]:
        question = {"q": query, "pageSize": _ON_A_PAGE}
        after = ""
        while True:
            page = self._page(
                {**question, **({"pageToken": after} if after else {})}, drive, fields
            )
            yield from page.get("files", ())
            following = str(page.get("nextPageToken") or "")
            if not following and not page.get("incompleteSearch"):
                return
            if not following or following == after:
                # Without the end of the list, missing files would look deleted.
                raise ConnectionProblemError(
                    f"{SERVICE} ended the list of files too early.",
                    "Sync again. If this happens again, ask your administrator to look at the "
                    "status page of Google Workspace.",
                    code="answer_not_understood",
                )
            after = following

    def _page(
        self, question: Mapping[str, str], drive: str | None = None, fields: str = _FIELDS
    ) -> dict[str, Any]:
        drive = self._drive if drive is None else drive
        return self._ask(
            f"{_API}/files",
            {
                "fields": f"nextPageToken,incompleteSearch,files({fields})",
                "includeItemsFromAllDrives": "true",
                **({"corpora": "drive", "driveId": drive} if drive else {}),
                **question,
            },
        )

    def _follow(
        self, path: str, entry: Mapping[str, Any], folders: Collection[str], files: set[str]
    ) -> SourceItem:
        """The file behind a shortcut. It can be in another drive, and is read once."""
        details = entry.get("shortcutDetails") or {}
        target, kind = str(details.get("targetId") or ""), details.get("targetMimeType")
        shortcut = SourceItem(id=entry["id"], path=path, url=entry.get("webViewLink"))
        if kind == _FOLDER:
            problem = problems.link_inside(path) if target in folders else problems.link_outside()
            return _with(shortcut, problem)
        if target in files:
            return _with(shortcut, problems.link_inside(path))
        if details.get("targetResourceKey"):
            self._keys[target] = str(details["targetResourceKey"])
        try:
            item = self.refresh_item(SourceItem(id=target, path=path)) if target else None
        except ItemProblemError as error:
            return _with(shortcut, error.problem)
        if item is None:
            # Google says the same for a file that is gone and for one that the app may not see.
            return _with(shortcut, problems.link_not_open(self._to_ask_for()))
        return item

    # One file

    def _describe(self, entry: Mapping[str, Any], path: str) -> SourceItem:
        kind = str(entry.get("mimeType") or "")
        self._kinds[entry["id"]] = kind
        export = _EXPORTS.get(kind)
        if export is not None and not path.endswith(export[1]):
            path = f"{path}{export[1]}"
        size = str(entry.get("size") or "")
        stored = entry.get("sha256Checksum") or entry.get("md5Checksum")
        owners = entry.get("owners") or [{}]
        return SourceItem(
            id=entry["id"],
            path=path,
            # Google counts a document of its own in another way than its export.
            size=int(size) if size.isdecimal() and not kind.startswith(_GOOGLE) else None,
            version=stored or entry.get("headRevisionId") or entry.get("modifiedTime"),
            created_at=_time(entry.get("createdTime")),
            modified_at=_time(entry.get("modifiedTime")),
            author=owners[0].get("displayName"),
            changed_by=_person(entry.get("lastModifyingUser") or {}),
            url=entry.get("webViewLink"),
            problem=self._problem(entry, kind, path),
        )

    def _problem(self, entry: Mapping[str, Any], kind: str, path: str) -> Problem | None:
        if kind == _LINK_ELSEWHERE:
            return problems.link_outside()
        if kind.startswith(_GOOGLE) and kind not in _EXPORTS:
            short = kind.removeprefix(_GOOGLE)
            return problems.unsupported(
                _OTHER_KINDS.get(short, f"“{short}” of Google"),
                "Export it as PDF next to it, or exclude it.",
            )
        if is_system_name(path.rpartition("/")[2]):
            return problems.system_file()
        if (entry.get("capabilities") or {}).get("canDownload") is False:
            return self._not_allowed()
        return problems.empty() if entry.get("size") == "0" and kind not in _EXPORTS else None

    def _problem_of(self, response: httpx.Response) -> Problem:
        error = google.error_of(response)
        match error.reason:
            case "exportSizeLimitExceeded":
                return Problem(
                    ProblemCode.TOO_LARGE,
                    f"Google exports a document only up to {_EXPORT_LIMIT}, and this one is "
                    "larger.",
                    "Split the document, or download it as PDF in Google and put that file next "
                    "to it.",
                )
            case "cannotDownloadAbusiveFile":
                return problems.infected()
            case "fileNotDownloadable" | "fileNotExportable" | "cannotExportFile":
                return problems.unsupported("a document that Google does not export")
            case reason if reason in _NO_RIGHT:
                return self._not_allowed()
        if response.status_code == httpx.codes.NOT_FOUND:
            return problems.gone()
        return problems.refused_by_source(
            f"status {response.status_code}{f', {error.reason}' if error.reason else ''}"
        )

    def _not_allowed(self) -> Problem:
        return problems.no_permission(
            "download this file",
            f"{self._to_ask_for()}, and to let viewers download the file",
        )

    def _to_ask_for(self) -> str:
        return f"the role “Viewer” for {self._reader()}" if self._reader else "the role “Viewer”"

    def _key_for(self, file: str) -> dict[str, str]:
        key = self._keys.get(file)
        return {"X-Goog-Drive-Resource-Keys": f"{file}/{key}"} if key else {}

    # The places

    def _shared_drives(self) -> Iterator[Place]:
        question = {"pageSize": _DRIVES_ON_A_PAGE, "fields": "nextPageToken,drives(id,name)"}
        after = ""
        while True:
            page = self._ask(
                f"{_API}/drives", {**question, **({"pageToken": after} if after else {})}
            )
            for drive in page.get("drives", ()):
                yield _drive_line(drive["id"], drive["id"], str(drive.get("name") or ""))
            following = str(page.get("nextPageToken") or "")
            if not following or following == after:
                return
            after = following

    def _folders(self, query: str, drive: str) -> list[Place]:
        only = f"mimeType = '{_FOLDER}' and trashed = false"
        found = [
            Place(
                id=f"{PlaceKind.FOLDER}/{drive}/{entry['id']}",
                kind=PlaceKind.FOLDER,
                name=str(entry.get("name") or ""),
                settings={"drive": drive, "folder": entry["id"]},
            )
            for entry in self._list(f"{query} and {only}", drive)
        ]
        return sorted(found, key=lambda place: place.name.casefold())

    # The questions about the whole source

    def _start(self) -> str:
        start = self._folder or self._drive
        if not start:
            raise ConnectionProblemError(
                "No drive or folder is chosen for this source yet.",
                "Open the source and choose a drive or a folder.",
                code="no_place",
            )
        return start

    def _ask(self, url: str, question: Mapping[str, str]) -> dict[str, Any]:
        shared = {} if url.endswith("/drives") else _ALSO_SHARED
        response = self._web.get(url, {**question, **shared})
        if response.is_success:
            return read_json(response, SERVICE)
        error = google.error_of(response)
        if error.is_switched_off:
            raise google.switched_off("Google Drive API")
        if error.status == httpx.codes.NOT_FOUND:
            raise self._no_place()
        if error.status in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            raise ConnectionProblemError(
                f"The app may not read this drive. Google says: {error.message or error.reason}",
                f"Ask the owner to share it, with {self._to_ask_for()}. The guide of this source "
                "says how.",
                code="not_allowed",
            )
        raise ConnectionProblemError(
            f"{SERVICE} did not answer the question (status {error.status}"
            f"{f', {error.reason}' if error.reason else ''}). It says: "
            f"{error.message or 'nothing more'}",
            "Try again later. If this happens again, show this message to your administrator.",
            code="refused",
        )

    def _no_place(self) -> ConnectionProblemError:
        return ConnectionProblemError(
            "The drive or the folder is not there, or the app may not see it.",
            f"Ask the owner to share it, with {self._to_ask_for()}, or choose another place. The "
            "guide of this source says how.",
            code="place_not_found",
        )


class _Checked(Body):
    """Counts on the way whether the content is the one from the list."""

    def __init__(self, response: httpx.Response) -> None:
        super().__init__(response)
        self._sums = (hashlib.sha256(), hashlib.md5(usedforsecurity=False))
        self.digests: tuple[str, ...] | None = None
        """``None`` until the end was read."""

    def read(self, size: int = -1, /) -> bytes:
        block = super().read(size)
        for found in self._sums:
            found.update(block)
        if not block or size < 0:
            self.digests = tuple(found.hexdigest() for found in self._sums)
        return block


def _in_folder(folder: str) -> str:
    return f"'{folder}' in parents and trashed = false"


def _drive_line(drive: str, folder: str, name: str) -> Place:
    return Place(
        id=f"{PlaceKind.DRIVE}/{drive}/{folder}",
        kind=PlaceKind.DRIVE,
        name=name,
        settings={"drive": drive, "folder": "" if drive else folder},
    )


def _with(item: SourceItem, problem: Problem) -> SourceItem:
    return SourceItem(id=item.id, path=item.path, url=item.url, problem=problem)


def _parent(entry: Mapping[str, Any]) -> str:
    return str(next(iter(entry.get("parents") or ()), ""))


def _name(entry: Mapping[str, Any]) -> str:
    """In Google, a name can hold a slash. Here it would look like another folder."""
    return str(entry.get("name") or entry["id"]).replace("/", "_")


def _time(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None


def _person(user: Mapping[str, Any]) -> Person | None:
    """Google names nobody when somebody without an account made the last change."""
    email = str(user.get("emailAddress") or "")
    key = str(user.get("permissionId") or email)
    name = str(user.get("displayName") or email or key)
    return Person(key, f"{name} ({email})" if email and email != name else name) if key else None
