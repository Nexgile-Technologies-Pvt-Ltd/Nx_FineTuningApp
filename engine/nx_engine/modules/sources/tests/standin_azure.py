"""A made-up storage account of Azure, in the memory of the test.

The shape of each answer follows the examples in the documentation of Microsoft, which are
named in ``docs/decisions/E08.3.md``. It checks each signature by itself. Nothing here ran
against a real account, and every name and key is made up.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, unquote
from xml.sax.saxutils import escape

import httpx

from nx_engine.modules.sources.tests.standin_sharepoint import LOGIN, StandInSharePoint

ACCOUNT = "contosoclaims"
HOST = f"{ACCOUNT}.blob.core.windows.net"
CONTAINER = "claims-documents"
KEY = base64.b64encode(b"made up, and as long as a real key of an account ....").decode()


@dataclass
class Blob:
    content: bytes
    change: int
    properties: dict[str, str] = field(default_factory=dict)
    metadata: dict[str, str] = field(default_factory=dict)

    @property
    def etag(self) -> str:
        return f"0x8DD{self.change:012X}"


class StandInAzure:
    """Give ``answer`` to ``FakeEgress(respond=…)``."""

    def __init__(self, *, page_size: int = 5000) -> None:
        self.page_size = page_size
        self.containers: dict[str, dict[str, Blob]] = {CONTAINER: {}}
        self.signature: dict[str, str] | None = None
        """The parts of a shared access signature that is good, with ``sp`` for its rights."""
        self.microsoft = StandInSharePoint()
        """Only its sign-in is used."""
        self.has_role = True
        self.calls: list[httpx.Request] = []
        self.troubles: list[httpx.Response] = []
        self.actions: Counter[str] = Counter()
        self._changes = 0

    def put(
        self,
        key: str,
        content: bytes,
        *,
        container: str = CONTAINER,
        metadata: Mapping[str, str] | None = None,
        **properties: str,
    ) -> None:
        self._changes += 1
        self.containers.setdefault(container, {})[key] = Blob(
            content, self._changes, properties, dict(metadata or {})
        )

    def delete(self, key: str) -> None:
        del self.containers[CONTAINER][key]

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == LOGIN:
            return self.microsoft.answer(request)
        assert (request.method, request.url.host) == ("GET", HOST)
        assert request.headers["x-ms-version"] == "2021-12-02"
        self.calls.append(request)
        if self.troubles:
            return self.troubles.pop(0)
        asked = {name: values[0] for name, values in _query(request).items()}
        container, _, key = unquote(request.url.raw_path.partition(b"?")[0].decode())[1:].partition(
            "/"
        )
        needs = "r" if key else "l"
        refused = self._refuse(request, asked, needs, container)
        if refused is not None:
            return refused
        self.actions[needs] += 1
        if not container:
            names = "".join(f"<Container><Name>{n}</Name></Container>" for n in self.containers)
            return _xml(f"<Containers>{names}</Containers><NextMarker />")
        if container not in self.containers:
            return error(404, "ContainerNotFound", "The specified container does not exist.")
        blobs = self.containers[container]
        if not key:
            assert (asked["restype"], asked["comp"]) == ("container", "list")
            return self._list(blobs, asked)
        blob = blobs.get(key)
        if blob is None:
            return error(404, "BlobNotFound", "The specified blob does not exist.")
        if blob.properties.get("AccessTier") == "Archive":
            return error(409, "BlobArchived", "Not permitted on an archived blob.")
        if request.headers.get("If-Match", f'"{blob.etag}"') != f'"{blob.etag}"':
            return error(412, "ConditionNotMet", "The condition is not met.")
        return httpx.Response(200, stream=httpx.ByteStream(blob.content))

    def _refuse(
        self, request: httpx.Request, asked: Mapping[str, str], needs: str, container: str
    ) -> httpx.Response | None:
        permission = (
            "This request is not authorized to perform this operation using this permission"
        )
        given = request.headers.get("Authorization", "")
        if given.startswith("Bearer "):
            if given.removeprefix("Bearer ") not in self.microsoft.good_tokens:
                return error(401, "InvalidAuthenticationInfo", "made up")
            if self.has_role:
                return None
            return error(403, "AuthorizationPermissionMismatch", permission)
        if given:
            if given == f"SharedKey {ACCOUNT}:{signature_of(request, KEY)}":
                return None
            return error(403, "AuthenticationFailed", "made up", detail="The MAC signature …")
        assert self.signature is not None, "nobody signed this question"
        if any(asked.get(name) != value for name, value in self.signature.items()):
            return error(403, "AuthenticationFailed", "made up", detail="Signature did not match")
        if self.signature["sr"] == "c" and not container:
            return error(403, "AuthorizationResourceTypeMismatch", "made up")
        if needs not in self.signature["sp"]:
            return error(403, "AuthorizationPermissionMismatch", permission)
        return None

    def _list(self, blobs: Mapping[str, Blob], asked: Mapping[str, str]) -> httpx.Response:
        prefix, after = asked.get("prefix", ""), asked.get("marker", "")
        size = min(int(asked["maxresults"]), self.page_size)
        lines: dict[str, str] = {}
        for key in sorted(blobs, key=lambda name: name.encode()):
            rest = key.removeprefix(prefix)
            if not key.startswith(prefix):
                continue
            if "delimiter" in asked and asked["delimiter"] in rest:
                folder = prefix + rest.partition(asked["delimiter"])[0] + asked["delimiter"]
                lines[folder] = f"<BlobPrefix>{_name(folder)}</BlobPrefix>"
            else:
                lines[key] = _entry(key, blobs[key])
        waiting = [key for key in lines if key > after] if after else list(lines)
        page = waiting[:size]
        more = f"<NextMarker>{escape(page[-1])}</NextMarker>" if len(waiting) > size else None
        body = "".join(lines[key] for key in page)
        return _xml(f"<Blobs>{body}</Blobs>{more or '<NextMarker />'}")


def signature_of(request: httpx.Request, key: str) -> str:
    """https://learn.microsoft.com/rest/api/storageservices/authorize-with-shared-key

    Written out line by line, without a look at the connector."""
    head = request.headers
    text = f"GET\n\n\n\n\n\n\n\n{head.get('if-match', '')}\n\n\n{head.get('range', '')}\n"
    for name in ("x-ms-date", "x-ms-version"):
        text += f"{name}:{head[name]}\n"
    text += f"/{ACCOUNT}{request.url.raw_path.partition(b'?')[0].decode()}"
    for name, values in sorted(_query(request).items()):
        text += f"\n{name}:{','.join(values)}"
    signed = hmac.new(base64.b64decode(key), text.encode("utf-8"), hashlib.sha256)
    return base64.b64encode(signed.digest()).decode()


def error(status: int, code: str, message: str, detail: str = "") -> httpx.Response:
    more = f"<AuthenticationErrorDetail>{detail}</AuthenticationErrorDetail>" if detail else ""
    return httpx.Response(
        status,
        headers={"x-ms-error-code": code},
        text='\ufeff<?xml version="1.0" encoding="utf-8"?><Error>'
        f"<Code>{code}</Code><Message>{message}\nRequestId:made-up</Message>{more}</Error>",
    )


def _query(request: httpx.Request) -> dict[str, Any]:
    return parse_qs(request.url.query.decode(), keep_blank_values=True)


def _entry(key: str, blob: Blob) -> str:
    values = {
        "Creation-Time": "Mon, 05 Jan 2026 08:00:00 GMT",
        "Last-Modified": "Thu, 05 Feb 2026 08:00:00 GMT",
        "Etag": blob.etag,
        "Content-Length": str(len(blob.content)),
        "BlobType": "BlockBlob",
        "AccessTier": "Hot",
        **blob.properties,
    }
    inner = "".join(f"<{name}>{escape(text)}</{name}>" for name, text in values.items())
    metadata = "".join(f"<{name}>{text}</{name}>" for name, text in blob.metadata.items())
    return (
        f"<Blob>{_name(key)}<Properties>{inner}</Properties>"
        f"<Metadata>{metadata}</Metadata><OrMetadata /></Blob>"
    )


def _name(key: str) -> str:
    if "\ufffe" in key or "\uffff" in key:
        encoded = "".join(f"%{byte:02X}" for byte in key.encode())
        return f'<Name Encoded="true">{encoded}</Name>'
    return f"<Name>{escape(key)}</Name>"


def _xml(inner: str) -> httpx.Response:
    return httpx.Response(
        200,
        text=f'\ufeff<?xml version="1.0" encoding="utf-8"?>'
        f'<EnumerationResults ServiceEndpoint="https://{HOST}/">{inner}</EnumerationResults>',
    )
