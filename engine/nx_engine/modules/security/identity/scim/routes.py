"""The SCIM 2.0 server: `/api/v1/security/scim/v2`. Only a login service with its token gets here.

An admin enters this address and the token at the login service. Answers and errors have the form of
RFC 7644, because the login service shows them in its own log.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Coroutine, Mapping, Sequence
from typing import Annotated, Any, Final

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute

from nx_engine.contracts.security import SecurityError
from nx_engine.core.errors import AppError
from nx_engine.core.web import problem_from
from nx_engine.modules.security.audit.routes import leaves
from nx_engine.modules.security.identity import who
from nx_engine.modules.security.identity.rights import LOGIN_SERVICE, MARK
from nx_engine.modules.security.identity.routes import SCIM_PLACE, _service
from nx_engine.modules.security.identity.scim import messages, schemas
from nx_engine.modules.security.identity.scim.directory import Directory, document_of, etag
from nx_engine.modules.security.identity.scim.messages import Document, ScimError, not_valid
from nx_engine.modules.security.identity.service import IdentityService
from nx_engine.modules.security.identity.sessions import SignedOutError
from nx_engine.modules.security.models import SyncedGroupRow, SyncedPersonRow

LARGEST_MESSAGE: Final = 5 * 1024 * 1024
"""(proposed) A group with 10,000 people is about 1 MB when it is sent as a whole."""
MOST_AT_ONCE: Final = 200
USUAL_PAGE: Final = 100


class ScimResponse(JSONResponse):
    media_type = "application/scim+json"


def error_answer(error: Exception) -> Response | None:
    """An error in the form of the standard. None: nobody knows this error."""
    kind = None
    if isinstance(error, ScimError):
        status, detail, kind = error.status, str(error), error.kind
    elif isinstance(error, RequestValidationError):
        status, detail = 400, "The request does not have the form of SCIM 2.0."
    elif isinstance(error, sa.exc.IntegrityError):
        # Two messages wrote the same at once, and the other one was first.
        status, detail, kind = 409, "Another message has just added the same.", "uniqueness"
    elif isinstance(error, SecurityError | AppError) and (known := problem_from(error)):
        status, detail = known.status_code, f"{error.detail} {error.next_step or ''}".strip()
    else:
        return None
    body = {"schemas": [messages.ERROR], "status": str(status), "detail": detail}
    headers = {"www-authenticate": "Bearer"} if status == 401 else None
    return ScimResponse(body | ({"scimType": kind} if kind else {}), status, headers)


class _Route(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        usual = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await usual(request)
            except Exception as error:
                answer = error_answer(error)
                if answer is None:
                    raise
                return answer

        return handle


class _Sender:
    """The login service that sent this request."""

    def __init__(self, request: Request) -> None:
        identity: IdentityService = _service()
        caller = who.caller()
        if caller is None or caller.provider_id is None:
            raise SignedOutError("Only a login service with its token may ask this.")
        self.provider_id: str = caller.provider_id
        self.directory: Directory = identity.directory
        self.directory.heard(self.provider_id)
        address = identity.options.address() or str(request.base_url).rstrip("/")
        self.place = f"{address}{SCIM_PLACE}"


async def _body(request: Request) -> object:
    body = b""
    async for part in request.stream():
        body += part
        if len(body) > LARGEST_MESSAGE:
            raise ScimError(413, "The message is too long. Send a large group in several parts.")
    try:
        return json.loads(body)
    except ValueError:
        raise not_valid("The message is no JSON.", "invalidSyntax") from None


Sender = Annotated[_Sender, Depends(_Sender)]
Body = Annotated[Any, Depends(_body)]
IfMatch = Annotated[str | None, Header()]
Filter = Annotated[str | None, Query(alias="filter", max_length=2_000)]
Start = Annotated[int, Query(alias="startIndex")]
Count = Annotated[int, Query()]
Attributes = Annotated[str | None, Query(max_length=2_000)]
Excluded = Annotated[str | None, Query(alias="excludedAttributes", max_length=2_000)]

ONLY: Final = {MARK: str(LOGIN_SERVICE)}

router = APIRouter(
    prefix="/scim/v2", route_class=_Route, default_response_class=ScimResponse, tags=["scim"]
)

# -- what this server can do ----------------------------------------------------------------- #


@router.get("/ServiceProviderConfig", openapi_extra=ONLY)
def get_scim_abilities(sender: Sender) -> Response:
    """Which parts of SCIM 2.0 this server has."""
    return ScimResponse(schemas.abilities(sender.place, MOST_AT_ONCE))


@router.get("/ResourceTypes", openapi_extra=ONLY)
def list_scim_resource_types(sender: Sender) -> Response:
    """Users and groups."""
    return _list(schemas.resource_types(sender.place))


@router.get("/ResourceTypes/{name}", openapi_extra=ONLY)
def get_scim_resource_type(sender: Sender, name: str) -> Response:
    """One of them."""
    return _one_of(schemas.resource_types(sender.place), name)


@router.get("/Schemas", openapi_extra=ONLY)
def list_scim_schemas(sender: Sender) -> Response:
    """The fields that this server keeps. It ignores all others."""
    return _list(schemas.schemas(sender.place))


@router.get("/Schemas/{name}", openapi_extra=ONLY)
def get_scim_schema(sender: Sender, name: str) -> Response:
    """The fields of a user or a group."""
    return _one_of(schemas.schemas(sender.place), name)


def _one_of(documents: Sequence[Document], name: str) -> Response:
    if found := next((it for it in documents if it["id"] == name), None):
        return ScimResponse(found)
    raise ScimError(404, "This server does not know it.")


def _list(documents: Sequence[Document], *, total: int | None = None, start: int = 1) -> Response:
    return ScimResponse(
        {
            "schemas": [messages.LIST],
            "totalResults": len(documents) if total is None else total,
            "startIndex": max(1, start),
            "itemsPerPage": len(documents),
            "Resources": list(documents),
        }
    )


# -- people -------------------------------------------------------------------------------------- #


@router.get("/Users", openapi_extra=ONLY)
def list_scim_users(
    sender: Sender,
    where: Filter = None,
    start: Start = 1,
    count: Count = USUAL_PAGE,
    attributes: Attributes = None,
    excluded: Excluded = None,
) -> Response:
    """The people that this login service has sent, a page at a time."""
    found = sender.directory.people(
        sender.provider_id, _terms(where), start=start, count=min(count, MOST_AT_ONCE)
    )
    people = [_shown(_user(sender, it), attributes, excluded) for it in found.items]
    return _list(people, total=found.total, start=start)


@router.post("/Users", status_code=201, openapi_extra=ONLY | leaves("security.synced_person_added"))
def add_scim_user(sender: Sender, body: Body) -> Response:
    """Add somebody to the list."""
    row = sender.directory.add_person(sender.provider_id, messages.person_from(body))
    return _resource(_user(sender, row), 201)


@router.get("/Users/{resource_id}", openapi_extra=ONLY)
def get_scim_user(
    sender: Sender, resource_id: str, attributes: Attributes = None, excluded: Excluded = None
) -> Response:
    """Somebody from the list."""
    row = sender.directory.person(sender.provider_id, resource_id)
    return _resource(_shown(_user(sender, row), attributes, excluded))


@router.put("/Users/{resource_id}", openapi_extra=ONLY | leaves("security.synced_person_changed"))
def replace_scim_user(
    sender: Sender, resource_id: str, body: Body, if_match: IfMatch = None
) -> Response:
    """Replace what the list says about somebody."""
    row = sender.directory.change_person(
        sender.provider_id,
        resource_id,
        lambda before: messages.person_from(body, before),
        if_match=if_match,
    )
    return _resource(_user(sender, row))


@router.patch(
    "/Users/{resource_id}",
    openapi_extra=ONLY | leaves("security.synced_person_changed", "security.person_shut_out"),
)
def change_scim_user(
    sender: Sender, resource_id: str, body: Body, if_match: IfMatch = None
) -> Response:
    """Change some fields. When `active` turns false, all sessions of this person end now."""
    row = sender.directory.change_person(
        sender.provider_id,
        resource_id,
        lambda before: messages.patch_person(before, body),
        if_match=if_match,
    )
    return _resource(_user(sender, row))


@router.delete(
    "/Users/{resource_id}",
    status_code=204,
    response_class=Response,
    openapi_extra=ONLY | leaves("security.synced_person_removed", "security.person_shut_out"),
)
def remove_scim_user(sender: Sender, resource_id: str) -> None:
    """Take somebody out of the list. All their sessions end now."""
    sender.directory.remove_person(sender.provider_id, resource_id)


def _user(sender: _Sender, row: SyncedPersonRow) -> Document:
    return {
        "schemas": [messages.USER],
        "id": row.id,
        **document_of(row),
        "meta": _meta(sender, "User", row),
    }


# -- groups -------------------------------------------------------------------------------------------- #


@router.get("/Groups", openapi_extra=ONLY)
def list_scim_groups(
    sender: Sender,
    where: Filter = None,
    start: Start = 1,
    count: Count = USUAL_PAGE,
    attributes: Attributes = None,
    excluded: Excluded = None,
) -> Response:
    """The groups that this login service has sent, a page at a time."""
    found = sender.directory.groups(
        sender.provider_id, _terms(where), start=start, count=min(count, MOST_AT_ONCE)
    )
    groups = [_group(sender, it, attributes, excluded) for it in found.items]
    return _list(groups, total=found.total, start=start)


@router.post("/Groups", status_code=201, openapi_extra=ONLY | leaves("security.synced_group_added"))
def add_scim_group(sender: Sender, body: Body) -> Response:
    """Add a group. A rule for a role finds it by its name or its `externalId`."""
    row = sender.directory.add_group(sender.provider_id, messages.group_from(body))
    return _resource(_group(sender, row), 201)


@router.get("/Groups/{resource_id}", openapi_extra=ONLY)
def get_scim_group(
    sender: Sender, resource_id: str, attributes: Attributes = None, excluded: Excluded = None
) -> Response:
    """A group with its members."""
    row = sender.directory.group(sender.provider_id, resource_id)
    return _resource(_group(sender, row, attributes, excluded))


@router.put("/Groups/{resource_id}", openapi_extra=ONLY | leaves("security.synced_group_changed"))
def replace_scim_group(
    sender: Sender, resource_id: str, body: Body, if_match: IfMatch = None
) -> Response:
    """Replace the name and all members."""
    row = sender.directory.change_group(
        sender.provider_id, resource_id, messages.group_from(body), if_match=if_match
    )
    return _resource(_group(sender, row))


@router.patch(
    "/Groups/{resource_id}",
    status_code=204,
    response_class=Response,
    openapi_extra=ONLY | leaves("security.synced_group_changed"),
)
def change_scim_group(
    sender: Sender, resource_id: str, body: Body, if_match: IfMatch = None
) -> None:
    """Add or remove members, or change the name. A large group comes in many of these."""
    sender.directory.change_group(
        sender.provider_id, resource_id, messages.patch_group(body), if_match=if_match
    )


@router.delete(
    "/Groups/{resource_id}",
    status_code=204,
    response_class=Response,
    openapi_extra=ONLY | leaves("security.synced_group_removed"),
)
def remove_scim_group(sender: Sender, resource_id: str) -> None:
    """Take a group out of the list. Its members lose the roles that came with it."""
    sender.directory.remove_group(sender.provider_id, resource_id)


def _group(
    sender: _Sender,
    row: SyncedGroupRow,
    attributes: str | None = None,
    excluded: str | None = None,
) -> Document:
    group: Document = {
        "schemas": [messages.GROUP],
        "id": row.id,
        "displayName": row.name,
        **({"externalId": row.external_id} if row.external_id else {}),
        "members": [],
        "meta": _meta(sender, "Group", row),
    }
    shown = _shown(group, attributes, excluded)
    if "members" in shown:
        shown["members"] = [
            {"value": it, "display": name, "$ref": f"{sender.place}/Users/{it}", "type": "User"}
            for it, name in sender.directory.members(row.id)
        ]
    return shown


# -- shared ------------------------------------------------------------------------------------------------- #


def _terms(where: str | None) -> Sequence[messages.Term]:
    return messages.terms(where) if where else []


def _meta(sender: _Sender, kind: str, row: SyncedPersonRow | SyncedGroupRow) -> Document:
    return {
        "resourceType": kind,
        "created": _time(row.created_at),
        "lastModified": _time(row.changed_at),
        "location": f"{sender.place}/{kind}s/{row.id}",
        "version": etag(row.version),
    }


def _time(value: Any) -> str:
    return str(value.isoformat(timespec="milliseconds")).replace("+00:00", "Z")


def _shown(document: Document, attributes: str | None, excluded: str | None) -> Document:
    """Whole fields only. `id` and `schemas` are always there (RFC 7644, section 3.9)."""
    only, without = _names(attributes), _names(excluded)
    return {
        name: value
        for name, value in document.items()
        if name in ("id", "schemas")
        or ((not only or name.lower() in only) and name.lower() not in without)
    }


def _names(text: str | None) -> set[str]:
    """`members`, `members.value` and `urn:…:Group:members` all mean the field `members`."""
    names = (text or "").split(",")
    return {it.strip().rpartition(":")[2].partition(".")[0].lower() for it in names} - {""}


def _resource(document: Mapping[str, Any], status: int = 200) -> Response:
    headers = {}
    if meta := document.get("meta"):
        headers = {"etag": meta["version"], "location": meta["location"]}
    return ScimResponse(document, status, headers)
