"""Who may see a page in Confluence.

A person needs the permission for the space, and passes every restriction on the page and on the
pages and folders above it. An attachment is seen by whoever sees its page. The pages of
Atlassian behind each choice are in ``docs/decisions/E08.7.md``.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import quote, urlencode

from nx_engine.contracts.sources import GranteeKind, GrantOrigin
from nx_engine.modules.sources import problems
from nx_engine.modules.sources.connectors.base import ConnectionProblemError, ItemProblemError
from nx_engine.modules.sources.connectors.permissions import (
    ANYONE,
    COMPANY,
    Gate,
    Granted,
    Known,
    Permissions,
    Who,
)
from nx_engine.modules.sources.problems import Problem, ProblemCode

_PAGES_ABOVE = 200
"""More levels than anybody makes. It ends a circle."""
_PEOPLE_AT_ONCE = 100
_NO_RIGHT = frozenset({"not_allowed", "keys_not_valid", "place_not_found"})
"""What Confluence says when the token has no scope for a question, or its user no right."""

SPACE_NOT_TOLD = problems.permissions_not_told(
    "Confluence does not tell the user of this token who may see the space",
    "Give the token the scopes for permissions, as the guide says. On a server of your company, "
    "the user has to be an administrator of the space. Or enter by hand who may see these "
    "documents.",
)
RESTRICTION_NOT_TOLD = problems.permissions_not_told(
    "Confluence does not tell who may see this page, or one above it",
    "Give the user of the token access to the pages above this one. Or enter by hand who may see "
    "these documents.",
)


@dataclass(frozen=True, slots=True)
class Node:
    """A page or a folder, as far as permissions go."""

    id: str
    title: str
    space: str
    """What the space is asked by: its ID in the cloud, its key on a server."""
    parent: str | None
    parent_kind: str = "page"
    kind: str = "page"


class PermissionApi(Protocol):
    def nodes(self) -> Mapping[str, Node]:
        """All pages of the chosen space or spaces."""
        ...

    def above(self, node: Node) -> Node | None:
        """What is above and is not a page of the list. ``None`` when the app may not see it."""
        ...

    def space_gate(self, space: str) -> Gate | Problem: ...

    def restriction(self, node: Node) -> Sequence[Who] | Problem | None:
        """Who passes the restriction for viewing on this one. ``None`` when it has none."""
        ...


class PagePermissions:
    def __init__(self, api: PermissionApi) -> None:
        self._api = api
        self._spaces: dict[str, Gate | Problem] = {}
        self._restrictions: dict[str, Sequence[Who] | Problem | None] = {}
        self._others: dict[str, Node | None] = {}

    def of(self, pages: Collection[str]) -> Iterator[tuple[str, Permissions]]:
        nodes = self._api.nodes()
        for page in pages:
            if page in nodes:
                yield page, self._one(nodes[page], nodes)

    def _one(self, page: Node, nodes: Mapping[str, Node]) -> Permissions:
        if page.space not in self._spaces:
            self._spaces[page.space] = self._api.space_gate(page.space)
        space = self._spaces[page.space]
        if isinstance(space, Problem):
            return Permissions(problem=space)
        gates = [space]
        node: Node | None = page
        for _ in range(_PAGES_ABOVE):
            if node is None:
                return Permissions(problem=RESTRICTION_NOT_TOLD)
            if node.id not in self._restrictions:
                self._restrictions[node.id] = self._api.restriction(node)
            people = self._restrictions[node.id]
            if isinstance(people, Problem):
                return Permissions(problem=people)
            if people is not None:
                is_own = node.id == page.id
                origin = GrantOrigin.DOCUMENT if is_own else GrantOrigin.ABOVE
                through = "" if is_own else node.title
                gates.append(tuple(Granted(who, origin, through) for who in people))
            if node.parent is None:
                return Permissions(tuple(gates))
            node = nodes.get(node.parent) or self._above(node)
        return Permissions(problem=RESTRICTION_NOT_TOLD)

    def _above(self, node: Node) -> Node | None:
        assert node.parent is not None
        if node.parent not in self._others:
            self._others[node.parent] = self._api.above(node)
        return self._others[node.parent]


class Asks(Protocol):
    """The questions of ``confluence.py``, as far as they are needed here."""

    def ask_for_one(
        self, url: str, question: Mapping[str, str] | None = None
    ) -> dict[str, Any] | None: ...

    def ask_for_list(self, url: str) -> list[dict[str, Any]] | None: ...

    def pages(self, url: str, question: Mapping[str, str]) -> Iterator[list[dict[str, Any]]]: ...


class CloudPermissions:
    """Asks the REST API v2, and v1 for the names and the members, which v2 does not have."""

    def __init__(
        self,
        questions: Asks,
        *,
        address: str,
        entries: Mapping[str, Mapping[str, Any]],
    ) -> None:
        """``address`` ends with ``/wiki``. ``entries`` are the pages by their ID."""
        self._questions = questions
        self._v2 = f"{address}/api/v2"
        self._v1 = f"{address}/rest/api"
        self._entries = entries
        self._known: dict[tuple[str, str], Who] = {}

    def nodes(self) -> Mapping[str, Node]:
        return {
            id_: self._node(entry, str(entry.get("spaceId")), "page")
            for id_, entry in self._entries.items()
        }

    def above(self, node: Node) -> Node | None:
        """Only a folder is asked for. A page that is not in the list is hidden from the app, and
        it has no scope for a whiteboard or a database."""
        if node.parent is None or node.parent_kind != "folder":
            return None
        found = self._one(f"{self._v2}/folders/{quote(node.parent)}")
        return None if found is None else self._node(found, node.space, "folder")

    def space_gate(self, space: str) -> Gate | Problem:
        named: set[tuple[str, str]] = set()
        roles: set[str] = set()
        for entry in self._all(f"{self._v2}/spaces/{quote(space)}/permissions") or ():
            operation, principal = entry.get("operation") or {}, entry.get("principal") or {}
            if (operation.get("key"), operation.get("targetType")) != ("read", "space"):
                continue
            kind, id_ = str(principal.get("type")), str(principal.get("id"))
            if kind == "role":
                roles.add(id_)
            else:
                named.add((kind, id_))
        if roles or not named:
            url = f"{self._v2}/spaces/{quote(space)}/role-assignments"
            assigned = self._all(url)
            if assigned is None:
                return SPACE_NOT_TOLD
            for entry in assigned:
                principal = entry.get("principal") or {}
                if not roles or str(entry.get("roleId")) in roles:
                    kind = str(principal.get("principalType")).casefold()
                    named.add((kind, str(principal.get("principalId"))))
        if not named:
            return SPACE_NOT_TOLD
        return tuple(Granted(who, GrantOrigin.PLACE) for who in self._who(named))

    def restriction(self, node: Node) -> Sequence[Who] | Problem | None:
        url = f"{self._v2}/{node.kind}s/{quote(node.id)}"
        state = self._one(f"{url}/restriction-state")
        if state is None:
            return RESTRICTION_NOT_TOLD
        if state.get("state") != "VIEW_RESTRICTED":
            return None if state.get("state") in {"OPEN", "EDIT_RESTRICTED"} else _strange(state)
        entries = self._all(f"{url}/permissions")
        if entries is None:
            return RESTRICTION_NOT_TOLD
        # Whoever may change a page may see it too, and has only the entry for changing.
        named = {
            (str(it.get("principalType")).casefold(), str(it.get("principalId")))
            for it in (entry.get("principal") or {} for entry in entries)
        }
        return self._who(named)

    def look_up(self, people: Sequence[Who]) -> Iterator[tuple[Who, Known]]:
        """The members of each group. What a person is called came along before."""
        for group in people:
            if group.kind is not GranteeKind.GROUP or group.is_gone:
                continue
            found = self._all(f"{self._v1}/group/{quote(group.key)}/membersByGroupId", "200")
            if found is not None:
                yield group, Known(members=tuple(_as_person(user) for user in found))

    # Inside

    @staticmethod
    def _node(entry: Mapping[str, Any], space: str, kind: str) -> Node:
        parent = str(entry.get("parentId") or "") or None
        above = str(entry.get("parentType") or "page")
        return Node(str(entry["id"]), str(entry.get("title") or ""), space, parent, above, kind)

    def _who(self, named: Collection[tuple[str, str]]) -> list[Who]:
        self._learn_names(id_ for kind, id_ in named if kind == "user")
        found = []
        for kind, id_ in sorted(named):
            match kind, id_:
                case "access_class", "anonymous-users":
                    found.append(ANYONE)
                case "access_class", "authenticated-users" | "all-licensed-users":
                    found.append(COMPANY)
                case "access_class", _:
                    found.append(Who(GranteeKind.GROUP, id_, id_.replace("-", " ")))
                case "group", _:
                    found.append(self._group(id_))
                case _:
                    unnamed = Who(GranteeKind.PERSON, id_, f"Atlassian account {id_}")
                    found.append(self._known.get(("user", id_), unnamed))
        return found

    def _group(self, id_: str) -> Who:
        if ("group", id_) not in self._known:
            url = f"{self._v1}/group/by-id?{urlencode({'id': id_})}"
            try:
                found = self._questions.ask_for_one(url)
            except ItemProblemError:
                name, is_gone = f"Group {id_}", False  # The token has no scope for groups.
            else:
                name = str((found or {}).get("name") or f"Group {id_}")
                is_gone = found is None
            self._known["group", id_] = Who(GranteeKind.GROUP, id_, name, is_gone=is_gone)
        return self._known["group", id_]

    def _learn_names(self, accounts: Iterable[str]) -> None:
        new = sorted({id_ for id_ in accounts if ("user", id_) not in self._known})
        for start in range(0, len(new), _PEOPLE_AT_ONCE):
            some = new[start : start + _PEOPLE_AT_ONCE]
            url = f"{self._v1}/user/bulk?{urlencode([('accountId', id_) for id_ in some])}"
            for user in (self._one(url) or {}).get("results", ()):
                who = _as_person(user)
                self._known["user", who.key] = who

    def _one(self, url: str) -> dict[str, Any] | None:
        try:
            return self._questions.ask_for_one(url)
        except ItemProblemError as error:
            if error.problem.code == ProblemCode.NO_PERMISSION:
                return None
            raise ConnectionProblemError(
                f"Confluence did not say who may see the pages. {error.problem.message}",
                "Sync again later. What was known before stays.",
                code="refused",
            ) from None

    def _all(self, url: str, limit: str = "250") -> list[dict[str, Any]] | None:
        try:
            return [it for page in self._questions.pages(url, {"limit": limit}) for it in page]
        except ConnectionProblemError as error:
            if error.reason in _NO_RIGHT:
                return None
            raise


class ServerPermissions:
    """Asks the REST API of Confluence Data Center."""

    def __init__(
        self,
        questions: Asks,
        *,
        api: str,
        entries: Mapping[str, Mapping[str, Any]],
    ) -> None:
        self._questions = questions
        self._api = api
        self._entries = entries

    def nodes(self) -> Mapping[str, Node]:
        found = {}
        for id_, entry in self._entries.items():
            above = entry.get("ancestors") or ()
            parent = str(above[-1]["id"]) if above else None
            space = str((entry.get("space") or {}).get("key") or "")
            found[id_] = Node(id_, str(entry.get("title") or id_), space, parent)
        return found

    def above(self, node: Node) -> Node | None:
        """Every page of the space is in the list, so this one is hidden from the app."""
        return None

    def space_gate(self, space: str) -> Gate | Problem:
        found = self._questions.ask_for_list(f"{self._api}/space/{quote(space)}/permissions")
        if found is None:
            return SPACE_NOT_TOLD
        people = {}
        for entry in found:
            operation = entry.get("operation") or {}
            if (operation.get("operationKey"), operation.get("targetType")) != ("read", "space"):
                continue
            who = _on_a_server(entry.get("subject") or {})
            if who is not None:
                people[who.key] = who
        return tuple(Granted(who, GrantOrigin.PLACE) for who in people.values()) or SPACE_NOT_TOLD

    def restriction(self, node: Node) -> Sequence[Who] | Problem | None:
        read = ((self._entries[node.id].get("restrictions") or {}).get("read") or {}).get(
            "restrictions"
        )
        if read is None:
            return RESTRICTION_NOT_TOLD
        people: list[Who] = []
        for kind in ("user", "group"):
            listed = read.get(kind) or {}
            results = list(listed.get("results") or ())
            if len(results) >= int(listed.get("limit") or 200):
                results = self._rest(node, kind) or []
                if not results:
                    return RESTRICTION_NOT_TOLD
            people += [who for it in results if (who := _on_a_server({"type": kind, **it}))]
        return people or None

    def _rest(self, node: Node, kind: str) -> list[dict[str, Any]] | None:
        url = f"{self._api}/content/{quote(node.id)}/restriction/byOperation/read"
        found: list[dict[str, Any]] = []
        while True:
            question = {
                "expand": f"restrictions.{kind}",
                "start": str(len(found)),
                "limit": "200",
            }
            try:
                answer = self._questions.ask_for_one(url, question) or {}
            except ItemProblemError:
                return None
            results = ((answer.get("restrictions") or {}).get(kind) or {}).get("results") or ()
            found += results
            if not results or len(results) < 200:
                return found


def _strange(state: Mapping[str, Any]) -> Problem:
    return problems.permissions_not_told(
        f"Confluence says “{state.get('state')}” about this page, and the app does not know that"
    )


def _as_person(user: Mapping[str, Any]) -> Who:
    key = str(user.get("accountId") or "")
    name = str(user.get("displayName") or user.get("publicName") or f"Atlassian account {key}")
    mail = str(user.get("email") or "") or None
    return Who(GranteeKind.PERSON, key, name, mail, is_gone=user.get("type") == "unknown")


def _on_a_server(subject: Mapping[str, Any]) -> Who | None:
    name = str(subject.get("displayName") or subject.get("name") or subject.get("username") or "")
    match subject.get("type"):
        case "anonymous":
            return ANYONE
        case "group":
            key = str(subject.get("name") or name)
            return Who(GranteeKind.GROUP, key, name) if key else None
        case "known" | "user" | "unknown":
            key = str(subject.get("userKey") or subject.get("username") or name)
            gone = subject.get("type") == "unknown"
            return Who(GranteeKind.PERSON, key, name or key, is_gone=gone) if key else None
    return None
