"""A made-up Google Drive. Every name is made up, and nothing here ran against a real account. It
answers as the description of Google for programs says:
https://www.googleapis.com/discovery/v1/apis/drive/v3/rest
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterator, Mapping
from typing import Any
from urllib.parse import unquote

import httpx

from nx_engine.modules.sources.tests.standin_google import TOKENS, GoogleLogin, error

API = "www.googleapis.com"
FOLDER = "application/vnd.google-apps.folder"
SHORTCUT = "application/vnd.google-apps.shortcut"
DOCUMENT = "application/vnd.google-apps.document"
SHEET = "application/vnd.google-apps.spreadsheet"
SHARED = "shared-folder-1"
"""The folder that somebody shared with the service account."""
DRIVE = "0ASharedDrive"
MY_DRIVE = "0AMyDrive"
_EXPORT_LIMIT = 10_000_000


class StandInGoogleDrive:
    """Give ``answer`` to ``FakeEgress(respond=…)``."""

    def __init__(self) -> None:
        self.login = GoogleLogin()
        self.calls: list[httpx.Request] = []
        self.troubles: list[httpx.Response] = []
        self.page_size = 1000
        self.drives = {DRIVE: "Claims team"}
        self.files: dict[str, dict[str, Any]] = {}
        self.contents: dict[str, bytes] = {}
        self.keys: dict[str, str] = {}
        """Files that only open together with a key."""
        self.person = ("person-1", "Sample Person")
        """The ID and the name of who makes the next changes."""
        self.grants: dict[str, list[dict[str, Any]]] = {}
        """What people gave for one file, folder or shared drive."""
        self.may_share = True
        """Google shows the permissions only to those who may share the file."""
        self._last = 0
        self.add("Claims", FOLDER, id=SHARED, sharedWithMe=True, parents=[])

    # What people do in the browser

    def add(
        self, name: str, kind: str = "text/plain", content: bytes | None = None, **more: Any
    ) -> str:
        """Gives back the ID."""
        self._last += 1
        file = str(more.pop("id", f"file-{self._last}"))
        parents = more.pop("parents", [more.pop("parent", SHARED)])
        self.files[file] = {
            "id": file,
            "name": name,
            "mimeType": kind,
            "trashed": False,
            "parents": parents,
            "webViewLink": f"https://drive.google.com/file/d/{file}/view",
            "createdTime": "2026-02-05T08:00:00.123Z",
            "modifiedTime": self._now(),
            "owners": [{"displayName": "Sample Person"}],
            "capabilities": {"canDownload": True},
            **more,
        }
        if content is not None:
            self.write(file, content)
        return file

    def write(self, file: str, content: bytes) -> None:
        entry = self.files[file]
        self.contents[file] = content
        entry["size"] = str(len(content))
        entry["modifiedTime"] = self._now()
        key, person = self.person
        entry["lastModifyingUser"] = {"permissionId": key, "displayName": person}
        if not entry["mimeType"].startswith("application/vnd.google-apps."):
            entry["md5Checksum"] = hashlib.md5(content, usedforsecurity=False).hexdigest()
            entry["sha256Checksum"] = hashlib.sha256(content).hexdigest()
            entry["headRevisionId"] = f"revision-{self._last}"

    def find(self, path: str, start: str = SHARED) -> str | None:
        """The ID at the end of these names."""
        for name in path.split("/"):
            inside = (f for f in self._inside(start) if f["name"] == name)
            found = next(inside, None)
            if found is None:
                return None
            start = found["id"]
        return start

    def folder(self, path: str, start: str = SHARED) -> str:
        """Makes the folders that are not there yet."""
        for name in [part for part in path.split("/") if part]:
            start = self.find(name, start) or self.add(name, FOLDER, parent=start)
        return start

    def share(self, file: str, *permissions: dict[str, Any]) -> None:
        self.grants[file] = list(permissions)

    def permissions_of(self, file: str) -> list[dict[str, Any]]:
        """Its own, and those of the folders above it."""
        found: dict[str, dict[str, Any]] = {}
        place: str | None = file
        passed: set[str] = set()
        while place is not None and place not in passed:
            passed.add(place)
            for entry in self.grants.get(place, ()):
                inherited: dict[str, Any] = {"inherited": place != file}
                if place != file and self._drive_of(self.files[file]):
                    inherited["inheritedFrom"] = place
                found.setdefault(entry["id"], {**entry, "permissionDetails": [inherited]})
            above = self.files.get(place, {}).get("parents") or [None]
            place = above[0]
        return list(found.values())

    def _with_permissions(self, entry: dict[str, Any], asked: Mapping[str, str]) -> dict[str, Any]:
        if "permissions(" not in asked["fields"]:
            return entry
        people = self.permissions_of(entry["id"])
        entry = {**entry, "permissionIds": [it["id"] for it in people]}
        if self._drive_of(entry) is not None:
            own = bool(self.grants.get(entry["id"]))
            return {**entry, "hasAugmentedPermissions": own}
        return {**entry, "permissions": people} if self.may_share else entry

    def _inside(self, folder: str) -> list[dict[str, Any]]:
        return [f for f in self.files.values() if folder in f["parents"] and not f["trashed"]]

    def _now(self) -> str:
        self._last += 1
        return f"2026-03-01T{self._last // 3600:02d}:{self._last // 60 % 60:02d}:{self._last % 60:02d}.000Z"

    # What Google answers

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == TOKENS:
            return self.login.answer(request)
        assert (request.method, request.url.host) == ("GET", API)
        self.calls.append(request)
        if self.troubles:
            return self.troubles.pop(0)
        refused = self.login.refuses(request)
        if refused is not None:
            return refused
        asked = dict(request.url.params)
        path = request.url.raw_path.partition(b"?")[0].decode()
        parts = [unquote(part) for part in path.removeprefix("/drive/v3/").split("/")]
        if parts == ["drives"]:
            assert int(asked["pageSize"]) <= 100
            lines = [{"id": id_, "name": name} for id_, name in self.drives.items()]
            return httpx.Response(200, json=self._page(lines, asked, "drives"))
        if parts == ["files"]:
            if asked.get("driveId", DRIVE) not in self.drives:
                return error(404, "notFound", f"Shared drive not found: {asked['driveId']}")
            found = [self._with_permissions(entry, asked) for entry in self._found(asked)]
            return httpx.Response(200, json=self._page(found, asked, "files"))
        return self._one(parts[1], parts[2:], asked, request)

    def _page(
        self, lines: list[dict[str, Any]], asked: Mapping[str, str], name: str
    ) -> dict[str, Any]:
        start = int(asked.get("pageToken", "0"))
        end = start + min(int(asked["pageSize"]), self.page_size)
        more = {"nextPageToken": str(end)} if end < len(lines) else {}
        return {name: lines[start:end], **more}

    def _found(self, asked: Mapping[str, str]) -> list[dict[str, Any]]:
        assert asked["includeItemsFromAllDrives"] == asked["supportsAllDrives"] == "true"
        assert ("driveId" in asked) == (asked.get("corpora") == "drive")
        found: Iterator[dict[str, Any]] = iter(list(self.files.values()))
        for part in asked["q"].split(" and "):
            if parent := re.fullmatch(r"'([\w-]+)' in parents", part):
                folder = MY_DRIVE if parent[1] == "root" else parent[1]
                found = (f for f in found if folder in f["parents"])
            elif part == "trashed = false":
                found = (f for f in found if not f["trashed"])
            elif part == "sharedWithMe = true":
                found = (f for f in found if f.get("sharedWithMe"))
            else:
                assert part == f"mimeType = '{FOLDER}'", part
                found = (f for f in found if f["mimeType"] == FOLDER)
        drive = asked.get("driveId")
        return [f for f in found if drive is None or self._drive_of(f) == drive]

    def _drive_of(self, file: Mapping[str, Any] | None) -> str | None:
        passed: set[str] = set()
        while file is not None and file["parents"] and file["id"] not in passed:
            passed.add(file["id"])
            if file["parents"][0] in self.drives:
                return str(file["parents"][0])
            file = self.files.get(file["parents"][0])
        return None

    def _one(
        self, file: str, more: list[str], asked: Mapping[str, str], request: httpx.Request
    ) -> httpx.Response:
        if file in {"root", *self.drives} and not more:
            return httpx.Response(200, json={"mimeType": FOLDER, "trashed": False})
        entry = self.files.get(file)
        key = self.keys.get(file)
        sent = request.headers.get("X-Goog-Drive-Resource-Keys")
        if entry is None or (key is not None and sent != f"{file}/{key}"):
            return error(404, "notFound", f"File not found: {file}.")
        if more == ["permissions"]:
            assert asked["supportsAllDrives"] == "true"
            if not self.may_share:
                text = "The user does not have sufficient permissions for this file."
                return error(403, "insufficientFilePermissions", text)
            return httpx.Response(
                200, json=self._page(self.permissions_of(file), asked, "permissions")
            )
        if not more and asked.get("alt") != "media":
            return httpx.Response(200, json=self._with_permissions(entry, asked))
        if not entry["capabilities"]["canDownload"]:
            return error(403, "cannotDownloadFile", "This file cannot be downloaded by the user.")
        is_googles_own = entry["mimeType"].startswith("application/vnd.google-apps.")
        if more == ["export"]:
            assert is_googles_own
            if len(self.contents[file]) > _EXPORT_LIMIT:
                return error(403, "exportSizeLimitExceeded", "This file is too large to export.")
            assert asked["mimeType"] == (
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                if entry["mimeType"] == SHEET
                else "application/pdf"
            )
        elif is_googles_own:
            return error(403, "fileNotDownloadable", "Only files with binary content can be.")
        return httpx.Response(200, stream=httpx.ByteStream(self.contents[file]))
