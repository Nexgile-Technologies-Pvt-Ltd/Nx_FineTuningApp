"""How Confluence Cloud is asked. It has its own language, the REST API v2:
https://developer.atlassian.com/cloud/confluence/rest/v2/
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, Sequence
from itertools import islice
from typing import Any
from urllib.parse import quote

from nx_engine.modules.sources.connectors.base import (
    ConnectionProblemError,
    ItemProblemError,
    Person,
)
from nx_engine.modules.sources.connectors.confluence import (
    Attachment,
    Page,
    PageBody,
    Questions,
    Space,
    as_time,
)
from nx_engine.modules.sources.connectors.confluence_permissions import CloudPermissions
from nx_engine.modules.sources.connectors.permissions import Known, Who
from nx_engine.modules.sources.connectors.web import Web

GATEWAY = "api.atlassian.com"
"""Where a token with scopes is taken. One without them is taken by the site itself."""
MEDIA_HOST = "api.media.atlassian.com"
"""Where the content of the attachments is."""
SCOPES = (
    "read:space:confluence",
    "read:page:confluence",
    "read:folder:confluence",
    "read:attachment:confluence",
    "readonly:content.attachment:confluence",
)
_CURRENT = {"status": "current", "limit": "250"}


class CloudApi:
    def __init__(self, web: Web, *, site: str, with_scopes: bool) -> None:
        """``site`` is such as https://company.atlassian.net."""
        self._site = site
        self._with_scopes = with_scopes
        rights = f"the scopes {', '.join(SCOPES)}" if with_scopes else "no scopes"
        self._questions = Questions(web, rights=rights)
        self._address = "" if with_scopes else f"{site}/wiki"

    def spaces(self, key: str = "") -> Iterator[Space]:
        question = {**_CURRENT, **({"keys": key} if key else {})}
        for found in self._questions.pages(self._url("spaces"), question):
            for space in found:
                yield Space(
                    str(space["id"]),
                    str(space["key"]),
                    str(space.get("name") or space["key"]),
                    space.get("type") == "personal",
                )

    def try_out(self, space: Space | None) -> None:
        inside = f"spaces/{quote(space.id)}/pages" if space else "pages"
        one = {"limit": "1"}
        for page in self._questions.ask(self._url(inside), one).get("results", ()):
            self._questions.ask(self._url(f"pages/{quote(str(page['id']))}/attachments"), one)

    def pages(self, space: Space | None) -> Sequence[Page]:
        spaces, entries = self._listed(space)
        above: dict[str, tuple[str, ...]] = {}
        folders: dict[str, Mapping[str, Any]] = {}
        return [
            self._as_page(
                entry, spaces[str(entry["spaceId"])], self._above(entry, entries, folders, above)
            )
            for entry in entries.values()
        ]

    def _listed(
        self, space: Space | None
    ) -> tuple[Mapping[str, Space], Mapping[str, Mapping[str, Any]]]:
        """The spaces and their pages, by their ID."""
        if space is not None:
            spaces = {space.id: space}
            url = self._url(f"spaces/{quote(space.id)}/pages")
        else:
            spaces = {it.id: it for it in self.spaces() if not it.is_personal}
            url = self._url("pages")
        entries = {
            str(entry["id"]): entry
            for found in self._questions.pages(url, _CURRENT)
            for entry in found
            if str(entry.get("spaceId")) in spaces
        }
        return spaces, entries

    def page(self, page: str) -> Page | None:
        found = self._questions.ask_for_one(self._url(f"pages/{quote(page)}"))
        if found is None or found.get("status") != "current":
            return None
        return self._as_page(found, None, ())

    def body(self, page: str) -> PageBody | None:
        bodies: list[str] = []
        versions: set[str] = set()
        # One form for each question is what this API gives.
        for form in ("export_view", "storage"):
            found = self._questions.ask_for_one(
                self._url(f"pages/{quote(page)}"), {"body-format": form}
            )
            if found is None or found.get("status") != "current":
                return None
            versions.add(_version(found))
            bodies.append(str(((found.get("body") or {}).get(form) or {}).get("value") or ""))
        return PageBody("/".join(sorted(versions)), *bodies)

    def attachments(self, pages: Collection[str]) -> Iterator[Attachment]:
        """One list for the whole site is quick when most of its pages are wanted, and slow for
        a small space in a large site. So the app asks for the list as often as there are pages,
        and then for each page."""
        wanted = set(pages)
        if not wanted:
            return
        every = self._questions.pages(self._url("attachments"), _CURRENT)
        found = list(islice(every, len(wanted)))
        if next(every, None) is None:
            for entries in found:
                for entry in entries:
                    if str(entry.get("pageId")) in wanted:
                        yield self._as_attachment(entry, str(entry["pageId"]))
            return
        for page in pages:
            url = self._url(f"pages/{quote(page)}/attachments")
            for entries in self._questions.pages(url, _CURRENT):
                for entry in entries:
                    yield self._as_attachment(entry, page)

    def attachment(self, page: str, attachment: str) -> Attachment | None:
        found = self._questions.ask_for_one(self._url(f"attachments/{quote(attachment)}"))
        if found is None or found.get("status") != "current":
            return None
        return self._as_attachment(found, page)

    def download(self, found: Attachment) -> str:
        page, attachment = quote(found.page, safe=""), quote(found.id, safe="")
        return (
            f"{self._start()}/rest/api/content/{page}/child/attachment/{attachment}/download"
            f"?version={quote(found.version)}"
        )

    def permissions(self, space: Space | None) -> CloudPermissions:
        return CloudPermissions(
            self._questions, address=self._start(), entries=self._listed(space)[1]
        )

    def look_up(self, people: Sequence[Who]) -> Iterator[tuple[Who, Known]]:
        asks = CloudPermissions(self._questions, address=self._start(), entries={})
        yield from asks.look_up(people)

    def close(self) -> None:
        """Holds nothing open."""

    # Inside

    def _url(self, path: str) -> str:
        return f"{self._start()}/api/v2/{path}"

    def _start(self) -> str:
        if not self._address:
            answer = self._questions.ask(f"{self._site}/_edge/tenant_info")
            cloud = str(answer.get("cloudId") or "")
            if not cloud:
                raise ConnectionProblemError(
                    "There is no Confluence at this address.",
                    "Compare the address with the one in your browser.",
                    code="place_not_found",
                )
            self._address = f"https://{GATEWAY}/ex/confluence/{quote(cloud, safe='')}/wiki"
        return self._address

    def _above(
        self,
        entry: Mapping[str, Any],
        pages: Mapping[str, Mapping[str, Any]],
        folders: dict[str, Mapping[str, Any]],
        known: dict[str, tuple[str, ...]],
    ) -> tuple[str, ...]:
        """The titles above. The way ends where the app may not look, or at a whiteboard."""
        way: list[str] = []
        titles: dict[str, str] = {}
        start: tuple[str, ...] = ()
        while parent := str(entry.get("parentId") or ""):
            if parent in known:
                start = known[parent]
                break
            if parent in titles:
                break
            if entry.get("parentType") == "folder":
                if parent not in folders:
                    folders[parent] = self._folder(parent)
                entry = folders[parent]
            else:
                entry = pages.get(parent, {})
            if not entry:
                break
            titles[parent] = str(entry.get("title") or parent)
            way.append(parent)
        for step in reversed(way):
            start = known[step] = (*start, titles[step])
        return start

    def _folder(self, folder: str) -> Mapping[str, Any]:
        try:
            return self._questions.ask_for_one(self._url(f"folders/{quote(folder)}")) or {}
        except ItemProblemError:
            return {}

    def _as_page(
        self, entry: Mapping[str, Any], space: Space | None, above: tuple[str, ...]
    ) -> Page:
        return Page(
            id=str(entry["id"]),
            title=str(entry.get("title") or entry["id"]),
            version=_version(entry),
            space=space,
            above=above,
            created_at=as_time(entry.get("createdAt")),
            changed_by=_person(entry),
            modified_at=as_time((entry.get("version") or {}).get("createdAt")),
            url=self._shown_at(entry),
        )

    def _as_attachment(self, entry: Mapping[str, Any], page: str) -> Attachment:
        size = entry.get("fileSize")
        return Attachment(
            id=str(entry["id"]),
            page=page,
            name=str(entry.get("title") or entry["id"]),
            version=_version(entry),
            size=size if isinstance(size, int) else None,
            changed_by=_person(entry),
            created_at=as_time((entry.get("version") or {}).get("createdAt")),
            url=self._shown_at(entry),
        )

    def _shown_at(self, entry: Mapping[str, Any]) -> str | None:
        link = (entry.get("_links") or {}).get("webui")
        return f"{self._site}/wiki{link}" if link else None


def _version(entry: Mapping[str, Any]) -> str:
    return str((entry.get("version") or {}).get("number") or "")


def _person(entry: Mapping[str, Any]) -> Person | None:
    """Only the ID. The names can only be asked for with a POST, and our connection to a source
    can only send GET (SRC-7)."""
    key = str((entry.get("version") or {}).get("authorId") or "")
    return Person(key, f"Atlassian account {key}") if key else None
