"""Every kind of remote source behind one face, for the tests that each connector has to pass.

A ``Remote`` holds files with plain names, and can be told what goes wrong next.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from typing import Any, ClassVar, Protocol

import httpx
import pytest

from nx_engine.modules.sources import connect
from nx_engine.modules.sources.connectors import smb_share
from nx_engine.modules.sources.connectors.smb import RefusedError, Status
from nx_engine.modules.sources.tests import (
    standin_azure,
    standin_confluence,
    standin_google,
    standin_google_drive,
    standin_s3,
    standin_sharepoint,
    standin_smb,
)

_SIGN_IN = {standin_google.TOKENS, standin_sharepoint.LOGIN}
_ASKED_SECONDS = 7


class Remote(ABC):
    kind: ClassVar[str]
    settings: ClassVar[dict[str, Any]]
    folder = ""
    """In front of each name, as the app shows it."""
    from_the_start = 0
    """So many documents are there before a test puts any."""
    names_people = False
    """Whether the service says who changed a file."""
    shows_pages = True
    """Whether ``lists`` counts each page of a long list."""

    def __init__(self) -> None:
        self.reads: list[str] = []
        """The files whose content the app has asked for, without those that it only tried."""
        self.lists = 0

    @property
    @abstractmethod
    def secrets(self) -> dict[str, str]: ...

    def work_as(self, key: str, name: str) -> None:
        """This person makes the next changes."""
        raise AssertionError(f"{self.kind} does not say who changed a file")

    # What people do there

    @abstractmethod
    def put(self, name: str, content: bytes) -> None:
        """A new file, or a new version of one."""

    @abstractmethod
    def delete(self, name: str) -> None: ...

    @abstractmethod
    def rename(self, old: str, new: str) -> None: ...

    # What goes wrong next

    @abstractmethod
    def be_busy(self) -> float:
        """Once. Gives back the seconds that the app has to wait at least."""

    @abstractmethod
    def stay_busy(self) -> None: ...

    @abstractmethod
    def break_off(self, name: str) -> None:
        """Once, in the middle of the file."""

    @abstractmethod
    def deny(self, name: str, *, now: bool = True) -> None: ...

    @abstractmethod
    def change_before_reading(self, name: str, content: bytes) -> None:
        """After the app has the list."""

    @abstractmethod
    def go_away(self, *, now: bool = True) -> None: ...

    @abstractmethod
    def cut_the_list(self) -> None:
        """The list ends before its end, and says that something is missing."""

    def answer(self, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"{self.kind} needs no HTTP")

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: B027
        """For what does not come through ``answer``."""


class _Answers(Protocol):
    def answer(self, request: httpx.Request) -> httpx.Response: ...


class _Half(httpx.SyncByteStream):
    def __init__(self, content: bytes) -> None:
        self._content = content

    def __iter__(self) -> Iterator[bytes]:
        yield self._content[: len(self._content) // 2]
        raise httpx.ReadError("made up")


class _HttpRemote(Remote):
    busy_status = 429
    page_size = 3

    def __init__(self, real: _Answers) -> None:
        super().__init__()
        self._real = real
        self._busy = 0
        self._breaks: set[str] = set()
        self._denied: set[str] = set()
        self._changes: dict[str, bytes] = {}
        self._is_away = False
        self._is_cut = False
        self.methods: set[str] = set()

    # What each service does in its own way

    @abstractmethod
    def _content_of(self, request: httpx.Request) -> str | None:
        """The name of the file whose content this question wants."""

    @abstractmethod
    def _is_list(self, request: httpx.Request) -> bool: ...

    @abstractmethod
    def _half_a_list(self) -> httpx.Response: ...

    @abstractmethod
    def _denial(self) -> httpx.Response: ...

    # The same for all

    def be_busy(self) -> float:
        self._busy = 1
        return _ASKED_SECONDS

    def stay_busy(self) -> None:
        self._busy = 1000

    def break_off(self, name: str) -> None:
        self._breaks.add(name)

    def deny(self, name: str, *, now: bool = True) -> None:
        (self._denied.add if now else self._denied.discard)(name)

    def change_before_reading(self, name: str, content: bytes) -> None:
        self._changes[name] = content

    def go_away(self, *, now: bool = True) -> None:
        self._is_away = now

    def cut_the_list(self) -> None:
        self._is_cut = True

    def answer(self, request: httpx.Request) -> httpx.Response:
        if self._is_away:
            raise httpx.ConnectTimeout("made up")
        if request.url.host in _SIGN_IN:
            return self._real.answer(request)
        self.methods.add(request.method)
        if self._busy:
            self._busy -= 1
            waits = {"Retry-After": str(_ASKED_SECONDS)}
            return httpx.Response(self.busy_status, headers=waits, text="made up")
        name = self._content_of(request)
        if name is None:
            if self._is_list(request):
                self.lists += 1
                if self._is_cut:
                    return self._half_a_list()
            return self._real.answer(request)
        if name in self._changes:
            self.put(name, self._changes.pop(name))
        if name in self._denied:
            return self._denial()
        answer = self._real.answer(request)
        if answer.status_code != httpx.codes.OK or "Range" in request.headers:
            return answer
        self.reads.append(name)
        if name in self._breaks:
            self._breaks.remove(name)
            return httpx.Response(200, stream=_Half(answer.read()))
        return answer


class SharePointRemote(_HttpRemote):
    kind = "sharepoint"
    names_people = True
    settings: ClassVar[dict[str, Any]] = {
        "site": standin_sharepoint.SITE,
        "tenant": standin_sharepoint.TENANT,
        "client_id": standin_sharepoint.CLIENT,
        "library": standin_sharepoint.DRIVE,
    }

    def __init__(self) -> None:
        self._site = standin_sharepoint.StandInSharePoint(page_size=self.page_size)
        super().__init__(self._site)

    @property
    def secrets(self) -> dict[str, str]:
        return {connect.CLIENT_SECRET: standin_sharepoint.SECRET}

    def work_as(self, key: str, name: str) -> None:
        self._site.person = (key, name)

    def put(self, name: str, content: bytes) -> None:
        known = self._id_of(name)
        if known is None:
            self._site.add(None, name, content)
        else:
            self._site.edit(known, content)

    def delete(self, name: str) -> None:
        self._site.delete(self._id_of(name) or "")

    def rename(self, old: str, new: str) -> None:
        self._site.rename(self._id_of(old) or "", new)

    def _id_of(self, name: str) -> str | None:
        there = (item for item in self._site.items.values() if not item.deleted)
        return next((item.id for item in there if item.name == name), None)

    def _content_of(self, request: httpx.Request) -> str | None:
        if request.url.host == standin_sharepoint.HOST:
            return self._site.items[request.url.params["file"]].name
        parts = request.url.path.split("/")
        return self._site.items[parts[5]].name if parts[-1] == "content" else None

    def _is_list(self, request: httpx.Request) -> bool:
        return request.url.path.endswith("/delta")

    def _half_a_list(self) -> httpx.Response:
        return httpx.Response(200, json={"value": []})

    def _denial(self) -> httpx.Response:
        error = {"code": "accessDenied", "message": "made up"}
        return httpx.Response(403, json={"error": error})


class _StoreRemote(_HttpRemote):
    """What the three object stores have in common: a file is a name and its content."""

    busy_status = 503
    between = "/"
    _real: Any

    def put(self, name: str, content: bytes) -> None:
        self._contents[name] = content
        self._real.put(name, content)

    def delete(self, name: str) -> None:
        del self._contents[name]
        self._real.delete(name)

    def rename(self, old: str, new: str) -> None:
        self.put(new, self._contents[old])
        self.delete(old)

    def __init__(self, real: Any) -> None:
        super().__init__(real)
        self._contents: dict[str, bytes] = {}

    def _content_of(self, request: httpx.Request) -> str | None:
        path = request.url.path
        found = (name for name in self._contents if path.endswith(f"{self.between}{name}"))
        return next(found, None)


class S3Remote(_StoreRemote):
    kind = "s3"
    settings: ClassVar[dict[str, Any]] = {
        "region": standin_s3.REGION, "key_id": "AKIAMADEUP", "bucket": standin_s3.BUCKET,
    }  # fmt: skip
    secrets = {connect.SECRET_KEY: "made-up"}  # noqa: RUF012

    def __init__(self) -> None:
        super().__init__(standin_s3.StandInS3())

    def answer(self, request: httpx.Request) -> httpx.Response:
        if self._is_list(request):
            size = str(min(int(request.url.params.get("max-keys", 1000)), self.page_size))
            url = request.url.copy_merge_params({"max-keys": size})
            request = httpx.Request("GET", url, headers=request.headers)
        return super().answer(request)

    def _is_list(self, request: httpx.Request) -> bool:
        return "list-type" in request.url.params

    def _half_a_list(self) -> httpx.Response:
        body = "<ListBucketResult><IsTruncated>true</IsTruncated></ListBucketResult>"
        return httpx.Response(200, text=body)

    def _denial(self) -> httpx.Response:
        return standin_s3.error(403, "AccessDenied", "Access Denied")


class AzureRemote(_StoreRemote):
    kind = "azure_blob"
    settings: ClassVar[dict[str, Any]] = {
        "account": standin_azure.ACCOUNT, "container": standin_azure.CONTAINER,
    }  # fmt: skip
    secrets = {connect.ACCOUNT_KEY: standin_azure.KEY}  # noqa: RUF012

    def __init__(self) -> None:
        super().__init__(standin_azure.StandInAzure(page_size=self.page_size))

    def _is_list(self, request: httpx.Request) -> bool:
        return bool(request.url.params.get("comp") == "list")

    def _half_a_list(self) -> httpx.Response:
        body = "<EnumerationResults><Blobs></Blobs></EnumerationResults>"
        return httpx.Response(200, text=body)

    def _denial(self) -> httpx.Response:
        return standin_azure.error(403, "AuthorizationPermissionMismatch", "made up")


class GoogleStorageRemote(_StoreRemote):
    kind = "google_storage"
    settings: ClassVar[dict[str, Any]] = {"bucket": standin_google.BUCKET}
    between = "/o/"

    def __init__(self) -> None:
        store = standin_google.StandInGoogleStorage()
        store.page_size = self.page_size
        super().__init__(store)

    @property
    def secrets(self) -> dict[str, str]:
        return {connect.KEY_FILE: standin_google.key_file()}

    def _is_list(self, request: httpx.Request) -> bool:
        return request.url.path.endswith("/o")

    def _half_a_list(self) -> httpx.Response:
        return httpx.Response(200, json={"nextPageToken": "again"})

    def _denial(self) -> httpx.Response:
        return standin_google.error(403, "forbidden", "made up")


class GoogleDriveRemote(_HttpRemote):
    kind = "google_drive"
    names_people = True
    settings: ClassVar[dict[str, Any]] = {"folder": standin_google_drive.SHARED}

    def __init__(self) -> None:
        self._drive = standin_google_drive.StandInGoogleDrive()
        self._drive.page_size = self.page_size
        super().__init__(self._drive)

    @property
    def secrets(self) -> dict[str, str]:
        return {connect.KEY_FILE: standin_google.key_file()}

    def work_as(self, key: str, name: str) -> None:
        self._drive.person = (key, name)

    def put(self, name: str, content: bytes) -> None:
        known = self._drive.find(name)
        if known is None:
            self._drive.add(name, content=content)
        else:
            self._drive.write(known, content)

    def delete(self, name: str) -> None:
        self._drive.files[self._drive.find(name) or ""]["trashed"] = True

    def rename(self, old: str, new: str) -> None:
        self._drive.files[self._drive.find(old) or ""]["name"] = new

    def _content_of(self, request: httpx.Request) -> str | None:
        if request.url.params.get("alt") != "media":
            return None
        return str(self._drive.files[request.url.path.rpartition("/")[2]]["name"])

    def _is_list(self, request: httpx.Request) -> bool:
        return request.url.path.endswith("/files")

    def _half_a_list(self) -> httpx.Response:
        return httpx.Response(200, json={"files": [], "nextPageToken": "again"})

    def _denial(self) -> httpx.Response:
        return standin_google.error(403, "insufficientFilePermissions", "made up")


class _ConfluenceRemote(_HttpRemote):
    """The files are attached to one page, which is a document too."""

    kind = "confluence"
    names_people = True
    folder = "Claims handling/Files/"
    from_the_start = 1
    secrets = {connect.TOKEN: standin_confluence.TOKEN}  # noqa: RUF012

    def __init__(self, wiki: standin_confluence.StandInConfluence) -> None:
        super().__init__(wiki)
        self._wiki = wiki
        wiki.page_size = self.page_size
        self._page = wiki.add("Files")

    def work_as(self, key: str, name: str) -> None:
        self._wiki.person = (key, name)

    def put(self, name: str, content: bytes) -> None:
        self._wiki.attach(self._page, name, content)

    def delete(self, name: str) -> None:
        del self._wiki.entries[self._page].attachments[name]

    def rename(self, old: str, new: str) -> None:
        self._wiki.rename(self._page, old, new)

    def _content_of(self, request: httpx.Request) -> str | None:
        path = request.url.path
        if request.url.host != standin_confluence.MEDIA and "/download" not in path:
            return None
        entry = self._wiki.entries[self._page]
        for name, number in entry.numbers.items():
            if f"att{self._page}0000{number}/" in path or path.endswith(f"/{name}"):
                return name
        return None

    def _is_list(self, request: httpx.Request) -> bool:
        return request.url.path.endswith(("/pages", "/attachments", "/scan", "/attachment"))

    def _half_a_list(self) -> httpx.Response:
        return httpx.Response(200, json={"results": [], "_links": {"next": "/x?cursor=1"}})

    def _denial(self) -> httpx.Response:
        return httpx.Response(403, json={"message": "made up"})


class ConfluenceCloudRemote(_ConfluenceRemote):
    settings: ClassVar[dict[str, Any]] = {
        "address": f"https://{standin_confluence.SITE}",
        "email": standin_confluence.EMAIL,
        "space": standin_confluence.SPACE,
    }

    def __init__(self) -> None:
        super().__init__(standin_confluence.StandInCloud())


class ConfluenceServerRemote(_ConfluenceRemote):
    settings: ClassVar[dict[str, Any]] = {
        "at": "inside",
        "address": f"https://{standin_confluence.SERVER}/confluence",
        "space": standin_confluence.SPACE,
    }
    shows_pages = False  # The files come along with their page.

    def __init__(self) -> None:
        super().__init__(standin_confluence.StandInServer())


class SmbRemote(Remote):
    kind = "smb"
    settings = standin_smb.SETTINGS
    secrets = {connect.PASSWORD: standin_smb.PASSWORD}  # noqa: RUF012
    shows_pages = False  # ``smb_share.py`` puts them together. See ``test_smb_server.py``.

    def __init__(self) -> None:
        self._server = standin_smb.StandInSmb()
        super().__init__()

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(smb_share, "connect", self._server.connect)

    @property
    def reads(self) -> list[str]:
        asked = (question.split(" ", 2) for question in self._server.asked)
        return [found[1] for found in asked if found[0] == "read" and found[2] == "0"]

    @reads.setter
    def reads(self, value: list[str]) -> None:
        self._server.asked.clear()

    def put(self, name: str, content: bytes) -> None:
        self._server.put(name, content)

    def delete(self, name: str) -> None:
        self._server.delete(name)

    def rename(self, old: str, new: str) -> None:
        self._server.move(old, new)

    def be_busy(self) -> float:
        self._server.before_connecting = [RefusedError(Status.TOO_MANY_SESSIONS)]
        return 1

    def stay_busy(self) -> None:
        self._server.is_down = True

    def break_off(self, name: str) -> None:
        self._server.breaks.append((name, 16))

    def deny(self, name: str, *, now: bool = True) -> None:
        if now:
            self._server.refused[name] = Status.ACCESS_DENIED
        else:
            del self._server.refused[name]

    def change_before_reading(self, name: str, content: bytes) -> None:
        self._server.changes[name] = content

    def go_away(self, *, now: bool = True) -> None:
        self._server.is_down = now

    def cut_the_list(self) -> None:
        self._server.breaks = [("", -1)] * 100


REMOTES: dict[str, Callable[[], Remote]] = {
    "sharepoint": SharePointRemote,
    "s3": S3Remote,
    "azure_blob": AzureRemote,
    "google_storage": GoogleStorageRemote,
    "google_drive": GoogleDriveRemote,
    "confluence_cloud": ConfluenceCloudRemote,
    "confluence_server": ConfluenceServerRemote,
    "smb": SmbRemote,
}
