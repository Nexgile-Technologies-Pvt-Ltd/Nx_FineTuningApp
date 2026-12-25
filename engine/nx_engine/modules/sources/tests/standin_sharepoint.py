"""A made-up SharePoint and Microsoft sign-in, in the memory of the test.

The shape of each answer follows the examples in the documentation of Microsoft, which are
named in ``docs/decisions/E08.2.md``. No answer was recorded from a real company, and every
name here is made up.
"""

from __future__ import annotations

import base64
import itertools
import json
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, unquote

import httpx

TENANT = "0a1b2c3d-0000-4000-8000-00000000000a"
CLIENT = "0a1b2c3d-0000-4000-8000-00000000000c"
SECRET = "made-up-secret"
HOST = "contoso.sharepoint.com"
SITE = f"https://{HOST}/sites/Claims"
SITE_ID = f"{HOST},11111111-0000-4000-8000-000000000001,22222222-0000-4000-8000-000000000002"
DRIVE = "b!made-up-library"
LOGIN = "login.microsoftonline.com"
GRAPH = "graph.microsoft.com"


def permission(id_: str, role: str = "read", **more: Any) -> dict[str, Any]:
    return {"id": id_, "roles": [role], **more}


def for_group(id_: str, name: str, role: str = "read") -> dict[str, Any]:
    """A group of Microsoft Entra."""
    named = {"group": {"id": id_, "displayName": name}}
    return permission(f"made-up-{id_}", role, grantedToV2=named)


def for_person(id_: str, name: str, mail: str, role: str = "read") -> dict[str, Any]:
    site = {"id": "7", "displayName": name, "loginName": f"i:0#.f|membership|{mail}"}
    named = {"user": {"id": id_, "displayName": name}, "siteUser": site}
    return permission(f"made-up-{id_}", role, grantedToV2=named)


OWNERS = permission(
    "made-up-owners",
    "owner",
    grantedToV2={
        "siteGroup": {"id": "3", "displayName": "Claims Owners", "loginName": "Claims Owners"}
    },
)


@dataclass
class Item:
    id: str
    name: str
    parent: str | None
    content: bytes | None = None
    """``None`` for a folder."""
    versions: list[tuple[str, bytes]] = field(default_factory=list)
    """The newest first, as SharePoint lists them."""
    extra: dict[str, Any] = field(default_factory=dict)
    change: int = 0
    deleted: bool = False
    changed_by: tuple[str, str] = ("", "")
    permissions: list[dict[str, Any]] | None = None
    """``None`` for those of the folder above."""


@dataclass
class Trouble:
    """An answer that comes instead of the right one, so many times."""

    path: str
    status: int
    times: int = 1
    headers: dict[str, str] = field(default_factory=dict)
    code: str = "tooManyRequests"
    message: str = "made up"


class StandInSharePoint:
    """Give ``answer`` to ``FakeEgress(respond=…)``."""

    def __init__(self, *, page_size: int = 200) -> None:
        self.page_size = page_size
        self.items: dict[str, Item] = {}
        self._changes = itertools.count(1)
        self._tokens = itertools.count(1)
        self._ids = itertools.count(1)
        self.good_tokens: set[str] = set()
        self.token_uses: int | None = None
        """So many questions a token answers before it expires."""
        self._used: Counter[str] = Counter()
        self.token_error: tuple[str, str] | None = None
        self.nonce = ""
        """Microsoft repeats this value from the address that the browser opened."""
        self.troubles: list[Trouble] = []
        self.calls: list[str] = []
        self.methods: set[tuple[str, str]] = set()
        self.person = ("person-1", "Sample Person")
        """The ID and the name of who makes the next changes."""
        self.tells_versions = True
        """Whether the list of changes knows the published version of each file."""
        self.allowed = True
        self.may_search = False
        self.forgets = False
        """The next list of changes is refused, because its place is too old."""
        self.on_download: Callable[[Item], httpx.Response | None] = lambda _: None
        self.expands = True
        """Whether the list of a folder brings the permissions along."""
        self.groups: dict[str, list[tuple[str, str, str]] | None] = {}
        """The ID, the name and the address of each member. ``None`` for a deleted group."""
        self.deleted_people: set[str] = set()
        self.may_ask_entra = True
        self.root = self.add(None, "root")
        self.items[self.root].permissions = [OWNERS]
        self.items[self.root].extra["root"] = {}

    # What people do at the source

    def add(self, parent: str | None, name: str, content: bytes | None = None, **extra: Any) -> str:
        id_ = f"01MADEUP{next(self._ids):08d}"
        versions = [("1.0", content)] if content is not None else []
        parent = parent if parent is not None or not self.items else self.root
        self.items[id_] = Item(
            id_,
            name,
            parent,
            content,
            versions,
            dict(extra),
            next(self._changes),
            changed_by=self.person,
        )
        return id_

    def edit(self, id_: str, content: bytes, label: str | None = None) -> None:
        item = self.items[id_]
        item.content = content
        item.changed_by = self.person
        major = int(item.versions[0][0].partition(".")[0])
        item.versions.insert(0, (label or f"{major + 1}.0", content))
        item.change = next(self._changes)

    def rename(self, id_: str, name: str) -> None:
        self.items[id_].name = name
        self.items[id_].change = next(self._changes)

    def move(self, id_: str, parent: str) -> None:
        self.items[id_].parent = parent
        self.items[id_].change = next(self._changes)

    def delete(self, id_: str) -> None:
        """Names only this one, as SharePoint may do for a folder."""
        waiting = [id_]
        while waiting:
            gone = waiting.pop()
            waiting += [i.id for i in self.items.values() if i.parent == gone and not i.deleted]
            self.items[gone].deleted = True
        self.items[id_].change = next(self._changes)

    def set(self, id_: str, **extra: Any) -> None:
        self.items[id_].extra.update(extra)
        self.items[id_].change = next(self._changes)

    def share(self, id_: str, *permissions: dict[str, Any]) -> None:
        """Gives this file or folder permissions of its own. The change is not one of the file."""
        self.items[id_].permissions = [OWNERS, *permissions]

    def permissions_of(self, id_: str) -> list[dict[str, Any]]:
        item = self.items[id_]
        while item.permissions is None:
            assert item.parent is not None
            item = self.items[item.parent]
        return item.permissions

    # What the app asks

    def answer(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, unquote(request.url.path)
        self.calls.append(f"{host}{path}")
        self.methods.add((host, request.method))
        for trouble in self.troubles:
            if trouble.times and trouble.path in path:
                trouble.times -= 1
                error = {"code": trouble.code, "message": trouble.message}
                return httpx.Response(
                    trouble.status, headers=trouble.headers, json={"error": error}
                )
        if host == LOGIN:
            return self._sign_in(request, path)
        if host == HOST:
            # The address holds its own permission, so the token must not come along.
            assert "Authorization" not in request.headers
            return self._download(request.url.params["file"], request.url.params.get("version"))
        assert host == GRAPH
        refused = self._refuse(request)
        return refused or self._graph(request, path.removeprefix("/v1.0"))

    def _sign_in(self, request: httpx.Request, path: str) -> httpx.Response:
        if path.endswith("/openid-configuration"):
            base = f"https://{LOGIN}/{TENANT}"
            if self.token_error and self.token_error[0] == "invalid_tenant":
                return _error(400, "invalid_tenant", "AADSTS90002: made up")
            return httpx.Response(
                200,
                json={
                    "token_endpoint": f"{base}/oauth2/v2.0/token",
                    "authorization_endpoint": f"{base}/oauth2/v2.0/authorize",
                    "issuer": f"{base}/v2.0",
                },
            )
        if path.endswith("/discovery/instance"):
            alias = {"preferred_network": LOGIN, "preferred_cache": LOGIN, "aliases": [LOGIN]}
            return httpx.Response(200, json={"metadata": [alias]})
        assert path.endswith("/oauth2/v2.0/token"), path
        if self.token_error:
            error, text = self.token_error
            return httpx.Response(400, json={"error": error, "error_description": text})
        form = {key: values[0] for key, values in parse_qs(request.read().decode()).items()}
        answer = self._new_token()
        if form["grant_type"] == "client_credentials":
            assert (form["client_id"], form["client_secret"]) == (CLIENT, SECRET)
        else:
            answer |= {"refresh_token": "made-up-refresh", "scope": f"https://{GRAPH}/.default"}
            answer |= _who(self.nonce)
        return httpx.Response(200, json=answer)

    def _new_token(self) -> dict[str, Any]:
        token = f"token-{next(self._tokens)}"
        self.good_tokens.add(token)
        return {"token_type": "Bearer", "expires_in": 3599, "access_token": token}

    def _refuse(self, request: httpx.Request) -> httpx.Response | None:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        self._used[token] += 1
        if self.token_uses is not None and self._used[token] > self.token_uses:
            self.good_tokens.discard(token)
        if token not in self.good_tokens:
            return _error(401, "InvalidAuthenticationToken", "The token has expired.")
        return None if self.allowed else _error(403, "accessDenied", "Access denied")

    def _graph(self, request: httpx.Request, path: str) -> httpx.Response:
        params = request.url.params
        if path == "/sites":
            if not self.may_search:
                return _error(403, "accessDenied", "Access denied")
            return httpx.Response(200, json={"value": [self._site()]})
        if path.startswith("/sites/"):
            rest = path.removeprefix("/sites/")
            if rest.endswith("/drives"):
                drive = {"id": DRIVE, "name": "Documents", "webUrl": f"{SITE}/Shared%20Documents"}
                return httpx.Response(200, json={"value": [drive]})
            known = rest.casefold() in {f"{HOST}:/sites/claims", SITE_ID.casefold()}
            return httpx.Response(200, json=self._site()) if known else _gone()
        if path.startswith(("/groups/", "/users")):
            return self._entra(path, params)
        assert path.startswith(f"/drives/{DRIVE}/"), path
        rest = path.removeprefix(f"/drives/{DRIVE}/")
        if rest == "root/delta":
            return self._delta(params)
        what, _, rest = rest.partition("/")
        id_, _, rest = (self.root, "", rest) if what == "root" else rest.partition("/")
        item = self.items.get(id_)
        if item is None or item.deleted:
            return _gone()
        if rest == "":
            return httpx.Response(200, json=self._describe(item, params["$select"]))
        if rest == "children":
            inside = [i for i in self.items.values() if i.parent == id_ and not i.deleted]
            found = [self._describe(i, params["$select"]) for i in inside]
            if params.get("$expand") == "permissions":
                if not self.expands:
                    return _error(400, "invalidRequest", "The expand is not supported")
                for value in found:
                    value["permissions"] = self.permissions_of(value["id"])
            return httpx.Response(200, json={"value": found})
        if rest == "permissions":
            return httpx.Response(200, json={"value": self.permissions_of(id_)})
        if rest == "versions":
            listed = [{"id": label} for label, _ in item.versions]
            return httpx.Response(200, json={"value": listed})
        version = rest.removesuffix("/content").removeprefix("versions/")
        if version != "content" and version == item.versions[0][0]:
            return _error(400, "invalidRequest", "You cannot get the content of the current one")
        query = f"file={id_}" + ("" if version == "content" else f"&version={version}")
        place = f"https://{HOST}/_layouts/15/download.aspx?{query}&tempauth=made-up"
        return httpx.Response(302, headers={"Location": place})

    def _entra(self, path: str, params: httpx.QueryParams) -> httpx.Response:
        if not self.may_ask_entra:
            return _error(403, "Authorization_RequestDenied", "Insufficient privileges")
        if path == "/users":
            asked = re.findall("'([^']+)'", params["$filter"])
            assert len(asked) <= 15
            there = [{"id": id_} for id_ in asked if id_ not in self.deleted_people]
            return httpx.Response(200, json={"value": there})
        group = path.split("/")[2]
        assert path == f"/groups/{group}/transitiveMembers/microsoft.graph.user"
        members = self.groups.get(group, [])
        if members is None:
            return _gone()
        found = [{"id": id_, "displayName": name, "mail": mail} for id_, name, mail in members]
        return httpx.Response(200, json={"value": found})

    def _delta(self, params: httpx.QueryParams) -> httpx.Response:
        if "token" in params:
            since, start, until = (int(part) for part in params["token"].split("-"))
            if self.forgets and since and not start:
                self.forgets = False
                return _error(410, "resyncChangesApplyDifferences", "Resync required")
        else:
            since, start, until = 0, 0, max(i.change for i in self.items.values())
        changed = [
            i
            for i in self.items.values()
            if since < i.change <= until and not (since == 0 and i.deleted)
        ]
        if since:
            # Microsoft names the folders above a changed file too.
            above = {i.parent for i in changed} - {i.id for i in changed}
            changed = [*(self.items[id_] for id_ in above if id_), *changed]
        fields = params.get("$select", "")
        page = [self._describe(i, fields) for i in changed[start : start + self.page_size]]
        following = start + self.page_size
        base = f"https://{GRAPH}/v1.0/drives/{DRIVE}/root/delta?$select={fields}&token="
        if following < len(changed):
            link = {"@odata.nextLink": f"{base}{since}-{following}-{until}"}
        else:
            link = {"@odata.deltaLink": f"{base}{until}-0-999999999"}
        return httpx.Response(200, json={"value": page, **link})

    def _describe(self, item: Item, fields: str) -> dict[str, Any]:
        parent = {"driveId": DRIVE, "driveType": "documentLibrary", "id": item.parent}
        value: dict[str, Any] = {"id": item.id, "name": item.name}
        if item.parent is not None:
            value["parentReference"] = parent
        if item.deleted:
            return {"id": item.id, "deleted": {"state": "deleted"}, "parentReference": parent}
        if item.content is None and not {"package", "remoteItem"} & item.extra.keys():
            inside = [i for i in self.items.values() if i.parent == item.id and not i.deleted]
            return {**value, "folder": {"childCount": len(inside)}, **item.extra}
        changed = json.dumps([len(item.versions), item.versions[0][0]]) if item.versions else "1"
        value |= {
            "size": len(item.content or b""),
            "cTag": f'"c:{{{item.id}}},{changed}"',
            "eTag": f'"{{{item.id}}},{item.change}"',
            "webUrl": f"{SITE}/Shared%20Documents/{item.id}",
            "createdBy": {"user": {"displayName": "Sample Person"}},
            "lastModifiedBy": {
                "user": {"id": item.changed_by[0], "displayName": item.changed_by[1]}
            },
            "createdDateTime": "2026-01-05T08:00:00Z",
            "lastModifiedDateTime": "2026-02-05T08:00:00Z",
        }
        if item.content is not None:
            value["file"] = {"mimeType": "application/octet-stream"}
        if "publication" in fields and self.tells_versions and item.versions:
            value["publication"] = {"level": "published", "versionId": item.versions[0][0]}
        return value | item.extra

    def _download(self, id_: str, version: str | None) -> httpx.Response:
        item = self.items[id_]
        instead = self.on_download(item)
        if instead is not None:
            return instead
        content = dict(item.versions)[version] if version else item.content
        return httpx.Response(200, content=content or b"")

    @staticmethod
    def _site() -> dict[str, Any]:
        return {"id": SITE_ID, "displayName": "Claims", "name": "Claims", "webUrl": SITE}


def _error(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": message}})


def _gone() -> httpx.Response:
    return _error(404, "itemNotFound", "The resource could not be found.")


def _who(nonce: str) -> dict[str, str]:
    """What names the person who signed in."""

    def packed(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    claims = {
        "aud": CLIENT,
        "iss": f"https://{LOGIN}/{TENANT}/v2.0",
        "exp": int(time.time()) + 3600,
        "iat": int(time.time()),
        "oid": "made-up-person",
        "tid": TENANT,
        "sub": "made-up-person",
        "preferred_username": "sample.person@contoso.example",
        "nonce": nonce,
    }
    return {
        "id_token": f"{packed({'alg': 'none'})}.{packed(claims)}.made-up",
        "client_info": packed({"uid": "made-up-person", "utid": TENANT}),
    }
