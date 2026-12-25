"""A library in SharePoint Online, read through Microsoft Graph.

The list comes from the ``delta`` call: first every file, and later only what changed. It
gives each file an ID that stays the same when somebody renames or moves it. The choices and
the pages of Microsoft behind them are in ``docs/decisions/E08.2.md``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, ClassVar
from urllib.parse import quote, unquote, urlsplit

import httpx

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.archives import is_system_name
from nx_engine.modules.sources.connectors.base import (
    Access,
    ConnectionProblemError,
    ItemChangedError,
    ItemProblemError,
    Person,
    Place,
    PlaceKind,
    ReadStream,
    RemovedItem,
    Scan,
    SourceItem,
)
from nx_engine.modules.sources.connectors.microsoft import (
    GRAPH_HOST,
    GUIDE,
    Tokens,
)
from nx_engine.modules.sources.connectors.permissions import Known, Permissions, Who
from nx_engine.modules.sources.connectors.sharepoint_permissions import LibraryPermissions
from nx_engine.modules.sources.connectors.web import BearerAuth, Body, Breaks, Web, read_json
from nx_engine.modules.sources.problems import Problem

GRAPH = f"https://{GRAPH_HOST}/v1.0"
SERVICE = "Microsoft Graph"
GRAPH_SCOPES = (f"https://{GRAPH_HOST}/.default",)
#: Microsoft asks each app to say who made it, so that its administrators see who reads. See
#: https://learn.microsoft.com/sharepoint/dev/general-development/how-to-avoid-getting-throttled-or-blocked-in-sharepoint-online
USER_AGENT = "ISV|Nexgile|NxFineTuningApp/1.0"

#: Microsoft names this field for a file, and not for the list of changes.
_WITH_VERSION = ",publication"
_FIELDS = (
    "id,name,size,cTag,eTag,webUrl,createdBy,lastModifiedBy,createdDateTime,lastModifiedDateTime,file,folder,"
    f"package,root,deleted,malware,remoteItem,parentReference{_WITH_VERSION}"
)
#: SharePoint lists the versions with the newest one first.
_VERSIONS_LOOKED_AT = 500


@dataclass(frozen=True, slots=True)
class _Folder:
    parent: str | None
    name: str


class _TokenTooOldError(Exception):
    """Graph forgot the place in the list. Start from the beginning."""


class SharePointConnector:
    """Lists and reads one library, or one folder in it."""

    kind: ClassVar[str] = "sharepoint"

    def __init__(
        self,
        access: Access,
        tokens: Tokens,
        *,
        client_id: str,
        site: str,
        library: str | None,
        folder: str | None,
    ) -> None:
        self._access = access
        self._tokens = tokens
        self._client_id = client_id
        self._site = site
        self._library = library
        self._folder = folder
        self._web = Web(
            access,
            service=SERVICE,
            auth=BearerAuth(tokens, host=GRAPH_HOST, service=SERVICE),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            # The content of a file is at another address, and Graph only says where.
            follow_redirects=True,
        )
        self._looked_at: dict[str, str | None] = {}
        """Files that were asked for by themselves. The value is the older version to read,
        because the newest one is only a draft."""
        self._breaks = Breaks()

    def check(self) -> None:
        self._get(f"{self._library_url()}/{self._start()}", {"$select": "id,name,folder"})

    def list_items(self) -> Iterator[SourceItem]:
        for entry in self._everything(Scan(())):
            if isinstance(entry, SourceItem):
                yield entry

    def list_changes(self, marker: str | None) -> Scan:
        scan = Scan(())
        return scan.fill(self._changes(marker, scan))

    def refresh_item(self, item: SourceItem) -> SourceItem | None:
        response = self._web.get(self._item_url(item.id), {"$select": _FIELDS})
        if response.status_code == httpx.codes.NOT_FOUND:
            return None
        if response.is_error:
            raise ItemProblemError(_problem_of(response))
        found = read_json(response, SERVICE)
        if "deleted" in found:
            return None
        latest = _describe(found, item.path)
        self._looked_at[item.id] = None
        if latest.problem is None and latest.version_label is None:
            latest = self._published(latest)
        return latest

    @contextmanager
    def open_item(self, item: SourceItem) -> Iterator[ReadStream]:
        if item.version_label is None and item.id not in self._looked_at:
            # The list did not say which version is the published one. Ask for this file.
            raise ItemChangedError(item.path)
        older = self._looked_at.get(item.id)
        version = f"/versions/{quote(older, safe='')}" if older else ""
        address = f"{self._item_url(item.id)}{version}/content"
        with self._breaks.explained(item), self._web.stream(address) as response:
            if response.is_error:
                response.read()
                raise ItemProblemError(_problem_of(response))
            yield Body(response)

    def list_places(self, inside: str | None, search: str = "") -> Sequence[Place]:
        """Sites, then the libraries of a site, then folders."""
        if inside is None:
            return self._sites(search.strip())
        kind, _, rest = inside.partition("/")
        if kind == PlaceKind.SITE:
            return self._libraries(rest)
        library, _, folder = rest.partition("/")
        return self._folders(library, folder or None)

    def list_permissions(self, wanted: Mapping[str, str]) -> Iterator[tuple[str, Permissions]]:
        yield from self._permissions().read(wanted)

    def look_up(self, people: Sequence[Who]) -> Iterator[tuple[Who, Known]]:
        yield from self._permissions().look_up(people)

    def close(self) -> None:
        self._web.close()
        self._tokens.close()

    def _permissions(self) -> LibraryPermissions:
        return LibraryPermissions(
            self._web, api=GRAPH, library=self._library_url(), start=self._folder or "root"
        )

    # The list

    def _changes(self, marker: str | None, scan: Scan) -> Iterator[SourceItem | RemovedItem]:
        known = _Marker.read(marker, self._library, self._folder)
        if known is not None:
            try:
                entries, link = self._follow(known.link)
            except _TokenTooOldError:
                pass
            else:
                if known.learn(entries):
                    scan.full = False
                    yield from self._as_items(entries, known.folders)
                    scan.marker = known.write(link)
                    return
        yield from self._everything(scan)

    def _everything(self, scan: Scan) -> Iterator[SourceItem | RemovedItem]:
        scan.full = True
        entries, link = self._follow(f"{self._library_url()}/root/delta?$select={_FIELDS}")
        known = _Marker(self._library, self._folder, link, {})
        known.learn(entries)
        for entry in self._as_items(entries, known.folders):
            if isinstance(entry, SourceItem):
                yield entry
        scan.marker = known.write(link)

    def _follow(self, url: str) -> tuple[dict[str, dict[str, Any]], str]:
        """All pages from here on. The same file can come twice, and the last one counts."""
        entries: dict[str, dict[str, Any]] = {}
        while True:
            self._access.stop_if_asked()
            response = self._web.get(url)
            if response.status_code == httpx.codes.GONE:
                raise _TokenTooOldError
            if response.status_code == httpx.codes.BAD_REQUEST and _WITH_VERSION in url:
                url = url.replace(_WITH_VERSION, "")
                continue
            page = self._checked(response)
            for value in page.get("value", ()):
                entries.pop(value["id"], None)
                entries[value["id"]] = value
            self._access.found(sum("file" in value for value in entries.values()))
            link = page.get("@odata.deltaLink")
            if link:
                return entries, str(link)
            following = page.get("@odata.nextLink")
            if not following or following == url:
                # Without the end of the list, missing files would look deleted.
                raise ConnectionProblemError(
                    f"{SERVICE} ended the list of files too early.",
                    "Sync again. If this happens again, ask your administrator to look at the "
                    "service health of SharePoint.",
                    code="answer_not_understood",
                )
            url = str(following)

    def _as_items(
        self, entries: Mapping[str, dict[str, Any]], folders: dict[str, _Folder]
    ) -> Iterator[SourceItem | RemovedItem]:
        for value in entries.values():
            if "folder" in value or "root" in value:
                continue
            if "deleted" in value:
                yield RemovedItem(value["id"])
                continue
            path = self._path_of(value, folders)
            yield RemovedItem(value["id"]) if path is None else _describe(value, path)

    def _path_of(self, value: Mapping[str, Any], folders: dict[str, _Folder]) -> str | None:
        """The names of the folders down to this file. ``None`` when it is not in the chosen
        folder."""
        parts = [_name(value)]
        parent = _parent(value)
        passed = set[str]()
        while parent is not None and parent != self._folder and parent not in passed:
            passed.add(parent)
            if parent not in folders:
                folders[parent] = self._ask_for_folder(parent)
            folder = folders[parent]
            if folder.parent is None:
                break
            parts.append(folder.name)
            parent = folder.parent
        if self._folder is not None and parent != self._folder:
            return None
        return "/".join(reversed(parts))

    def _ask_for_folder(self, folder_id: str) -> _Folder:
        """A folder that the list did not name, for example because the app may not see it."""
        response = self._web.get(
            self._item_url(folder_id), {"$select": "id,name,root,parentReference"}
        )
        if response.is_error:
            return _Folder(None, "")
        return _as_folder(read_json(response, SERVICE))

    # One file

    def _published(self, item: SourceItem) -> SourceItem:
        """Finds the newest published version. SharePoint numbers those 1.0, 2.0 and so on, and
        a draft gets the numbers in between."""
        response = self._web.get(
            f"{self._item_url(item.id)}/versions",
            {"$select": "id,publication", "$top": str(_VERSIONS_LOOKED_AT)},
        )
        if response.is_error:
            raise ItemProblemError(_problem_of(response))
        versions = read_json(response, SERVICE).get("value", [])
        labels = [str(version.get("id", "")) for version in versions]
        if not labels:
            return item
        published = next((label for label in labels if not _is_draft(label)), None)
        if published is None:
            return replace(item, problem=problems.not_published())
        self._looked_at[item.id] = published if published != labels[0] else None
        return replace(item, version_label=published)

    # The places

    def _sites(self, search: str) -> list[Place]:
        if search and "/" not in search and ".sharepoint." not in search:
            response = self._web.get(f"{GRAPH}/sites", {"search": search})
            if response.status_code == httpx.codes.FORBIDDEN:
                raise ConnectionProblemError(
                    "The app may only read the sites that your administrator chose, so it "
                    "cannot search.",
                    "Enter the address of the site, for example "
                    "https://contoso.sharepoint.com/sites/Claims.",
                    code="search_not_allowed",
                )
            return [_as_site(site) for site in self._checked(response).get("value", [])]
        return [_as_site(self._get(self._site_url(search or self._site)))]

    def _libraries(self, site_id: str) -> list[Place]:
        found = self._pages(
            f"{GRAPH}/sites/{quote(site_id, safe=',')}/drives", {"$select": "id,name,webUrl"}
        )
        return [
            Place(
                id=f"{PlaceKind.LIBRARY}/{drive['id']}",
                kind=PlaceKind.LIBRARY,
                name=str(drive.get("name", "")),
                settings={"library": drive["id"], "folder": None},
            )
            for drive in found
        ]

    def _folders(self, library: str, folder: str | None) -> list[Place]:
        start = f"items/{quote(folder, safe='')}" if folder else "root"
        found = self._pages(
            f"{GRAPH}/drives/{quote(library, safe='')}/{start}/children",
            {"$select": "id,name,folder"},
        )
        places = [
            Place(
                id=f"{PlaceKind.FOLDER}/{library}/{child['id']}",
                kind=PlaceKind.FOLDER,
                name=str(child.get("name", "")),
                settings={"library": library, "folder": child["id"]},
            )
            for child in found
            if "folder" in child
        ]
        return sorted(places, key=lambda place: place.name.casefold())

    def _pages(self, url: str, params: Mapping[str, str]) -> Iterator[dict[str, Any]]:
        page = self._get(url, params)
        while True:
            yield from page.get("value", [])
            following = page.get("@odata.nextLink")
            if not following:
                return
            page = self._get(str(following))

    # The questions to Graph

    def _get(self, url: str, params: Mapping[str, str] | None = None) -> dict[str, Any]:
        return self._checked(self._web.get(url, params))

    def _checked(self, response: httpx.Response) -> dict[str, Any]:
        """The answer to a question about the whole source."""
        if response.is_success:
            return read_json(response, SERVICE)
        code, message = _error_of(response)
        if response.status_code in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            raise not_allowed(self._client_id, self._site)
        if response.status_code == httpx.codes.NOT_FOUND:
            raise ConnectionProblemError(
                f"SharePoint has no such site, library or folder at {self._site}.",
                "Check the address, or choose the library again.",
                code="place_not_found",
            )
        raise ConnectionProblemError(
            f"{SERVICE} did not answer the question (status {response.status_code}, {code}). It "
            f"says: {message}",
            "Try again later. If this happens again, show this message to your administrator.",
            code="refused",
        )

    def _library_url(self) -> str:
        if self._library is None:
            raise ConnectionProblemError(
                "No library is chosen for this source yet.",
                "Open the source and choose a library or a folder.",
                code="no_place",
            )
        return f"{GRAPH}/drives/{quote(self._library, safe='')}"

    def _start(self) -> str:
        return f"items/{quote(self._folder, safe='')}" if self._folder else "root"

    def _item_url(self, item_id: str) -> str:
        return f"{self._library_url()}/items/{quote(item_id, safe='')}"

    @staticmethod
    def _site_url(address: str) -> str:
        """By its address, or by its ID, which is a name and two numbers with commas."""
        if address.count(",") == 2 and "/" not in address:
            return f"{GRAPH}/sites/{quote(address, safe=',')}"
        parts = urlsplit(address if "://" in address else f"https://{address}")
        names = [name for name in unquote(parts.path).split("/") if name]
        # A site is at /sites/name or /teams/name. What follows is a page or a library in it.
        path = "/".join(quote(name, safe="") for name in names[:2])
        if not names or names[0].casefold() not in {"sites", "teams"}:
            return f"{GRAPH}/sites/{parts.hostname}"
        return f"{GRAPH}/sites/{parts.hostname}:/{path}"


@dataclass(slots=True)
class _Marker:
    """Where the list stopped, and every folder of the library.

    A list of changes names a file and the ID of its folder, and not the path. It says nothing
    about the files in a folder that got another name.
    """

    library: str | None
    folder: str | None
    link: str
    folders: dict[str, _Folder]

    @classmethod
    def read(cls, text: str | None, library: str | None, folder: str | None) -> _Marker | None:
        if text is None:
            return None
        kept = json.loads(text)
        if (kept["library"], kept["folder"]) != (library, folder):
            return None
        folders = {id_: _Folder(*entry) for id_, entry in kept["folders"].items()}
        return cls(library, folder, kept["link"], folders)

    def write(self, link: str) -> str:
        folders = {id_: [entry.parent, entry.name] for id_, entry in self.folders.items()}
        return json.dumps(
            {"library": self.library, "folder": self.folder, "link": link, "folders": folders}
        )

    def learn(self, entries: Mapping[str, dict[str, Any]]) -> bool:
        """Takes the folders from a list. ``False`` when files can have another path, or be gone,
        without being named themselves. Then only the whole list tells."""
        named = dict[str, int]()
        for value in entries.values():
            parent = _parent(value)
            if parent is not None and "deleted" not in value:
                named[parent] = named.get(parent, 0) + 1
        complete = True
        for id_, value in entries.items():
            if "folder" not in value and "root" not in value and id_ not in self.folders:
                continue
            if "deleted" in value:
                complete = complete and self.folders.pop(id_, None) is None
                continue
            found = _as_folder(value)
            before = self.folders.get(id_)
            if before is None:
                # A new folder brings its files along. One that came back may not name them.
                inside = value.get("folder", {}).get("childCount", 0)
                complete = complete and inside <= named.get(id_, 0)
            else:
                complete = complete and before == found
            self.folders[id_] = found
        return complete


def _describe(value: Mapping[str, Any], path: str) -> SourceItem:
    publication = value.get("publication") or {}
    label = str(publication.get("versionId") or "") or None
    size = value.get("size")
    return SourceItem(
        id=value["id"],
        path=path,
        size=size,
        # The cTag changes only with the content. Some kinds of file have none.
        version=value.get("cTag") or value.get("eTag"),
        created_at=_time(value.get("createdDateTime")),
        modified_at=_time(value.get("lastModifiedDateTime")),
        author=((value.get("createdBy") or {}).get("user") or {}).get("displayName"),
        changed_by=_person(value.get("lastModifiedBy") or {}),
        url=value.get("webUrl"),
        version_label=label if label and not _is_draft(label) else None,
        problem=_problem(value, path, size, str(publication.get("level") or "")),
    )


def _person(identities: Mapping[str, Any]) -> Person | None:
    """A person, or an app that changed the file by itself."""
    found = identities.get("user") or identities.get("application") or {}
    name = str(found.get("displayName") or found.get("email") or "")
    key = str(found.get("id") or found.get("email") or name)
    return Person(key, name or key) if key else None


def _problem(value: Mapping[str, Any], path: str, size: int | None, level: str) -> Problem | None:
    if "remoteItem" in value:
        return problems.link_outside()
    if "file" not in value:
        what = str((value.get("package") or {}).get("type") or "a package")
        return problems.unsupported(
            "a notebook of OneNote" if what.casefold() == "onenote" else what,
            "Export it as PDF at the source, or exclude it.",
        )
    if is_system_name(path.rpartition("/")[2]):
        return problems.system_file()
    if "malware" in value:
        return problems.infected()
    if level.casefold() == "checkout":
        return problems.checked_out()
    return problems.empty() if size == 0 else None


def not_allowed(client_id: str, site: str | None = None) -> ConnectionProblemError:
    """Says exactly what to ask for, because the user cannot give it."""
    place = f" {site}" if site else ""
    return ConnectionProblemError(
        f"Your administrator has not allowed the app to read this site{place}.",
        f"Ask for two things for the app registration {client_id}: the Microsoft Graph "
        "permission “Sites.Selected” with admin consent, and the role “read” on the site"
        f"{place}. {GUIDE}",
        code="not_allowed",
    )


def _problem_of(response: httpx.Response) -> Problem:
    """Why Graph did not give out one file. The other files continue."""
    code, message = _error_of(response)
    status = response.status_code
    if status in {httpx.codes.NOT_FOUND, httpx.codes.GONE}:
        return problems.gone()
    if status == httpx.codes.LOCKED or "locked" in code.casefold():
        return problems.checked_out() if "checked out" in message.casefold() else problems.locked()
    if "archive" in f"{code} {message}".casefold():
        return problems.archived()
    if "malware" in code.casefold() or "virus" in code.casefold():
        return problems.infected()
    if status in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
        return problems.no_permission()
    return problems.refused_by_source(f"status {status}{f', {code}' if code else ''}")


def _error_of(response: httpx.Response) -> tuple[str, str]:
    try:
        error = response.json()["error"]
        return str(error.get("code", "")), str(error.get("message", ""))[:300]
    except (ValueError, KeyError, TypeError, AttributeError):
        return "", ""


def _as_site(site: Mapping[str, Any]) -> Place:
    name = str(site.get("displayName") or site.get("name") or "")
    address = str(site.get("webUrl", ""))
    return Place(
        id=f"{PlaceKind.SITE}/{site['id']}", kind=PlaceKind.SITE, name=f"{name} ({address})"
    )


def _as_folder(value: Mapping[str, Any]) -> _Folder:
    return _Folder(None if "root" in value else _parent(value), _name(value))


def _parent(value: Mapping[str, Any]) -> str | None:
    return (value.get("parentReference") or {}).get("id")


def _name(value: Mapping[str, Any]) -> str:
    """A name in SharePoint can hold no slash, but it comes from outside."""
    return str(value.get("name") or value["id"]).replace("/", "_")


def _is_draft(label: str) -> bool:
    _, dot, minor = label.partition(".")
    return bool(dot) and minor.strip("0") != ""


def _time(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None
