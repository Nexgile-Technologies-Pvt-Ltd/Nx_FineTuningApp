"""Who may see the files of a library in SharePoint Online.

Microsoft Graph gives the effective permissions of each file. It does not say for SharePoint
where they come from, so the app compares them with those of the folders above. The pages of
Microsoft behind each choice are in ``docs/decisions/E08.7.md``.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from itertools import batched
from typing import Any
from urllib.parse import quote

import httpx

from nx_engine.contracts.sources import GranteeKind, GrantOrigin
from nx_engine.modules.sources import problems
from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.connectors.permissions import (
    ANYONE,
    COMPANY,
    Granted,
    Known,
    Permissions,
    Who,
)
from nx_engine.modules.sources.connectors.web import Web, read_json
from nx_engine.modules.sources.problems import Problem

SERVICE = "Microsoft Graph"
ALL_FIELDS = "id,name,file,folder"
_PEOPLE_AT_ONCE = 15
"""In one filter (proposed). Microsoft limits how many, and the page about filters does not say it."""
_MAY_READ = frozenset({"read", "write", "owner"})
#: How SharePoint names everybody, and the groups of Microsoft Entra. See
#: https://learn.microsoft.com/answers/questions/349797/understanding-login-name-format-of-sharepoint
_EVERYBODY = ("c:0(.s|true", "c:0-.f|rolemanager|spo-grid-all-users/")
_GROUP_OF_ENTRA = ("c:0t.c|tenant|", "c:0o.c|federateddirectoryclaimprovider|")
_PERSON = "i:0#.f|membership|"

type _Found = dict[str, tuple[Who, bool]]
"""By the ID of the permission: who has it, and whether they need a link."""


class LibraryPermissions:
    def __init__(self, web: Web, *, api: str, library: str, start: str) -> None:
        """``library`` is the address of the library, and ``start`` the item to begin with,
        such as ``root``."""
        self._web = web
        self._api = api
        self._library = library
        self._start = start
        self._all_at_once = True
        """Graph gave the permissions of all files of a folder in one answer until now."""
        self._saw_an_owner = False

    def read(self, wanted: Mapping[str, str]) -> Iterator[tuple[str, Permissions]]:
        """Goes through the folders with a wanted file, and never opens one."""
        folders = _folders_of(wanted.values())
        found: dict[str, Permissions] = {}
        above = self._names_from_the_top()
        waiting = [(self._start, "", above)]
        while waiting:
            folder, path, above = waiting.pop()
            for child in self._children(folder):
                name = str(child.get("name") or child["id"]).replace("/", "_")
                inner = f"{path}{name}"
                if "folder" in child:
                    if inner in folders:
                        entries = self._of(child)
                        own = entries if isinstance(entries, dict) else {}
                        waiting.append((child["id"], f"{inner}/", [*above, (name, own)]))
                elif child["id"] in wanted:
                    found[child["id"]] = _as_permissions(self._of(child), above)
        for id_, permissions in found.items():
            if permissions.problem is None and not self._saw_an_owner:
                yield id_, Permissions(problem=_NOT_THE_WHOLE_LIST)
            else:
                yield id_, permissions

    def look_up(self, people: Sequence[Who]) -> Iterator[tuple[Who, Known]]:
        """Asks Microsoft Entra, as far as the administrator allows it."""
        named = [who for who in people if who.login_id is not None]
        yield from self._look_for([who for who in named if who.kind is GranteeKind.PERSON])
        for group in named:
            if group.kind is not GranteeKind.GROUP:
                continue
            url = f"{self._api}/groups/{quote(str(group.login_id), safe='')}/transitiveMembers"
            question = {"$select": "id,displayName,mail,userPrincipalName", "$top": "999"}
            members, status = self._list(f"{url}/microsoft.graph.user", question)
            if members is not None:
                yield group, Known(members=tuple(_member(entry) for entry in members))
            elif status == httpx.codes.NOT_FOUND:
                yield group, Known(is_gone=True)
            elif status == httpx.codes.FORBIDDEN:
                return  # The app may not look into any group.

    # Inside

    def _look_for(self, people: Sequence[Who]) -> Iterator[tuple[Who, Known]]:
        for some in batched(people, _PEOPLE_AT_ONCE):
            ids = ",".join(f"'{str(who.login_id).replace("'", "''")}'" for who in some)
            question = {"$filter": f"id in ({ids})", "$select": "id"}
            found, _ = self._list(f"{self._api}/users", question)
            if found is None:
                return
            there = {entry["id"] for entry in found}
            yield from ((who, Known(is_gone=who.login_id not in there)) for who in some)

    def _list(
        self, url: str, question: Mapping[str, str] | None = None
    ) -> tuple[list[dict[str, Any]] | None, int]:
        """Everything on all pages, or nothing and the status of the refusal."""
        entries: list[dict[str, Any]] = []
        response = self._web.get(url, question)
        while response.is_success:
            page = read_json(response, SERVICE)
            entries += page.get("value", ())
            following = page.get("@odata.nextLink")
            if not following:
                return entries, response.status_code
            response = self._web.get(str(following))
        return None, response.status_code

    def _names_from_the_top(self) -> list[tuple[str, _Found]]:
        """The first folder. What is set there or above it counts as set for the library."""
        entries = self._ask(self._start)
        return [("", entries if isinstance(entries, dict) else {})]

    def _children(self, folder: str) -> Iterator[dict[str, Any]]:
        url = f"{self._library}/{_item(folder)}/children"
        question = {"$select": ALL_FIELDS, "$top": "200"}
        if self._all_at_once:
            question["$expand"] = "permissions"
        response = self._web.get(url, question)
        if response.is_client_error and self._all_at_once:
            self._all_at_once = False
            question.pop("$expand")
            response = self._web.get(url, question)
        while response.is_success:
            page = read_json(response, SERVICE)
            yield from page.get("value", ())
            following = page.get("@odata.nextLink")
            if not following:
                return
            response = self._web.get(str(following))
        # Its files are not in the answer, so what the app knows about them stays.

    def _of(self, child: Mapping[str, Any]) -> _Found | Problem:
        entries = child.get("permissions")
        if entries is None or "permissions@odata.nextLink" in child:
            return self._ask(child["id"])
        return self._read(entries)

    def _ask(self, item: str) -> _Found | Problem:
        entries, status = self._list(f"{self._library}/{_item(item)}/permissions")
        if entries is not None:
            return self._read(entries)
        if status >= httpx.codes.INTERNAL_SERVER_ERROR:
            raise ConnectionProblemError(
                f"SharePoint did not say who may see the files (status {status}).",
                "Sync again later. What was known before stays.",
                code="refused",
            )
        if status == httpx.codes.FORBIDDEN:
            return _NOT_THE_WHOLE_LIST
        return problems.permissions_not_told(f"SharePoint answers with the status {status}")

    def _read(self, entries: Sequence[Mapping[str, Any]]) -> _Found:
        found: _Found = {}
        for number, entry in enumerate(entries):
            roles = set(entry.get("roles") or ())
            if not roles & _MAY_READ or _is_over(entry):
                continue
            self._saw_an_owner = self._saw_an_owner or "owner" in roles
            for who, by_link in _people_of(entry):
                found[f"{entry.get('id') or number}/{who.key}"] = who, by_link
        return found


_NOT_THE_WHOLE_LIST = problems.permissions_not_told(
    "SharePoint shows all permissions only to an owner of the site",
    "Ask your administrator to give the app the role “owner” on this site in place of “read”, "
    "as the guide says. Or enter by hand who may see these documents.",
)


def _item(id_: str) -> str:
    return id_ if id_ == "root" else f"items/{quote(id_, safe='')}"


def _folders_of(paths: Iterable[str]) -> set[str]:
    found: set[str] = set()
    for path in paths:
        folder = path.rpartition("/")[0]
        while folder and folder not in found:
            found.add(folder)
            folder = folder.rpartition("/")[0]
    return found


def _as_permissions(entries: _Found | Problem, above: Sequence[tuple[str, _Found]]) -> Permissions:
    if isinstance(entries, Problem):
        return Permissions(problem=entries)
    gate = []
    for key, (who, by_link) in entries.items():
        origin, through = GrantOrigin.DOCUMENT, ""
        for level, (name, theirs) in reversed(list(enumerate(above))):
            if key not in theirs:
                break
            origin = GrantOrigin.PLACE if level == 0 else GrantOrigin.ABOVE
            through = name
        gate.append(Granted(who, GrantOrigin.LINK if by_link else origin, through))
    return Permissions((tuple(gate),))


def _is_over(entry: Mapping[str, Any]) -> bool:
    """The first year means that it never ends."""
    try:
        end = datetime.fromisoformat(str(entry.get("expirationDateTime") or "0001-01-01"))
    except ValueError:
        return False
    return end.year > 1 and (end if end.tzinfo else end.replace(tzinfo=UTC)) < datetime.now(UTC)


def _people_of(entry: Mapping[str, Any]) -> Iterator[tuple[Who, bool]]:
    link = entry.get("link") or {}
    match link.get("scope"):
        case "anonymous":
            yield ANYONE, True
            return
        case "organization":
            yield COMPANY, True
            return
    named = [entry.get("grantedToV2") or {}, *(entry.get("grantedToIdentitiesV2") or ())]
    people = [who for who in map(_who, named) if who is not None]
    yield from ((who, False) for who in people)
    mail = str((entry.get("invitation") or {}).get("email") or "")
    if mail and not people:
        yield Who(GranteeKind.PERSON, mail.casefold(), mail, mail), False


def _who(named: Mapping[str, Any]) -> Who | None:
    """The same person can stand here as a user of Entra and as one of the site. A program is
    nobody."""
    user, group = named.get("user") or {}, named.get("group") or {}
    in_site = named.get("siteUser") or named.get("siteGroup") or {}
    login = str(in_site.get("loginName") or "")
    if login.startswith(_EVERYBODY):
        return COMPANY
    name = str((user or group or in_site).get("displayName") or "")
    mail = str(user.get("email") or group.get("email") or in_site.get("email") or "") or None
    for start in _GROUP_OF_ENTRA:
        if login.startswith(start):
            key = login.removeprefix(start)
            id_ = None if key.endswith("_o") else key
            return Who(GranteeKind.GROUP, key, name or key, mail, login_id=id_)
    if group.get("id"):
        key = str(group["id"])
        return Who(GranteeKind.GROUP, key, name or key, mail, login_id=key)
    if named.get("siteGroup"):
        key = f"site/{in_site.get('id') or name}"
        return Who(GranteeKind.GROUP, key, name or key)
    if login.startswith(_PERSON):
        mail = mail or login.removeprefix(_PERSON)
    key = str(user.get("id") or mail or login)
    if not key:
        return None
    return Who(GranteeKind.PERSON, key, name or mail or key, mail, login_id=user.get("id"))


def _member(entry: Mapping[str, Any]) -> Who:
    mail = str(entry.get("mail") or entry.get("userPrincipalName") or "") or None
    name = str(entry.get("displayName") or mail or entry["id"])
    return Who(GranteeKind.PERSON, str(entry["id"]), name, mail, login_id=str(entry["id"]))
