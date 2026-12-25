"""Who may see the files in Google Drive, as its list of permissions says it.

Google gives the whole list along with the names of the files in My Drive. In a shared drive the
app has to ask for each file. Files with the same people in the same folder are asked for once.
The pages of Google behind each choice are in ``docs/decisions/E08.7.md``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx

from nx_engine.contracts.sources import GranteeKind, GrantOrigin
from nx_engine.modules.sources import problems
from nx_engine.modules.sources.connectors import google
from nx_engine.modules.sources.connectors.base import ConnectionProblemError
from nx_engine.modules.sources.connectors.permissions import ANYONE, Granted, Permissions, Who
from nx_engine.modules.sources.connectors.web import Web, read_json

SERVICE = "Google Drive"
_ONE = (
    "id,type,emailAddress,domain,displayName,role,allowFileDiscovery,expirationTime,deleted,view,"
    "permissionDetails(inherited,inheritedFrom)"
)
FIELDS = (
    "id,name,mimeType,trashed,parents,permissionIds,hasAugmentedPermissions,"
    f"permissions({_ONE}),shortcutDetails(targetId,targetMimeType,targetResourceKey)"
)
_ON_A_PAGE = "100"


class DrivePermissions:
    def __init__(self, web: Web, *, api: str, key_for: Callable[[str], dict[str, str]]) -> None:
        self._web = web
        self._api = api
        self._key_for = key_for
        self._same: dict[object, Permissions] = {}

    def of(self, entry: Mapping[str, Any], names: Mapping[str, str]) -> Permissions:
        """``names`` are those of the folders. A folder without a name is the drive itself."""
        listed = entry.get("permissions")
        if listed is not None:
            return Permissions((_gate(listed, names),))
        people = frozenset(entry.get("permissionIds") or ())
        same = people, tuple(entry.get("parents") or ()), entry.get("hasAugmentedPermissions")
        if not people:
            return self._ask(entry["id"], names)
        if same not in self._same:
            self._same[same] = self._ask(entry["id"], names)
        return self._same[same]

    def _ask(self, file: str, names: Mapping[str, str]) -> Permissions:
        question = {
            "fields": f"nextPageToken,permissions({_ONE})",
            "pageSize": _ON_A_PAGE,
            "supportsAllDrives": "true",
        }
        url = f"{self._api}/files/{quote(file)}/permissions"
        entries: list[Mapping[str, Any]] = []
        response = self._web.get(url, question, self._key_for(file))
        while response.is_success:
            page = read_json(response, SERVICE)
            entries += page.get("permissions", ())
            following = str(page.get("nextPageToken") or "")
            if not following:
                return Permissions((_gate(entries, names),))
            response = self._web.get(url, {**question, "pageToken": following}, self._key_for(file))
        if response.status_code in {httpx.codes.FORBIDDEN, httpx.codes.NOT_FOUND}:
            return Permissions(problem=_NOT_SHOWN)
        reason = google.error_of(response).reason or f"status {response.status_code}"
        if response.is_server_error:
            raise ConnectionProblemError(
                f"{SERVICE} did not say who may see the files ({reason}).",
                "Sync again later. What was known before stays.",
                code="refused",
            )
        return Permissions(problem=problems.permissions_not_told(f"Google answers “{reason}”"))


_NOT_SHOWN = problems.permissions_not_told(
    "Google shows who may see a file only to those who may share it",
    "Ask the owner to let the account of the app share this file, as the guide says. Or enter by "
    "hand who may see these documents.",
)


def _gate(entries: Iterable[Mapping[str, Any]], names: Mapping[str, str]) -> tuple[Granted, ...]:
    return tuple(_granted(entries, names))


def _granted(entries: Iterable[Mapping[str, Any]], names: Mapping[str, str]) -> Iterator[Granted]:
    for entry in entries:
        # A view is a published copy, or a name without its content.
        if entry.get("view") or _is_over(entry):
            continue
        who = _who(entry)
        if who is None:
            continue
        by_link = entry.get("allowFileDiscovery") is False
        origin, through = GrantOrigin.LINK if by_link else GrantOrigin.DOCUMENT, ""
        details = entry.get("permissionDetails") or ()
        if details and not by_link and all(it.get("inherited") for it in details):
            through = names.get(str(details[0].get("inheritedFrom") or ""), "")
            # Without its ID, Google only says that it comes from above.
            is_place = details[0].get("inheritedFrom") and not through
            origin = GrantOrigin.PLACE if is_place else GrantOrigin.ABOVE
        yield Granted(who, origin, through)


def _who(entry: Mapping[str, Any]) -> Who | None:
    key, name = str(entry.get("id") or ""), str(entry.get("displayName") or "")
    mail = str(entry.get("emailAddress") or "") or None
    is_gone = bool(entry.get("deleted"))
    match entry.get("type"):
        case "user":
            return Who(GranteeKind.PERSON, key, name or mail or key, mail, is_gone=is_gone)
        case "group":
            return Who(GranteeKind.GROUP, key, name or mail or key, mail, is_gone=is_gone)
        case "domain":
            domain = str(entry.get("domain") or name)
            return Who(GranteeKind.COMPANY, f"domain/{domain}", f"Everybody at {domain}")
        case "anyone":
            return ANYONE
    return None


def _is_over(entry: Mapping[str, Any]) -> bool:
    try:
        return datetime.fromisoformat(str(entry["expirationTime"])) < datetime.now(UTC)
    except (KeyError, ValueError, TypeError):
        return False
