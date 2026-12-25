"""An entry of the activity log in the two formats that SIEM tools know.

- OCSF 1.3.0, class Entity Management, as JSON: https://schema.ocsf.io/1.3.0/classes/entity_management
- CEF in a syslog message (RFC 5424), for tools that listen for syslog

Both carry the number and the digest of the entry, so whoever has the events can prove later that nobody
replaced the log in the app.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import platform
import re
from collections.abc import Callable, Mapping
from datetime import UTC
from typing import Any, Final

from nx_engine import __version__
from nx_engine.contracts.security import (
    ActorKind,
    AuditCategory,
    AuditEntry,
    AuditResult,
    DetailValue,
)
from nx_engine.modules.security.audit.service import EMERGENCY

VENDOR: Final = "Nexgile"
PRODUCT: Final = "Nx FineTuningApp"
OCSF: Final = "1.3.0"

_INFORMATIONAL, _LOW, _MEDIUM, _HIGH = 1, 2, 3, 4
_CEF_SEVERITY: Final = {_INFORMATIONAL: 1, _LOW: 3, _MEDIUM: 5, _HIGH: 8}
_SYSLOG_SEVERITY: Final = {_INFORMATIONAL: 6, _LOW: 5, _MEDIUM: 4, _HIGH: 2}
_LOCAL0: Final = 16
"""The facility of the syslog messages. Every syslog service knows it by this name."""
_LONGEST_DETAILS: Final = 4_000
"""What one field of CEF can hold."""


def severity_of(entry: AuditEntry) -> int:
    """In the numbers of OCSF."""
    if entry.action.startswith("security.emergency_"):
        return _HIGH
    if entry.result in (AuditResult.FAILED, AuditResult.REFUSED) or EMERGENCY in entry.details:
        return _MEDIUM
    if entry.category in (AuditCategory.SECURITY, AuditCategory.POLICY_CHANGE):
        return _LOW
    return _INFORMATIONAL


# -- short forms instead of names ----------------------------------------------------------------- #

type Shorten = Callable[[str], str]

_SPOKEN_BY_THE_APP: Final = frozenset(
    {"because", "category", "kind", "needs", "purpose", "reason", "reason_code", "state"}
)
"""Details with words of the app itself. Any other text could be somebody's name."""
_A_NUMBER_OR_ID: Final = re.compile(r"[0-9a-f]{12,}|[0-9a-f-]{36}|[0-9][0-9T:.+Z-]*")


def short_form(key: bytes) -> Shorten:
    """The same name always gives the same short form, so a SIEM can still count and compare. Without
    the key, nobody can try out names until one fits."""

    def shorten(name: str) -> str:
        found = hmac.new(key, name.strip().casefold().encode(), hashlib.sha256).hexdigest()
        return f"~{found[:12]}"

    return shorten


def _details(entry: AuditEntry, shorten: Shorten | None) -> Mapping[str, DetailValue]:
    if shorten is None:
        return entry.details
    return {
        name: shorten(value)
        if isinstance(value, str)
        and value
        and name not in _SPOKEN_BY_THE_APP
        and not name.endswith("_id")
        and not _A_NUMBER_OR_ID.fullmatch(value)
        else value
        for name, value in entry.details.items()
    }


def _name(entry: AuditEntry, shorten: Shorten | None) -> str:
    is_a_person = entry.actor.kind is ActorKind.USER
    return shorten(entry.actor.name) if shorten and is_a_person else entry.actor.name


# -- OCSF --------------------------------------------------------------------------------------------- #

_CREATED, _READ, _UPDATED, _DELETED, _OTHER = 1, 2, 3, 4, 99
_VERBS: Final = {
    "added": _CREATED, "created": _CREATED, "made": _CREATED,
    "read": _READ, "opened": _READ, "exported": _READ,
    "changed": _UPDATED, "updated": _UPDATED,
    "deleted": _DELETED, "removed": _DELETED,
}  # fmt: skip
_CAPTIONS: Final = {_CREATED: "Create", _READ: "Read", _UPDATED: "Update", _DELETED: "Delete"}
_STATUS: Final = {
    AuditResult.SUCCEEDED: (1, "Success"),
    AuditResult.FAILED: (2, "Failure"),
    AuditResult.REFUSED: (2, "Failure"),
}


def ocsf(entry: AuditEntry, shorten: Shorten | None = None) -> dict[str, Any]:
    """One class for everything, because each entry says who did what to which object."""
    activity = _VERBS.get(entry.action.rsplit("_", 1)[-1].rsplit(".", 1)[-1], _OTHER)
    status_id, status = _STATUS.get(entry.result, (99, entry.result.value))
    severity = severity_of(entry)
    user: dict[str, Any] = {"name": _name(entry, shorten)}
    if entry.actor.id:
        user["uid"] = entry.actor.id
    found: dict[str, Any] = {
        "class_uid": 3004,
        "class_name": "Entity Management",
        "category_uid": 3,
        "category_name": "Identity & Access Management",
        "activity_id": activity,
        "activity_name": _CAPTIONS.get(activity, entry.action),
        "type_uid": 300_400 + activity,
        "severity_id": severity,
        "time": int(entry.at.timestamp() * 1000),
        "status_id": status_id,
        "status": status,
        "message": _in_words(entry.action),
        "metadata": {
            "version": OCSF,
            "product": {"vendor_name": VENDOR, "name": PRODUCT, "version": __version__},
            "uid": entry.id,
            "event_code": entry.action,
            "sequence": entry.number,
            "log_name": "activity",
        },
        "actor": {"user": user},
        "entity": {"type": entry.object_type, "uid": entry.object_id},
        "unmapped": {
            "actor_kind": entry.actor.kind.value,
            "category": entry.category.value,
            "result": entry.result.value,
            "project_id": entry.project_id,
            "details": dict(_details(entry, shorten)),
            "previous_digest": entry.previous_digest,
            "digest": entry.digest,
        },
    }
    if use := entry.details.get(EMERGENCY):
        found["metadata"]["correlation_uid"] = str(use)
    return found


# -- CEF in syslog ------------------------------------------------------------------------------------ #


def cef(entry: AuditEntry, shorten: Shorten | None = None) -> str:
    severity = _CEF_SEVERITY[severity_of(entry)]
    head = (VENDOR, PRODUCT, __version__, entry.action, _in_words(entry.action))
    details = json.dumps(dict(_details(entry, shorten)), ensure_ascii=False, separators=(",", ":"))
    fields = {
        "rt": int(entry.at.timestamp() * 1000),
        "externalId": entry.number,
        "suser": _name(entry, shorten),
        "suid": entry.actor.id,
        "act": entry.action,
        "outcome": entry.result.value,
        "cat": entry.category.value,
        "cs1Label": "objectType", "cs1": entry.object_type,
        "cs2Label": "objectId", "cs2": entry.object_id,
        "cs3Label": "projectId", "cs3": entry.project_id or "",
        "cs4Label": "details", "cs4": details[:_LONGEST_DETAILS],
        "cs5Label": "digest", "cs5": entry.digest,
        "cs6Label": "emergencyAccess", "cs6": entry.details.get(EMERGENCY, ""),
    }  # fmt: skip
    empty = {name for name, value in fields.items() if value == ""}
    said = " ".join(
        f"{name}={_escaped(value)}"
        for name, value in fields.items()
        if name not in empty and name.removesuffix("Label") not in empty
    )
    return "|".join(("CEF:0", *map(_head_escaped, head), str(severity), said))


def syslog(entry: AuditEntry, shorten: Shorten | None = None, *, host: str | None = None) -> bytes:
    """https://www.rfc-editor.org/rfc/rfc5424#section-6"""
    priority = _LOCAL0 * 8 + _SYSLOG_SEVERITY[severity_of(entry)]
    at = entry.at.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    host = re.sub(r"[^\x21-\x7e]", "", host or platform.node())[:255] or "-"
    return f"<{priority}>1 {at} {host} NxFineTuningApp - activity - {cef(entry, shorten)}".encode()


def _in_words(action: str) -> str:
    """`security.role_rule_added` becomes `security: role rule added`."""
    return action.replace(".", ": ", 1).replace("_", " ")


def _head_escaped(text: str) -> str:
    return re.sub(r"([\\|])", r"\\\1", _one_line(text))


def _escaped(value: object) -> str:
    return re.sub(r"([\\=])", r"\\\1", _one_line(str(value)))


def _one_line(text: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f\x85\u2028\u2029]+", " ", text)
