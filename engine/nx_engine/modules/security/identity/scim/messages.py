"""Reads the messages of SCIM 2.0, also the way Microsoft Entra ID and Okta write them.

RFC 7643 https://www.rfc-editor.org/rfc/rfc7643 and RFC 7644 https://www.rfc-editor.org/rfc/rfc7644.
Where the two services differ from the standard: docs/decisions/E20.11.md.

The app keeps only the fields that it needs. It ignores all others, such as phone numbers, and
`/Schemas` says which ones it knows.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Final, Literal

from nx_engine.contracts.security import SecurityError

USER: Final = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP: Final = "urn:ietf:params:scim:schemas:core:2.0:Group"
LIST: Final = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
PATCH: Final = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
ERROR: Final = "urn:ietf:params:scim:api:messages:2.0:Error"

LONGEST: Final = 300
MOST_OPERATIONS: Final = 1_000
_NAME_PARTS: Final = ("formatted", "givenName", "familyName")

type Document = dict[str, Any]


class ScimError(SecurityError):
    """An answer in the words of the standard (RFC 7644, section 3.12)."""

    code = "security.sync_message_not_valid"
    next_step = "Look at the log of the provisioning in your login service."

    def __init__(self, status: int, detail: str, kind: str | None = None) -> None:
        super().__init__(detail)
        self.status = status
        self.kind = kind


def not_valid(detail: str, kind: str = "invalidValue") -> ScimError:
    return ScimError(400, detail, kind)


# -- a person ------------------------------------------------------------------------------------- #


def person_from(body: object, before: Document | None = None) -> Document:
    """The fields that the app keeps. `before` is the person that a PUT replaces."""
    sent = _document(body)
    kept: Document = {}
    for name, value in sent.items():
        if value not in (None, "", []):
            _set(kept, name, value, replaces=True)
    if not kept.get("userName"):
        raise not_valid("`userName` is missing.")
    # A login service that leaves `active` out does not want to let somebody in again.
    kept.setdefault("active", before["active"] if before else True)
    return kept


def patch_person(before: Document, body: object) -> Document:
    """Apply all operations or none (RFC 7644, section 3.5.2)."""
    after = deepcopy(before)
    for operation in operations(body):
        if operation.path is None:
            values = _document(operation.value)
            for name, value in values.items():
                _change(after, name, value, operation.kind)
        else:
            _change(after, operation.path, operation.value, operation.kind)
    if not after.get("userName"):
        raise not_valid("A person needs a `userName`.")
    return after


def email_of(person: Document) -> str | None:
    """The one marked as primary, or else the one for work, or else the first."""
    emails = person.get("emails", [])
    for wanted in (lambda it: it.get("primary"), lambda it: it.get("type") == "work", bool):
        if found := next((it for it in emails if wanted(it)), None):
            return str(found["value"])
    return None


def name_of(person: Document) -> str:
    name = person.get("name", {})
    parts = " ".join(it for it in (name.get("givenName"), name.get("familyName")) if it)
    return str(person.get("displayName") or name.get("formatted") or parts or person["userName"])


def _change(person: Document, path: str, value: object, kind: Kind) -> None:
    if kind != "remove" and value not in (None, ""):
        _set(person, path, value, replaces=kind == "replace")
        return
    # Nothing as a value removes the field as well (RFC 7643, section 2.5).
    place = _place(path)
    if place is None:
        return
    if place.name in ("userName", "active"):
        raise not_valid(f"`{place.name}` cannot be removed.", "mutability")
    if place.where:
        person["emails"] = [it for it in person.get("emails", []) if not place.fits(it)]
    elif place.name == "name" and place.part:
        person.get("name", {}).pop(place.part, None)
    else:
        person.pop(place.name, None)
    if not person.get(place.name):
        person.pop(place.name, None)


def _set(person: Document, path: str, value: object, *, replaces: bool) -> None:
    place = _place(path)
    if place is None:
        return  # a field that the app does not keep
    match place.name:
        case "active":
            person["active"] = truth(value)
        case "name":
            _set_name(person.setdefault("name", {}), place.part, value)
        case "emails":
            person["emails"] = _emails(person.get("emails", []), place, value, replaces=replaces)
        case _:
            person[place.name] = _text(value, place.name)


def _set_name(name: Document, part: str | None, value: object) -> None:
    if part is not None:
        name[part] = _text(value, f"name.{part}")
        return
    for key, text in _document(value).items():
        known = _known(key, _NAME_PARTS)
        if known and text is not None:
            name[known] = _text(text, f"name.{known}")


def _emails(
    before: Sequence[Document], place: Place, value: object, *, replaces: bool
) -> list[Any]:
    if place.where or place.part:
        chosen = [dict(it) for it in before]
        fitting = [it for it in chosen if place.fits(it)]
        if not fitting:
            fitting = [dict(place.where)]
            chosen += fitting
        for email in fitting:
            email["value"] = _text(value, "emails.value")
        return chosen
    if not isinstance(value, list):
        raise not_valid("`emails` has to be a list.")
    sent = [_email(it) for it in value if _document(it).get("value")]
    if replaces:
        return sent
    return [it for it in before if it.get("type") not in {new.get("type") for new in sent}] + sent


def _email(sent: object) -> Document:
    body = {str(key).lower(): value for key, value in _document(sent).items()}
    email: Document = {"value": _text(body.get("value"), "emails.value")}
    if body.get("type"):
        email["type"] = _text(body["type"], "emails.type")
    if truth(body.get("primary", False)):
        email["primary"] = True
    return email


# -- a group ------------------------------------------------------------------------------------------- #


@dataclass(slots=True)
class GroupChange:
    """What a message changes in a group. Later operations of one message win."""

    name: str | None = None
    external_id: str | None = None
    replaces_members: bool = False
    """The members in `added` are all of them."""
    added: dict[str, None] = field(default_factory=dict)
    """The IDs, in their order."""
    removed: set[str] = field(default_factory=set)

    def _add(self, members: Sequence[str]) -> None:
        self.added.update(dict.fromkeys(members))
        self.removed.difference_update(members)

    def _remove(self, members: Sequence[str]) -> None:
        for member in members:
            self.added.pop(member, None)
        self.removed.update(members)

    def _replace(self, members: Sequence[str]) -> None:
        self.replaces_members = True
        self.added, self.removed = dict.fromkeys(members), set()


def group_from(body: object) -> GroupChange:
    """A whole group, from POST or PUT."""
    change = GroupChange(replaces_members=True)
    for name, value in _document(body).items():
        if value is not None:
            _change_group(change, name, value, "replace")
    if not change.name:
        raise not_valid("`displayName` is missing.")
    return change


def patch_group(body: object) -> GroupChange:
    change = GroupChange()
    for operation in operations(body):
        if operation.path is None:
            for name, value in _document(operation.value).items():
                _change_group(change, name, value, operation.kind)
        else:
            _change_group(change, operation.path, operation.value, operation.kind)
    return change


def _change_group(change: GroupChange, path: str, value: object, kind: Kind) -> None:
    place = _place(path, group=True)
    if place is None:
        return
    if place.name == "members":
        if place.where:  # members[value eq "…"]
            if kind != "remove":
                raise not_valid("Members can only be removed by a filter.", "invalidPath")
            change._remove([place.where.get("value", "")])
        elif kind == "remove":
            # Without a value all members go (RFC 7644, section 3.5.2.2).
            change._replace([]) if value is None else change._remove(_members(value))
        elif kind == "replace":
            change._replace(_members(value))
        else:
            change._add(_members(value))
        return
    if kind == "remove":
        if place.name == "displayName":
            raise not_valid("A group needs a `displayName`.", "mutability")
        change.external_id = ""
        return
    text = _text(value, place.name)
    if place.name == "displayName":
        change.name = text
    else:
        change.external_id = text


def _members(value: object) -> list[str]:
    found = value if isinstance(value, list) else [value]
    return [_text(_document(it).get("value"), "members.value") for it in found if it is not None]


# -- operations of PATCH ---------------------------------------------------------------------------------- #

type Kind = Literal["add", "remove", "replace"]


@dataclass(frozen=True, slots=True)
class Operation:
    kind: Kind
    path: str | None
    value: object


def operations(body: object) -> list[Operation]:
    """Microsoft writes "Replace" and "Add" with a capital letter."""
    sent = _document(body)
    listed = next((value for key, value in sent.items() if key.lower() == "operations"), None)
    if not isinstance(listed, list) or not listed:
        raise not_valid("`Operations` is missing.", "invalidSyntax")
    if len(listed) > MOST_OPERATIONS:
        raise ScimError(413, f"One message can hold {MOST_OPERATIONS} operations at most.")
    found = []
    for one in listed:
        it = _document(one)
        kind = str(it.get("op", "")).lower()
        path = it.get("path")
        if path is not None and not isinstance(path, str):
            raise not_valid("`path` has to be a text.", "invalidPath")
        if kind == "remove" and not path:
            raise not_valid("An operation that removes something needs a `path`.", "noTarget")
        match kind:
            case "add" | "remove" | "replace":
                found.append(Operation(kind, path or None, it.get("value")))
            case _:
                raise not_valid(f"“{kind[:30]}” is no operation.", "invalidSyntax")
    return found


# -- paths and filters ----------------------------------------------------------------------------------------- #

_USER_FIELDS: Final = ("userName", "externalId", "displayName", "active", "name", "emails")
_GROUP_FIELDS: Final = ("displayName", "externalId", "members")
_PATH: Final = re.compile(
    r"(?P<name>[A-Za-z][A-Za-z0-9_$-]*)(?:\[(?P<where>[^\]]*)\])?(?:\.(?P<part>[A-Za-z$]+))?"
)
_TERM: Final = re.compile(
    r"\s*(?P<path>[A-Za-z][\w:.$-]*(?:\[[^\]]*\](?:\.\w+)?)?)\s+(?P<word>\w+)\s+"
    r"(?P<value>\"(?:[^\"\\]|\\.)*\"|true|false|[\d.]+)\s*",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Place:
    """A field of a person or a group, such as `emails[type eq "work"].value`."""

    name: str
    part: str | None = None
    where: Mapping[str, str] = field(default_factory=dict)

    def fits(self, one: Mapping[str, Any]) -> bool:
        return all(str(one.get(key, "")).lower() == it.lower() for key, it in self.where.items())


def _place(path: str, *, group: bool = False) -> Place | None:
    """None is a field that the app does not keep, also one of an extension."""
    own = GROUP if group else USER
    if path.lower().startswith(f"{own.lower()}:"):
        path = path[len(own) + 1 :]
    if path.lower().startswith("urn:"):
        return None
    found = _PATH.fullmatch(path.strip())
    if not found:
        raise not_valid(f"The path “{path[:80]}” cannot be read.", "invalidPath")
    name = _known(found["name"], _GROUP_FIELDS if group else _USER_FIELDS)
    if name is None:
        return None
    part = found["part"]
    if name == "name" and part:
        part = _known(part, _NAME_PARTS)
        if part is None:
            return None
    if name == "emails" and part and part.lower() != "value":
        return None
    where = {it.path.lower(): it.value for it in terms(found["where"])} if found["where"] else {}
    if where and name not in ("emails", "members"):
        raise not_valid(f"`{name}` is no list.", "invalidPath")
    return Place(name, part, where)


@dataclass(frozen=True, slots=True)
class Term:
    path: str
    value: str


def terms(text: str) -> list[Term]:
    """A filter: `userName eq "…"`, and several of them with `and`. The two services use no more."""
    found, at = [], 0
    while True:
        term = _TERM.match(text, at)
        if not term or term["word"].lower() != "eq":
            raise not_valid("This server reads filters with “eq” and “and” only.", "invalidFilter")
        value = term["value"]
        if value.startswith('"'):
            value = re.sub(r"\\(.)", r"\1", value[1:-1])
        found.append(Term(term["path"], value))
        at = term.end()
        if at == len(text):
            return found
        if text[at : at + 4].lower() != "and ":
            raise not_valid("This server reads filters with “eq” and “and” only.", "invalidFilter")
        at += 4


# -- small things ------------------------------------------------------------------------------------------------- #


def truth(value: object) -> bool:
    """Microsoft sends "True" and "False" as texts, unless a flag in the address of the tenant
    asks for the standard."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    raise not_valid("A field that is true or false has another value.")


def _document(value: object) -> Document:
    if not isinstance(value, dict):
        raise not_valid("The message has to be a JSON object.", "invalidSyntax")
    return value


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise not_valid(f"`{name}` needs a text.")
    text = value.strip()
    if len(text) > LONGEST or any(ord(it) < 32 for it in text):
        raise not_valid(f"`{name}` is too long, or holds signs that cannot be shown.")
    return text


def _known(name: str, names: Sequence[str]) -> str | None:
    """The standard does not tell upper and lower case apart in names."""
    return next((it for it in names if it.lower() == name.lower()), None)
