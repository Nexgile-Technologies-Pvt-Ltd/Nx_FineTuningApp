"""Azure Blob Storage, asked through its REST interface.

There are four ways in: an access key of the storage account, a shared access signature (a
token that names what it allows), an app registration, or the account of a user. The choices and
the pages of Microsoft behind them are in ``docs/decisions/E08.3.md``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
from collections.abc import Callable, Generator, Mapping
from datetime import UTC, datetime
from email.utils import format_datetime, parsedate_to_datetime
from typing import ClassVar
from urllib.parse import parse_qsl, quote, unquote
from xml.etree.ElementTree import Element

import httpx

from nx_engine.contracts.security import SecretNeedsEntryError, SecretNotFoundError, Security
from nx_engine.modules.sources import problems
from nx_engine.modules.sources.connectors.base import (
    Access,
    ConnectionProblemError,
    Place,
    PlaceKind,
)
from nx_engine.modules.sources.connectors.objects import (
    ListPage,
    ObjectStore,
    StoredObject,
    encode_key,
    error_of,
    number_of,
    read_xml,
    text_of,
)
from nx_engine.modules.sources.connectors.web import Web
from nx_engine.modules.sources.problems import Problem

SERVICE = "Azure Blob Storage"
#: The version of the REST interface that this file was written for.
API_VERSION = "2021-12-02"
STORAGE_SCOPES = ("https://storage.azure.com/.default",)
READER_ROLE = "Storage Blob Data Reader"

_ERROR_HEADER = "x-ms-error-code"
_ON_A_PAGE = 2000
_BY_KEY = (
    "content-encoding", "content-language", "content-length", "content-md5", "content-type",
    "date", "if-modified-since", "if-match", "if-none-match", "if-unmodified-since", "range",
)  # fmt: skip


class SharedKeyAuth(httpx.Auth):
    """Signs each question with a key of the storage account.

    https://learn.microsoft.com/rest/api/storageservices/authorize-with-shared-key"""

    def __init__(self, account: str, key: Callable[[], str]) -> None:
        self._account = account
        self._key = key

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        request.headers["x-ms-date"] = format_datetime(datetime.now(UTC), usegmt=True)
        try:
            key = base64.b64decode(self._key(), validate=True)
        except (binascii.Error, ValueError):
            raise _wrong_key() from None
        signature = hmac.new(key, self.text_to_sign(request).encode(), hashlib.sha256).digest()
        request.headers["Authorization"] = (
            f"SharedKey {self._account}:{base64.b64encode(signature).decode()}"
        )
        yield request

    def text_to_sign(self, request: httpx.Request) -> str:
        headers = request.headers
        lines = [request.method, *(headers.get(name, "") for name in _BY_KEY)]
        ours = sorted(name for name in headers if name.startswith("x-ms-"))
        lines += [f"{name}:{' '.join(headers[name].split())}" for name in ours]
        values: dict[str, list[str]] = {}
        for name, value in parse_qsl(request.url.query.decode(), keep_blank_values=True):
            values.setdefault(name.lower(), []).append(value)
        path = request.url.raw_path.partition(b"?")[0].decode()
        place = [f"/{self._account}{path}"]
        place += [f"{name}:{','.join(sorted(values[name]))}" for name in sorted(values)]
        return "\n".join(lines + place)


class SignatureAuth(httpx.Auth):
    """Adds a shared access signature. It has to be a part of the address."""

    def __init__(self, token: Callable[[], str]) -> None:
        self._token = token

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        token = self._token().strip().lstrip("?")
        query = request.url.query.decode()
        request.url = request.url.copy_with(query=f"{query}&{token}".strip("&").encode())
        yield request


class AzureBlobConnector(ObjectStore):
    kind: ClassVar[str] = "azure_blob"
    service = SERVICE
    place_kind = PlaceKind.CONTAINER

    def __init__(
        self,
        access: Access,
        auth: httpx.Auth,
        *,
        address: str,
        container: str = "",
        prefix: str = "",
        uses_role: bool = False,
        close: Callable[[], None] = lambda: None,
    ) -> None:
        """``uses_role`` for a sign-in with Microsoft Entra, where a role says what is allowed."""
        web = Web(
            access,
            service=SERVICE,
            auth=auth,
            headers={"x-ms-version": API_VERSION, "Accept-Encoding": "identity"},
        )
        super().__init__(access, web, place=container, prefix=prefix)
        self._base = address.rstrip("/")
        self._uses_role = uses_role
        self._also_close = close

    def close(self) -> None:
        super().close()
        self._also_close()

    def _page(
        self,
        place: str,
        prefix: str,
        after: str | None,
        *,
        by_folder: bool = False,
        limit: int | None = None,
    ) -> ListPage:
        question = {
            "restype": "container",
            "comp": "list",
            # Tells a folder of Data Lake Storage from an empty file.
            "include": "metadata",
            "maxresults": str(limit or _ON_A_PAGE),
        }
        if prefix:
            question["prefix"] = prefix
        if after is not None:
            question["marker"] = after
        if by_folder:
            question["delimiter"] = "/"
        response = self._web.get(f"{self._base}/{quote(place, safe='$')}?{_query(question)}")
        if not response.is_success:
            raise self._refusal(response, place)
        found = read_xml(response, SERVICE)
        if found.tag != "EnumerationResults" or found.find("NextMarker") is None:
            raise self._ended_too_early()
        return ListPage(
            [_as_object(entry) for entry in found.iterfind("Blobs/Blob")],
            [_name(entry) for entry in found.iterfind("Blobs/BlobPrefix")],
            text_of(found, "NextMarker") or None,
        )

    def _address(self, key: str) -> str:
        return f"{self._base}/{quote(self._place, safe='$')}/{encode_key(key)}"

    def _all_places(self) -> list[Place]:
        places: list[Place] = []
        after: str | None = None
        while True:
            question = {"comp": "list"} | ({"marker": after} if after else {})
            response = self._web.get(f"{self._base}/?{_query(question)}")
            if not response.is_success:
                raise self._refusal(response, "")
            found = read_xml(response, SERVICE)
            for container in found.iterfind("Containers/Container"):
                name = text_of(container, "Name")
                if name:
                    places.append(self._place_line(name))
            following = text_of(found, "NextMarker")
            if not following or following == after:
                return places
            after = following

    def _place_settings(self, place: str, prefix: str) -> dict[str, str]:
        return {"container": place, "prefix": prefix}

    # When the store says no

    def _problem_of(self, response: httpx.Response, key: str) -> Problem:
        code = error_of(response, _ERROR_HEADER)["Code"]
        if response.status_code == httpx.codes.NOT_FOUND:
            return problems.gone()
        if code in {"BlobArchived", "BlobBeingRehydrated"}:
            return problems.archived()
        if code in {"AuthorizationPermissionMismatch", "AuthorizationResourceTypeMismatch"}:
            return problems.no_permission(ask_for=self._needs("read"))
        if response.status_code in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            why = self._refusal(response, self._place)
            return Problem(problems.ProblemCode.NO_PERMISSION, why.detail, why.next_step)
        return problems.refused_by_source(
            f"status {response.status_code}{f', {code}' if code else ''}"
        )

    def _needs(self, what: str) -> str:
        """What to ask the owner for."""
        if self._uses_role:
            return f"the role “{READER_ROLE}” on the container “{self._place}”"
        letter = {"read": "Read (r)", "list": "List (l)"}[what]
        return f"a shared access signature with the permission “{letter}”"

    def _refusal(self, response: httpx.Response, place: str) -> ConnectionProblemError:
        error = error_of(response, _ERROR_HEADER)
        code, status = error["Code"], response.status_code
        detail = error.get("AuthenticationErrorDetail", "")
        if code in _WHY:
            return ConnectionProblemError(*_WHY[code], code="not_allowed")
        if code == "AuthenticationFailed" and "time" in detail:
            return ConnectionProblemError(
                "The shared access signature is not valid any more, or not yet.",
                "Ask for a new one, and enter it under Change. Check the clock of this computer "
                "as well.",
                code="keys_not_valid",
            )
        if code == "AuthenticationFailed" and not self._uses_role:
            return _wrong_key()
        if code == "InvalidResourceName" or status == httpx.codes.NOT_FOUND:
            return ConnectionProblemError(
                f"The storage account has no container “{place}”.",
                "Check the name, or choose the container again.",
                code="place_not_found",
            )
        if status in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            if not place:
                return ConnectionProblemError(
                    "The app may not list the containers of this storage account. It does not "
                    "need to.",
                    "Open the source, choose Change, and enter the name of the container.",
                    code="list_not_allowed",
                )
            return ConnectionProblemError(
                f"The app may not list the files in the container “{place}”.",
                f"Ask the owner for {self._needs('list')}. The guide of this source says how.",
                code="not_allowed",
            )
        said = error.get("Message", "").partition("\n")[0][:300]
        return ConnectionProblemError(
            f"{SERVICE} did not answer the question (status {status}"
            f"{f', {code}' if code else ''}). It says: {said or 'nothing more'}",
            "Try again later. If this happens again, show this message to your administrator.",
            code="refused",
        )


_WHY = {
    "KeyBasedAuthenticationNotPermitted": (
        "This storage account does not accept access keys.",
        "Choose another way to sign in under Change, for example your Microsoft account.",
    ),
    "AuthorizationFailure": (
        "The network rules of the storage account keep this computer out.",
        "Ask the administrator to allow the address of your network under “Networking” of the "
        "storage account.",
    ),
    "AuthorizationSourceIPMismatch": (
        "The shared access signature is only for other addresses of the internet.",
        "Ask for one that allows the address of your network.",
    ),
    "AuthorizationServiceMismatch": (
        "The shared access signature is for another service of the storage account.",
        "Ask for one for the service “Blob”.",
    ),
    "InvalidAuthenticationInfo": (
        "The storage account does not accept this sign-in.",
        "Check whether the account and the sign-in belong to the same company.",
    ),
}
"""https://learn.microsoft.com/rest/api/storageservices/sas-error-codes and
https://learn.microsoft.com/troubleshoot/azure/azure-storage/blobs/authentication/storage-troubleshoot-403-errors
"""


def secret_reader(security: Security, name: str, label: str) -> Callable[[], str]:
    def read() -> str:
        try:
            return security.secrets.get(name).reveal().strip()
        except (SecretNotFoundError, SecretNeedsEntryError):
            raise ConnectionProblemError(
                f"The {label} of this source is not on this computer.",
                f"Open this source, choose Change, and enter the {label}.",
                code="secret_needed",
            ) from None

    return read


def not_allowed(client_id: str) -> ConnectionProblemError:
    """The app registration misses something that only an administrator can give."""
    return ConnectionProblemError(
        "Your administrator has not allowed the app to read from Azure Storage.",
        f"Ask for the permission “user_impersonation” of Azure Storage for the app registration "
        f"{client_id}, with admin consent.",
        code="not_allowed",
    )


def _wrong_key() -> ConnectionProblemError:
    return ConnectionProblemError(
        "The access key or the shared access signature does not fit this storage account.",
        "Copy it again as a whole, and enter it under Change. Somebody may have made a new one.",
        code="keys_not_valid",
    )


def _as_object(entry: Element) -> StoredObject:
    values = entry.find("Properties")
    if values is None:
        return StoredObject(_name(entry), None, None)
    etag = text_of(values, "Etag")
    metadata = entry.find("Metadata")
    marks = {} if metadata is None else {part.tag.lower(): part.text or "" for part in metadata}
    tier = text_of(values, "AccessTier")
    return StoredObject(
        key=_name(entry),
        size=number_of(values, "Content-Length"),
        # The list gives it without the quotes that belong to it.
        version=etag if not etag or etag.startswith('"') else f'"{etag}"',
        modified_at=_time(text_of(values, "Last-Modified")),
        created_at=_time(text_of(values, "Creation-Time")),
        is_folder=text_of(values, "ResourceType") == "directory"
        or marks.get("hdi_isfolder", "").lower() == "true",
        problem=problems.archived() if tier == "Archive" else None,
    )


def _name(entry: Element) -> str:
    name = entry.find("Name")
    text = (name.text if name is not None else None) or ""
    is_encoded = name is not None and name.get("Encoded", "").lower() == "true"
    return unquote(text) if is_encoded else text


def _query(values: Mapping[str, str]) -> str:
    return "&".join(
        f"{quote(name, safe='')}={quote(text, safe='')}" for name, text in values.items()
    )


def _time(text: str | None) -> datetime | None:
    try:
        return parsedate_to_datetime(text) if text else None
    except ValueError:
        return None
