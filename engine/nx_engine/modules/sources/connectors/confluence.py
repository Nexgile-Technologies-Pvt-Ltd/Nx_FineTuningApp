"""Confluence: the pages of a space with their attachments, from the cloud or an own server.

A page has no file. The app takes the page as Confluence shows it, with included pages and the
text of its macros, and keeps it as a web page. ``confluence_cloud.py`` and
``confluence_server.py`` say how each of the two is asked. The choices and the pages of
Atlassian behind them are in ``docs/decisions/E08.8.md``.
"""

from __future__ import annotations

import base64
import html
import io
import json
import re
from collections import defaultdict
from collections.abc import Callable, Collection, Generator, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, ClassVar, Protocol
from urllib.parse import parse_qsl, quote, unquote, urlsplit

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
    Scan,
    SourceItem,
)
from nx_engine.modules.sources.connectors.confluence_permissions import (
    PagePermissions,
    PermissionApi,
)
from nx_engine.modules.sources.connectors.permissions import Known, Permissions, Who
from nx_engine.modules.sources.connectors.web import Body, Breaks, Web, read_json
from nx_engine.modules.sources.marks import not_read_mark
from nx_engine.modules.sources.problems import Problem

SERVICE = "Confluence"
ALL_SPACES = "*"
_MACRO = re.compile(r"<ac:(?:structured-macro|macro)\b[^>]*\bac:name=\"([^\"]{1,200})\"")
_ERROR = re.compile(r"<(?:div|span|p)\b[^>]*\bclass=\"(?:[^\"]*\s)?error(?:\s[^\"]*)?\"")
#: Macros that Confluence itself turns into text, a list or a frame around text. See
#: https://support.atlassian.com/confluence-cloud/docs/what-are-macros/
SHOWN_MACROS = frozenset(
    {
        *("anchor", "attachments", "blog-posts", "change-history", "children", "code", "column"),
        *("content-report-table", "contentbylabel", "contributors", "contributors-summary"),
        *("create-from-template", "details", "detailssummary", "excerpt", "excerpt-include"),
        *("expand", "include", "index", "info", "labels", "listlabels", "loremipsum"),
        *("multimedia", "navmap", "noformat", "note", "pagetree", "pagetreesearch", "panel"),
        *("popular-labels", "profile", "profile-picture", "quote", "recently-updated"),
        *("related-labels", "section", "space-attachments", "space-details", "status"),
        *("tasks-report-macro", "tip", "toc", "toc-zone", "view-file", "viewdoc", "viewpdf"),
        *("viewppt", "viewxls", "warning"),
    }
)
CONFLUENCE_ERROR = "Confluence could not show it"


@dataclass(frozen=True, slots=True)
class Space:
    id: str
    key: str
    name: str
    is_personal: bool = False


@dataclass(frozen=True, slots=True)
class Attachment:
    id: str
    page: str
    name: str
    version: str
    size: int | None = None
    created_at: datetime | None = None
    author: str | None = None
    changed_by: Person | None = None
    url: str | None = None


@dataclass(frozen=True, slots=True)
class Page:
    id: str
    title: str
    version: str
    space: Space | None
    above: tuple[str, ...] = ()
    """The titles from the top of the space down to the one above this page."""
    created_at: datetime | None = None
    modified_at: datetime | None = None
    author: str | None = None
    changed_by: Person | None = None
    url: str | None = None
    attachments: Sequence[Attachment] | None = None
    """``None`` when they have to be asked for."""


@dataclass(frozen=True, slots=True)
class PageBody:
    version: str
    shown: str
    """As a reader sees it."""
    stored: str
    """As its author wrote it, with the names of the macros."""


class Api(Protocol):
    """How one of the two kinds of Confluence is asked."""

    def spaces(self, key: str = "") -> Iterator[Space]:
        """The spaces that the app may see, or the one with this key."""
        ...

    def try_out(self, space: Space | None) -> None:
        """Asks for the first page and its attachments, so a missing right shows early."""
        ...

    def pages(self, space: Space | None) -> Sequence[Page]:
        """All pages of this space, or of all spaces but the personal ones."""
        ...

    def page(self, page: str) -> Page | None: ...

    def body(self, page: str) -> PageBody | None: ...

    def attachments(self, pages: Collection[str]) -> Iterator[Attachment]: ...

    def attachment(self, page: str, attachment: str) -> Attachment | None: ...

    def download(self, found: Attachment) -> str:
        """The address of the content, in this version if there is a way to say so."""
        ...

    def permissions(self, space: Space | None) -> PermissionApi:
        """How to ask who may see the pages of this space, or of all but the personal ones."""
        ...

    def look_up(self, people: Sequence[Who]) -> Iterator[tuple[Who, Known]]: ...

    def close(self) -> None: ...


class ConfluenceConnector:
    kind: ClassVar[str] = "confluence"

    def __init__(self, access: Access, web: Web, api: Api, *, space: str = "") -> None:
        self._access = access
        self._web = web
        self._api = api
        self._space = space
        self._breaks = Breaks()
        self._found: dict[str, Attachment] = {}

    def check(self) -> None:
        self._api.try_out(self._chosen())

    def list_items(self) -> Iterator[SourceItem]:
        folders: dict[str, str] = {}
        waiting: list[str] = []
        found = 0
        for page in self._api.pages(self._chosen()):
            names = (page.space.name if page.space else "", *page.above, page.title)
            path = "/".join(name.replace("/", "_") for name in names if name)
            folders[page.id] = path
            found += 1
            yield _describe_page(page, f"{path}.html")
            if page.attachments is None:
                waiting.append(page.id)
            for attachment in page.attachments or ():
                found += 1
                yield self._describe(attachment, f"{path}/{_name(attachment)}")
            self._access.found(found)
        for attachment in self._api.attachments(waiting):
            found += 1
            yield self._describe(attachment, f"{folders[attachment.page]}/{_name(attachment)}")
            self._access.found(found)

    def list_changes(self, marker: str | None) -> Scan:
        """Always lists everything. Confluence only finds changes with its search, and that can
        be late."""
        return Scan(self.list_items(), full=True)

    def refresh_item(self, item: SourceItem) -> SourceItem | None:
        page, attachment = _parts(item)
        if attachment:
            latest = self._api.attachment(page, attachment)
            return None if latest is None else self._describe(latest, item.path)
        found = self._api.page(page)
        return None if found is None else _describe_page(found, item.path)

    @contextmanager
    def open_item(self, item: SourceItem) -> Iterator[ReadStream]:
        page, attachment = _parts(item)
        if not attachment:
            yield self._open_page(page, item)
            return
        if item.id not in self._found:
            raise ItemChangedError(item.path)  # Ask for it, to know its name and version.
        with (
            self._breaks.explained(item),
            self._web.stream(self._api.download(self._found[item.id])) as response,
        ):
            if not response.is_success or _is_sign_in_page(response):
                raise ItemProblemError(problem_of(response))
            yield Body(response)

    def list_places(self, inside: str | None, search: str = "") -> Sequence[Place]:
        """The spaces. Those of single persons come last."""
        if inside is not None:
            return []
        spaces = sorted(self._api.spaces(), key=lambda it: (it.is_personal, it.name.casefold()))
        places = [_place(ALL_SPACES, "All spaces, without the personal ones")] if spaces else []
        return [*places, *(_place(it.key, f"{it.name} ({it.key})") for it in spaces)]

    def list_permissions(self, wanted: Mapping[str, str]) -> Iterator[tuple[str, Permissions]]:
        """An attachment has no permissions of its own. It has those of its page."""
        items = defaultdict(list)
        for id_, path in wanted.items():
            items[_parts(SourceItem(id=id_, path=path))[0]].append(id_)
        for page, permissions in PagePermissions(self._api.permissions(self._chosen())).of(items):
            yield from ((id_, permissions) for id_ in items[page])

    def look_up(self, people: Sequence[Who]) -> Iterator[tuple[Who, Known]]:
        yield from self._api.look_up(people)

    def close(self) -> None:
        self._api.close()
        self._web.close()

    # Inside

    def _chosen(self) -> Space | None:
        """``None`` for all spaces."""
        if not self._space:
            raise ConnectionProblemError(
                "No space is chosen for this source yet.",
                "Open the source and choose a space.",
                code="no_place",
            )
        if self._space == ALL_SPACES:
            return None
        found = next((it for it in self._api.spaces(self._space) if it.key == self._space), None)
        if found is None:
            raise ConnectionProblemError(
                f"Confluence has no space “{self._space}”, or the user of this token may not "
                "see it.",
                "Ask the administrator of the space for the permission “View”, or choose another "
                "space.",
                code="place_not_found",
            )
        return found

    def _open_page(self, page: str, item: SourceItem) -> ReadStream:
        body = self._api.body(page)
        if body is None:
            raise ItemProblemError(problems.gone())
        if body.version != item.version:
            raise ItemChangedError(item.path)
        if not body.shown.strip():
            raise ItemProblemError(problems.empty())
        title = item.name.removesuffix(".html")
        return io.BytesIO(as_web_page(title, body).encode())

    def _describe(self, found: Attachment, path: str) -> SourceItem:
        item = SourceItem(
            id=f"attachment/{quote(found.page, safe='')}/{quote(found.id, safe='')}",
            path=path,
            size=found.size,
            version=found.version,
            created_at=found.created_at,
            modified_at=found.created_at,
            author=found.author,
            changed_by=found.changed_by,
            url=found.url,
            problem=_problem(found),
        )
        self._found[item.id] = found
        return item


def as_web_page(title: str, body: PageBody) -> str:
    """The page as a file. What Confluence could not turn into text is marked in the head, and
    the reader makes a note of it."""
    marks = "".join(not_read_mark(name) for name in macros_not_shown(body))
    return (
        f'<!DOCTYPE html>\n<html><head><meta charset="utf-8"><title>{html.escape(title)}</title>'
        f"{marks}</head>\n<body><h1>{html.escape(title)}</h1>\n{body.shown}\n</body></html>\n"
    )


def macros_not_shown(body: PageBody) -> list[str]:
    names = {html.unescape(name) for name in _MACRO.findall(body.stored)}
    unknown = sorted(name for name in names if name.casefold() not in SHOWN_MACROS)
    return [*unknown, *([CONFLUENCE_ERROR] if _ERROR.search(body.shown) else [])]


class SiteAuth(httpx.Auth):
    """Puts the token on questions to Confluence, and nowhere else."""

    def __init__(self, header: Callable[[], str], *, start: str, open_to: str = "") -> None:
        """``start`` is how the addresses begin that get the token. ``open_to`` gets none."""
        self._header = header
        self._start = _origin(httpx.URL(start))
        self._open_to = _origin(httpx.URL(open_to)) if open_to else None

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        origin = _origin(request.url)
        if origin == self._start:
            request.headers["Authorization"] = self._header()
        elif origin != self._open_to:
            raise ConnectionProblemError(
                "Confluence sent the app to an address that is not its own.",
                "Check whether a proxy of your network changes the answers.",
                code="answer_not_understood",
            )
        yield request


def with_email(email: str, token: Callable[[], str]) -> Callable[[], str]:
    def header() -> str:
        return f"Basic {base64.b64encode(f'{email}:{token()}'.encode()).decode()}"

    return header


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port


# The questions, for both kinds


class Questions:
    """Asks about the whole source, and says what to do when the answer is no."""

    def __init__(self, web: Web, *, rights: str, too_old: str = "") -> None:
        """``rights`` is what the token needs, in words. ``too_old`` explains a question that
        only newer versions know."""
        self._web = web
        self._rights = rights
        self._too_old = too_old

    def ask(self, url: str, question: Mapping[str, str] | None = None) -> dict[str, Any]:
        response = self._web.get(url, question)
        if response.is_success:
            return read_json(response, SERVICE)
        raise self._refusal(response)

    def ask_for_one(
        self, url: str, question: Mapping[str, str] | None = None
    ) -> dict[str, Any] | None:
        """``None`` when it is not there, or the app may not see it. Confluence does not say
        which of the two."""
        response = self._web.get(url, question)
        if response.status_code == httpx.codes.NOT_FOUND:
            return None
        if not response.is_success:
            raise ItemProblemError(problem_of(response))
        return read_json(response, SERVICE)

    def ask_for_list(self, url: str) -> list[dict[str, Any]] | None:
        """For an answer that is a bare list. ``None`` when the app may not have it."""
        response = self._web.get(url)
        try:
            found = response.json() if response.is_success else None
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        return found if isinstance(found, list) else None

    def pages(self, url: str, question: Mapping[str, str]) -> Iterator[list[dict[str, Any]]]:
        asked = dict(question)
        while True:
            answer = self.ask(url, asked)
            yield list(answer.get("results", ()))
            link = (answer.get("_links") or {}).get("next")
            if not link:
                return
            following = {**question, **dict(parse_qsl(urlsplit(str(link)).query))}
            if following == asked:
                # Without the end of the list, missing pages would look deleted.
                raise ConnectionProblemError(
                    f"{SERVICE} ended the list too early.",
                    "Sync again. If this happens again, ask your administrator to look at "
                    "Confluence.",
                    code="answer_not_understood",
                )
            asked = following

    def _refusal(self, response: httpx.Response) -> ConnectionProblemError:
        status, said = response.status_code, _message_of(response)
        if status == httpx.codes.UNAUTHORIZED and "scope" in said.casefold():
            return ConnectionProblemError(
                "The API token does not have all the rights that the app needs.",
                f"Make a new token with {self._rights}. Enter it under Change.",
                code="not_allowed",
            )
        leads_to = response.headers.get("Location", "") if response.is_redirect else ""
        if leads_to and "login" not in leads_to:
            parts = urlsplit(leads_to)
            return ConnectionProblemError(
                f"Confluence does not answer at this address. It leads to {parts.scheme}://"
                f"{parts.netloc}.",
                "Enter the address that your browser shows when you open Confluence.",
                code="place_not_found",
            )
        if status == httpx.codes.UNAUTHORIZED or leads_to:
            return ConnectionProblemError(
                "Confluence does not accept this token. It may be over, or belong to another user "
                "or another site.",
                f"Make a new token with {self._rights}. Enter it under Change.",
                code="keys_not_valid",
            )
        if status == httpx.codes.FORBIDDEN:
            return ConnectionProblemError(
                "The user of this token may not use Confluence.",
                "Ask your administrator to let this user read in Confluence.",
                code="not_allowed",
            )
        if status == httpx.codes.NOT_FOUND:
            return ConnectionProblemError(
                f"There is no Confluence at this address. {self._too_old}".strip(),
                "Compare the address with the one in your browser.",
                code="place_not_found",
            )
        return ConnectionProblemError(
            f"{SERVICE} did not answer the question (status {status}). It says: "
            f"{said or 'nothing more'}",
            "Try again later. If this happens again, show this message to your administrator.",
            code="refused",
        )


def problem_of(response: httpx.Response) -> Problem:
    if response.status_code == httpx.codes.NOT_FOUND:
        return problems.gone()
    if response.status_code in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
        return problems.no_permission(ask_for="the permission “View”")
    if response.is_redirect or _is_sign_in_page(response):
        return problems.no_permission(ask_for="the permission “View”, and check the token")
    return problems.refused_by_source(f"status {response.status_code}")


def as_time(text: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text)) if text else None
    except ValueError:
        return None


def _is_sign_in_page(response: httpx.Response) -> bool:
    """Confluence can lead to its sign-in page and call that a success."""
    return bool(response.history) and "login" in response.url.path


def _message_of(response: httpx.Response) -> str:
    try:
        found = response.json()
        errors = found.get("errors") or [{}]
        return str(found.get("message") or errors[0].get("title") or "")[:300]
    except (ValueError, KeyError, TypeError, AttributeError, IndexError):
        return ""


def _describe_page(page: Page, path: str) -> SourceItem:
    return SourceItem(
        id=f"page/{quote(page.id, safe='')}",
        path=path,
        version=page.version,
        created_at=page.created_at,
        modified_at=page.modified_at,
        author=page.author,
        changed_by=page.changed_by,
        url=page.url,
        version_label=page.version,
    )


def _parts(item: SourceItem) -> tuple[str, str]:
    """The ID of the page, and that of the attachment or nothing."""
    _, page, attachment = f"{item.id}/".split("/")[:3]
    return unquote(page), unquote(attachment)


def _name(found: Attachment) -> str:
    return found.name.replace("/", "_")


def _problem(found: Attachment) -> Problem | None:
    if is_system_name(_name(found)):
        return problems.system_file()
    return problems.empty() if found.size == 0 else None


def _place(key: str, name: str) -> Place:
    return Place(
        id=f"{PlaceKind.SPACE}/{key}", kind=PlaceKind.SPACE, name=name, settings={"space": key}
    )
