"""How a Confluence is asked that a company runs itself (Data Center, before that Server):
https://developer.atlassian.com/server/confluence/rest/
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, Sequence
from typing import Any
from urllib.parse import quote

from nx_engine.modules.sources.connectors.base import Person
from nx_engine.modules.sources.connectors.confluence import (
    Attachment,
    Page,
    PageBody,
    Questions,
    Space,
    as_time,
)
from nx_engine.modules.sources.connectors.confluence_permissions import ServerPermissions
from nx_engine.modules.sources.connectors.permissions import Known, Who
from nx_engine.modules.sources.connectors.web import Web

_ON_A_PAGE = "100"
"""The server gives less when it has a lower limit of its own."""
_ATTACHMENT = "version,history"
_PAGE = "version,history,space,ancestors"
_WITH_ATTACHMENTS = "children.attachment,children.attachment.version,children.attachment.history"
_PERMISSIONS = (
    "space,ancestors,restrictions.read.restrictions.user,restrictions.read.restrictions.group"
)
_TOO_OLD = "The app needs Confluence 7.18 or newer."


class ServerApi:
    def __init__(self, web: Web, *, address: str) -> None:
        """``address`` is such as https://wiki.company.example/confluence."""
        self._address = address
        self._api = f"{address}/rest/api"
        rights = "“Personal access tokens” in the settings of your profile in Confluence"
        self._questions = Questions(web, rights=rights, too_old=_TOO_OLD)

    def spaces(self, key: str = "") -> Iterator[Space]:
        question = {"limit": _ON_A_PAGE, "status": "current", **({"spaceKey": key} if key else {})}
        for found in self._questions.pages(f"{self._api}/space", question):
            for space in found:
                yield _as_space(space)

    def try_out(self, space: Space | None) -> None:
        self._questions.ask(f"{self._api}/content/scan", self._scan(space, "1"))

    def pages(self, space: Space | None) -> Sequence[Page]:
        url, question = f"{self._api}/content/scan", self._scan(space, _ON_A_PAGE)
        every = (
            self._as_page(entry)
            for found in self._questions.pages(url, question)
            for entry in found
        )
        return [
            page
            for page in every
            if space is not None or page.space is None or not page.space.is_personal
        ]

    def page(self, page: str) -> Page | None:
        found = self._questions.ask_for_one(self._one(page), {"expand": _PAGE})
        return None if found is None else self._as_page(found)

    def body(self, page: str) -> PageBody | None:
        expand = "version,body.export_view,body.storage"
        found = self._questions.ask_for_one(self._one(page), {"expand": expand})
        if found is None:
            return None
        body = found.get("body") or {}
        shown, stored = (
            str((body.get(form) or {}).get("value") or "") for form in ("export_view", "storage")
        )
        return PageBody(_version(found), shown, stored)

    def attachments(self, pages: Collection[str]) -> Iterator[Attachment]:
        for page in pages:
            url = f"{self._one(page)}/child/attachment"
            question = {"limit": _ON_A_PAGE, "expand": _ATTACHMENT}
            for found in self._questions.pages(url, question):
                for entry in found:
                    yield self._as_attachment(entry, page)

    def attachment(self, page: str, attachment: str) -> Attachment | None:
        found = self._questions.ask_for_one(self._one(attachment), {"expand": _ATTACHMENT})
        return None if found is None else self._as_attachment(found, page)

    def download(self, found: Attachment) -> str:
        page, name = quote(found.page, safe=""), quote(found.name, safe="")
        return f"{self._address}/download/attachments/{page}/{name}?version={quote(found.version)}"

    def permissions(self, space: Space | None) -> ServerPermissions:
        question = {**self._scan(space, _ON_A_PAGE), "expand": _PERMISSIONS}
        entries = {
            str(entry["id"]): entry
            for found in self._questions.pages(f"{self._api}/content/scan", question)
            for entry in found
        }
        return ServerPermissions(self._questions, api=self._api, entries=entries)

    def look_up(self, people: Sequence[Who]) -> Iterator[tuple[Who, Known]]:
        """The server names the members without an address, so they would lead to nobody."""
        yield from ()

    def close(self) -> None:
        """Holds nothing open."""

    # Inside

    @staticmethod
    def _scan(space: Space | None, limit: str) -> dict[str, str]:
        return {
            "type": "page",
            "status": "current",
            "limit": limit,
            "expand": f"{_PAGE},{_WITH_ATTACHMENTS}",
            **({"spaceKey": space.key} if space else {}),
        }

    def _one(self, content: str) -> str:
        return f"{self._api}/content/{quote(content, safe='')}"

    def _as_page(self, entry: Mapping[str, Any]) -> Page:
        history = entry.get("history") or {}
        page = str(entry["id"])
        return Page(
            id=page,
            title=str(entry.get("title") or page),
            version=_version(entry),
            space=_as_space(entry["space"]) if entry.get("space") else None,
            above=tuple(str(it.get("title") or "") for it in entry.get("ancestors") or ()),
            created_at=as_time(history.get("createdDate")),
            modified_at=as_time((entry.get("version") or {}).get("when")),
            author=(history.get("createdBy") or {}).get("displayName"),
            changed_by=_person((entry.get("version") or {}).get("by") or {}),
            url=self._shown_at(entry),
            attachments=self._brought_along(entry, page),
        )

    def _brought_along(self, entry: Mapping[str, Any], page: str) -> list[Attachment] | None:
        """The attachments that came with the page. Only if they are complete."""
        found = (entry.get("children") or {}).get("attachment") or {}
        entries = found.get("results")
        if (
            entries is None
            or (found.get("_links") or {}).get("next")
            or len(entries) >= int(found.get("limit") or 1)
            or not all(_version(it) for it in entries)
        ):
            return None
        return [self._as_attachment(it, page) for it in entries]

    def _as_attachment(self, entry: Mapping[str, Any], page: str) -> Attachment:
        size = (entry.get("extensions") or {}).get("fileSize")
        history = entry.get("history") or {}
        return Attachment(
            id=str(entry["id"]),
            page=page,
            name=str(entry.get("title") or entry["id"]),
            version=_version(entry),
            size=size if isinstance(size, int) else None,
            created_at=as_time((entry.get("version") or {}).get("when")),
            author=(history.get("createdBy") or {}).get("displayName"),
            changed_by=_person((entry.get("version") or {}).get("by") or {}),
            url=self._shown_at(entry),
        )

    def _shown_at(self, entry: Mapping[str, Any]) -> str | None:
        link = (entry.get("_links") or {}).get("webui")
        return f"{self._address}{link}" if link else None


def _as_space(space: Mapping[str, Any]) -> Space:
    key = str(space["key"])
    name = str(space.get("name") or key)
    return Space(str(space.get("id") or key), key, name, space.get("type") == "personal")


def _version(entry: Mapping[str, Any]) -> str:
    return str((entry.get("version") or {}).get("number") or "")


def _person(user: Mapping[str, Any]) -> Person | None:
    """Somebody who did not sign in has no key and no user name."""
    key = str(user.get("userKey") or user.get("username") or "")
    return Person(key, str(user.get("displayName") or key)) if key else None
