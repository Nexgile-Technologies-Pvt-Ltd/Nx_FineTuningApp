"""Two made-up Confluences with the same pages: one in the cloud and one that a company runs.
Every name is made up, and nothing here ran against a real one. They answer as the descriptions
of Atlassian for programs say, https://developer.atlassian.com/cloud/confluence/rest/v2/ and
https://developer.atlassian.com/server/confluence/rest/v10215/
"""

from __future__ import annotations

import base64
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote, urlencode

import httpx

SITE = "sample-company.atlassian.net"
GATEWAY = "api.atlassian.com"
MEDIA = "api.media.atlassian.com"
CLOUD_ID = "00000000-sample-cloud"
SERVER = "wiki.company.example"
EMAIL = "reader@company.example"
TOKEN = "made-up-token"
SPACE = "CLAIMS"


@dataclass
class Entry:
    id: str
    title: str
    space: str
    parent: str | None = None
    """The page or the folder above."""
    text: str = ""
    stored: str | None = None
    version: int = 1
    is_folder: bool = False
    is_there: bool = True
    is_hidden: bool = False
    attachments: dict[str, list[bytes]] = field(default_factory=dict)
    """Every version of each file."""
    numbers: dict[str, int] = field(default_factory=dict)
    """A file keeps its number, also when it gets another name."""
    changed_by: dict[str, tuple[str, str]] = field(default_factory=dict)
    """By the number of the file. "" is the page itself."""


class StandInConfluence(ABC):
    """Give ``answer`` to ``FakeEgress(respond=…)``."""

    def __init__(self) -> None:
        self.spaces = {SPACE: "Claims handling", "HR": "People", "~sample": "Sample Person"}
        self.entries: dict[str, Entry] = {}
        self.calls: list[httpx.Request] = []
        self.troubles: list[httpx.Response] = []
        self.page_size = 250
        self.asked_lists = 0
        self.person = ("person-1", "Sample Person")
        """The ID and the name of who makes the next changes."""
        self._last = 1000

    # What people do in the browser

    def add(self, title: str, text: str = "<p>Made-up text.</p>", **more: Any) -> str:
        """Gives back the ID."""
        self._last += 1
        page = str(self._last)
        self.entries[page] = Entry(page, title, more.pop("space", SPACE), text=text, **more)
        self.entries[page].changed_by[""] = self.person
        return page

    def write(self, page: str, text: str) -> None:
        self.entries[page].text = text
        self.entries[page].version += 1
        self.entries[page].changed_by[""] = self.person

    def attach(self, page: str, name: str, content: bytes) -> None:
        entry = self.entries[page]
        entry.attachments.setdefault(name, []).append(content)
        entry.numbers.setdefault(name, max(entry.numbers.values(), default=-1) + 1)
        entry.changed_by[str(entry.numbers[name])] = self.person

    def rename(self, page: str, old: str, new: str) -> None:
        entry = self.entries[page]
        entry.attachments[new] = entry.attachments.pop(old)
        entry.numbers[new] = entry.numbers.pop(old)

    # What Confluence answers

    def answer(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        self.calls.append(request)
        if self.troubles:
            return self.troubles.pop(0)
        return self._answer(request, dict(request.url.params))

    @abstractmethod
    def _answer(self, request: httpx.Request, asked: Mapping[str, str]) -> httpx.Response: ...

    def _pages(self, space: str | None = None) -> list[Entry]:
        return [
            e
            for e in self.entries.values()
            if e.is_there and not e.is_hidden and not e.is_folder and space in {None, e.space}
        ]

    def _there(self, page: str, *, folder: bool = False) -> Entry | None:
        found = self.entries.get(page)
        if found is None or not found.is_there or found.is_hidden or found.is_folder != folder:
            return None
        return found

    def _cut(
        self, lines: Sequence[dict[str, Any]], asked: Mapping[str, str], path: str
    ) -> dict[str, Any]:
        self.asked_lists += 1
        start = int(asked.get("cursor", "0"))
        end = start + min(int(asked["limit"]), self.page_size)
        links = {}
        if end < len(lines):
            # Both leave out a part of the question here, so the app has to keep its own.
            links["next"] = f"{path}?{urlencode({'limit': asked['limit'], 'cursor': end})}"
        return {"results": list(lines[start:end]), "_links": links}

    def _attachment(self, attachment: str) -> tuple[Entry, str] | None:
        page, _, number = attachment.removeprefix("att").partition("0000")
        entry = self._there(page)
        names = {} if entry is None else {entry.numbers[name]: name for name in entry.attachments}
        return (entry, names[int(number)]) if entry and int(number) in names else None

    @staticmethod
    def _attachment_id(entry: Entry, name: str) -> str:
        return f"att{entry.id}0000{entry.numbers[name]}"


class StandInCloud(StandInConfluence):
    def __init__(self, *, with_scopes: bool = True) -> None:
        super().__init__()
        self.start = f"/ex/confluence/{CLOUD_ID}/wiki" if with_scopes else "/wiki"
        self.host = GATEWAY if with_scopes else SITE
        self.ids = {key: str(number) for number, key in enumerate(self.spaces, 1)}
        self.missing_scope = ""

    def _answer(self, request: httpx.Request, asked: Mapping[str, str]) -> httpx.Response:
        path = request.url.path
        if (request.url.host, path) == (SITE, "/_edge/tenant_info"):
            assert "Authorization" not in request.headers
            return httpx.Response(200, json={"cloudId": CLOUD_ID})
        if request.url.host == MEDIA:
            assert "Authorization" not in request.headers, "the token stays with Atlassian"
            _, _, attachment, version = path.split("/")
            found = self._attachment(attachment)
            assert found is not None
            content = found[0].attachments[found[1]][int(version) - 1]
            return httpx.Response(200, stream=httpx.ByteStream(content))
        assert request.url.host == self.host
        name = base64.b64encode(f"{EMAIL}:{TOKEN}".encode()).decode()
        if request.headers.get("Authorization") != f"Basic {name}":
            return httpx.Response(401, json={"code": 401, "message": "Unauthorized"})
        path = path.removeprefix(self.start)
        if self.missing_scope and self.missing_scope in path:
            text = "Unauthorized; scope does not match"
            return httpx.Response(401, json={"code": 401, "message": text})
        if download := re.fullmatch(
            r"/rest/api/content/(\d+)/child/attachment/(\w+)/download", path
        ):
            if self._attachment(download[2]) is None:
                return _not_there()
            target = f"https://{MEDIA}/file/{download[2]}/{asked['version']}?token=made-up"
            return httpx.Response(302, headers={"Location": target})
        return self._api(path.removeprefix("/api/v2/").split("/"), path, asked)

    def _api(self, parts: list[str], path: str, asked: Mapping[str, str]) -> httpx.Response:
        assert "limit" not in asked or int(asked["limit"]) <= 250
        match parts:
            case ["spaces"]:
                keys = [asked["keys"]] if "keys" in asked else list(self.spaces)
                lines = [self._space(key) for key in keys if key in self.spaces]
                return httpx.Response(200, json=self._cut(lines, asked, path))
            case ["spaces", space, "pages"]:
                key = next(key for key, id_ in self.ids.items() if id_ == space)
                lines = [self._page(entry) for entry in self._pages(key)]
                return httpx.Response(200, json=self._cut(lines, asked, path))
            case ["pages"]:
                lines = [self._page(entry) for entry in self._pages()]
                return httpx.Response(200, json=self._cut(lines, asked, path))
            case ["pages", page]:
                entry = self._there(page)
                if entry is None:
                    return _not_there()
                form = asked.get("body-format")
                value = entry.text if form == "export_view" else (entry.stored or entry.text)
                body = {"body": {form: {"representation": form, "value": value}}} if form else {}
                return httpx.Response(200, json={**self._page(entry), **body})
            case ["pages", page, "attachments"]:
                entry = self._there(page)
                if entry is None:
                    return _not_there()
                lines = self._attachments(entry)
                return httpx.Response(200, json=self._cut(lines, asked, path))
            case ["attachments"]:
                lines = [line for entry in self._pages() for line in self._attachments(entry)]
                return httpx.Response(200, json=self._cut(lines, asked, path))
            case ["attachments", attachment]:
                found = self._attachment(attachment)
                if found is None:
                    return _not_there()
                return httpx.Response(200, json=self._file(*found))
            case ["folders", folder]:
                entry = self._there(folder, folder=True)
                return (
                    _not_there() if entry is None else httpx.Response(200, json=self._page(entry))
                )
        raise AssertionError(path)

    def _space(self, key: str) -> dict[str, Any]:
        kind = "personal" if key.startswith("~") else "global"
        return {"id": self.ids[key], "key": key, "name": self.spaces[key], "type": kind}

    def _page(self, entry: Entry) -> dict[str, Any]:
        parent = self.entries.get(entry.parent or "")
        return {
            "id": entry.id,
            "status": "current",
            "title": entry.title,
            "spaceId": self.ids[entry.space],
            "parentId": entry.parent,
            "parentType": "folder" if parent and parent.is_folder else "page",
            "authorId": "made-up-account",
            "createdAt": "2026-02-05T08:00:00.123Z",
            "version": {
                "number": entry.version,
                "createdAt": "2026-03-01T08:00:00.123Z",
                "authorId": entry.changed_by[""][0],
            },
            "_links": {"webui": f"/spaces/{entry.space}/pages/{entry.id}"},
        }

    def _attachments(self, entry: Entry) -> list[dict[str, Any]]:
        return [self._file(entry, name) for name in entry.attachments]

    def _file(self, entry: Entry, name: str) -> dict[str, Any]:
        versions = entry.attachments[name]
        return {
            "id": self._attachment_id(entry, name),
            "status": "current",
            "title": name,
            "pageId": entry.id,
            "fileSize": len(versions[-1]),
            "version": {
                "number": len(versions),
                "createdAt": "2026-03-01T08:00:00.123Z",
                "authorId": entry.changed_by[str(entry.numbers[name])][0],
            },
            "_links": {"webui": f"/pages/viewpageattachments.action?pageId={entry.id}"},
        }


class StandInServer(StandInConfluence):
    """It is at https://wiki.company.example/confluence."""

    start = "/confluence"

    def __init__(self) -> None:
        super().__init__()
        self.brings_attachments = 25
        """So many files come along with each page. ``None``: none do."""

    def _answer(self, request: httpx.Request, asked: Mapping[str, str]) -> httpx.Response:
        assert request.url.host == SERVER
        path = request.url.raw_path.partition(b"?")[0].decode().removeprefix(self.start)
        if request.headers.get("Authorization") != f"Bearer {TOKEN}":
            if path.startswith("/download"):
                target = f"https://{SERVER}{self.start}/login.action"
                return httpx.Response(302, headers={"Location": target})
            return httpx.Response(401, json={"message": "Client must be authenticated"})
        if path.startswith("/download/attachments/"):
            page, name = (unquote(part) for part in path.split("/")[3:])
            entry = self._there(page)
            if entry is None or name not in entry.attachments:
                return httpx.Response(404, text="<html>made up</html>")
            content = entry.attachments[name][int(asked["version"]) - 1]
            return httpx.Response(200, stream=httpx.ByteStream(content))
        return self._api(path.removeprefix("/rest/api/").split("/"), path, asked)

    def _api(self, parts: list[str], path: str, asked: Mapping[str, str]) -> httpx.Response:
        expand = set(asked.get("expand", "").split(","))
        match parts:
            case ["space"]:
                keys = [asked["spaceKey"]] if "spaceKey" in asked else list(self.spaces)
                lines = [self._space(key) for key in keys if key in self.spaces]
                return httpx.Response(200, json=self._cut(lines, asked, path))
            case ["content", "scan"]:
                assert asked["type"] == "page"
                pages = self._pages(asked.get("spaceKey"))
                lines = [self._page(entry, expand) for entry in pages]
                return httpx.Response(200, json=self._cut(lines, asked, path))
            case ["content", page, "child", "attachment"]:
                entry = self._there(page)
                if entry is None:
                    return _not_there()
                lines = [self._file(entry, name, expand) for name in entry.attachments]
                return httpx.Response(200, json=self._cut(lines, asked, path))
            case ["content", content]:
                entry = self._there(content)
                if entry is not None:
                    return httpx.Response(200, json=self._page(entry, expand))
                found = self._attachment(content) if content.startswith("att") else None
                if found is not None:
                    return httpx.Response(200, json=self._file(*found, expand))
                return _not_there()
        raise AssertionError(path)

    def _space(self, key: str) -> dict[str, Any]:
        kind = "personal" if key.startswith("~") else "global"
        return {"id": len(key), "key": key, "name": self.spaces[key], "type": kind}

    def _page(self, entry: Entry, expand: set[str]) -> dict[str, Any]:
        above: list[dict[str, Any]] = []
        parent = entry.parent
        while parent is not None:
            above.insert(0, {"id": parent, "title": self.entries[parent].title})
            parent = self.entries[parent].parent
        page: dict[str, Any] = {
            "id": entry.id,
            "type": "page",
            "title": entry.title,
            "_links": {"webui": f"/display/{entry.space}/{entry.id}"},
        }
        if "version" in expand:
            page["version"] = {
                "number": entry.version,
                "when": "2026-03-01T08:00:00.000+01:00",
                "by": _user(entry.changed_by[""]),
            }
        if "space" in expand:
            page["space"] = self._space(entry.space)
        if "ancestors" in expand:
            page["ancestors"] = above
        if "history" in expand:
            person = {"displayName": "Sample Person"}
            page["history"] = {"createdBy": person, "createdDate": "2026-02-05T08:00:00.000Z"}
        if "body.export_view" in expand:
            page["body"] = {
                "export_view": {"value": entry.text},
                "storage": {"value": entry.stored or entry.text},
            }
        if "children.attachment" in expand and self.brings_attachments:
            limit = self.brings_attachments
            inner = {it.removeprefix("children.attachment.") for it in expand}
            files = [self._file(entry, name, inner) for name in entry.attachments]
            page["children"] = {"attachment": {"results": files[:limit], "limit": limit}}
        return page

    def _file(self, entry: Entry, name: str, expand: set[str]) -> dict[str, Any]:
        versions = entry.attachments[name]
        file: dict[str, Any] = {
            "id": self._attachment_id(entry, name),
            "type": "attachment",
            "title": name,
            "extensions": {"mediaType": "made/up", "fileSize": len(versions[-1])},
            "_links": {"webui": f"/pages/viewpageattachments.action?pageId={entry.id}"},
        }
        if "version" in expand:
            when = "2026-03-01T08:00:00.000+01:00"
            person = _user(entry.changed_by[str(entry.numbers[name])])
            file["version"] = {"number": len(versions), "when": when, "by": person}
        return file


def _user(person: tuple[str, str]) -> dict[str, str]:
    return {"type": "known", "userKey": person[0], "displayName": person[1]}


def _not_there() -> httpx.Response:
    return httpx.Response(404, json={"errors": [{"status": 404, "title": "Not Found"}]})
