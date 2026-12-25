"""What this server says about itself (RFC 7643, sections 5 to 7)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final

from nx_engine.modules.security.identity.scim.messages import GROUP, USER, Document

_CONFIG: Final = "urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"
_TYPE: Final = "urn:ietf:params:scim:schemas:core:2.0:ResourceType"
_SCHEMA: Final = "urn:ietf:params:scim:schemas:core:2.0:Schema"


def abilities(place: str, most: int) -> Document:
    return {
        "schemas": [_CONFIG],
        "patch": {"supported": True},
        "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
        "filter": {"supported": True, "maxResults": most},
        "changePassword": {"supported": False},
        "sort": {"supported": False},
        "etag": {"supported": True},
        "authenticationSchemes": [
            {
                "type": "oauthbearertoken",
                "name": "Token",
                "description": "An admin makes this token in the app, for this login service only.",
                "primary": True,
            }
        ],
        "meta": {
            "resourceType": "ServiceProviderConfig",
            "location": f"{place}/ServiceProviderConfig",
        },
    }


def resource_types(place: str) -> Sequence[Document]:
    return [
        {
            "schemas": [_TYPE],
            "id": name,
            "name": name,
            "endpoint": f"/{name}s",
            "description": description,
            "schema": schema,
            "meta": {"resourceType": "ResourceType", "location": f"{place}/ResourceTypes/{name}"},
        }
        for name, description, schema in (
            ("User", "Somebody who may use this server", USER),
            ("Group", "A group that can have roles on this server", GROUP),
        )
    ]


def schemas(place: str) -> Sequence[Document]:
    name = [_field("formatted"), _field("givenName"), _field("familyName")]
    emails = [_field("value"), _field("type"), _field("primary", "boolean")]
    members = [
        _field("value", mutability="immutable"),
        _field("$ref", "reference", mutability="immutable", referenceTypes=["User"]),
        _field("display", mutability="readOnly"),
    ]
    fields = {
        "User": [
            _field("userName", required=True, uniqueness="server"),
            _field("name", "complex", subAttributes=name),
            _field("displayName"),
            _field("emails", "complex", multiValued=True, subAttributes=emails),
            _field("active", "boolean"),
        ],
        "Group": [
            _field("displayName", required=True, uniqueness="server"),
            _field("members", "complex", multiValued=True, subAttributes=members),
        ],
    }
    return [
        {
            "schemas": [_SCHEMA],
            "id": schema,
            "name": kind,
            "description": f"The fields of a {kind.lower()} that this server keeps",
            "attributes": fields[kind],
            "meta": {"resourceType": "Schema", "location": f"{place}/Schemas/{schema}"},
        }
        for kind, schema in (("User", USER), ("Group", GROUP))
    ]


def _field(name: str, kind: str = "string", **more: Any) -> Document:
    field: Document = {
        "name": name,
        "type": kind,
        "multiValued": False,
        "description": name,
        "required": False,
        "mutability": "readWrite",
        "returned": "default",
    }
    if kind in ("string", "reference"):
        field |= {"caseExact": False, "uniqueness": "none"}
    return field | more
