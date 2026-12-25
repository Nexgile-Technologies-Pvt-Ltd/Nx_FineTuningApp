"""Puts the images of a bundle into a private registry.

It speaks the protocol of every registry: https://github.com/opencontainers/distribution-spec/blob/v1.1.1/spec.md.
The sign-in is that of https://distribution.github.io/distribution/spec/auth/token/, or a name and a password.
"""

from __future__ import annotations

import base64
import json
import re
import ssl
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from http.client import (  # egress: the tool of the customer, which the app never runs
    HTTPConnection,
    HTTPException,
    HTTPSConnection,
)
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

from .bundle import BLOCK, BundleError, Progress, silent

IMAGES = "images"
NAME = "org.opencontainers.image.ref.name"
INDEX = "application/vnd.oci.image.index.v1+json"
INDEXES = (INDEX, "application/vnd.docker.distribution.manifest.list.v2+json")
WITHIN = 60
"""Seconds until a registry has to answer. A large file may take longer to send."""

_Answer = tuple[int, Mapping[str, str], bytes]


class RegistryError(BundleError):
    """The registry does not take the images."""


@dataclass(frozen=True)
class Image:
    """An image of the bundle."""

    repository: str
    tag: str
    digest: str
    media_type: str


def blob(folder: Path, digest: str) -> Path:
    """The file with this content."""
    kind, _, name = digest.partition(":")
    if kind != "sha256" or not re.fullmatch(r"[0-9a-f]{64}", name):
        raise BundleError(f"The image list names “{digest[:80]}”, which is no digest.")
    return folder / IMAGES / "blobs" / kind / name


def images(folder: Path) -> list[Image]:
    """The images of a bundle that was checked before."""
    index = json.loads((folder / IMAGES / "index.json").read_text(encoding="utf-8"))
    found = []
    for entry in index["manifests"]:
        repository, _, tag = entry["annotations"][NAME].rpartition(":")
        found.append(Image(repository, tag, entry["digest"], entry["mediaType"]))
    return found


class Registry:
    """A registry, such as `registry.example.com/ai`. The part after the host comes before every name."""

    def __init__(
        self,
        address: str,
        *,
        user: str = "",
        password: str = "",
        ca_file: Path | None = None,
        plain_http: bool = False,
    ) -> None:
        host, _, prefix = address.strip("/").partition("/")
        if "://" in address or not host:
            raise RegistryError(
                "Name the registry without https://, for example registry.example.com/ai."
            )
        self.host, self.prefix = host, prefix
        self._sign_in = f"{user}:{password}" if user else ""
        self._plain = plain_http
        try:
            self._trust = ssl.create_default_context(cafile=str(ca_file) if ca_file else None)
        except OSError as error:
            raise RegistryError(f"{ca_file} cannot be read as a certificate: {error}") from None
        self._token = ""

    def name(self, repository: str) -> str:
        """The name of an image in this registry, without the host."""
        return f"{self.prefix}/{repository}" if self.prefix else repository

    def check(self) -> None:
        """Ask whether this is a registry that lets us in."""
        status, _, _ = self._ask("GET", "/v2/")
        if status != 200:
            raise RegistryError(f"{self.host} is not a registry: it answers with HTTP {status}.")

    def push(self, folder: Path, image: Image, progress: Progress = silent) -> str:
        """Send what is missing, and return the full name of the image with its digest."""
        repository = self.name(image.repository)
        self._push(folder, repository, image.digest, image.media_type, image.tag, progress)
        return f"{self.host}/{repository}@{image.digest}"

    def _push(
        self, folder: Path, repository: str, digest: str, kind: str, tag: str, progress: Progress
    ) -> None:
        content = blob(folder, digest).read_bytes()
        data = json.loads(content)
        if kind in INDEXES:
            for one in data["manifests"]:
                self._push(
                    folder, repository, one["digest"], one["mediaType"], one["digest"], progress
                )
        else:
            for part in (data["config"], *data["layers"]):
                self._send_blob(repository, part["digest"], blob(folder, part["digest"]), progress)
        path = f"/v2/{repository}/manifests/{tag}"
        status, _, said = self._ask(
            "PUT", path, repository, body=content, headers={"Content-Type": kind}
        )
        if status != 201:
            raise RegistryError(self._refused(f"the list of the image {repository}", status, said))

    def _send_blob(self, repository: str, digest: str, file: Path, progress: Progress) -> None:
        size = file.stat().st_size
        what = f"Sending {repository}"
        status, _, _ = self._ask("HEAD", f"/v2/{repository}/blobs/{digest}", repository)
        if status == 200:
            progress(what, size, size)
            return
        status, head, said = self._ask(
            "POST", f"/v2/{repository}/blobs/uploads/", repository, body=b""
        )
        if status != 202 or "location" not in head:
            raise RegistryError(self._refused(f"a file of the image {repository}", status, said))
        # The registry says where the file goes. A question mark may be there already.
        place = urljoin(self._url(""), head["location"])
        place += ("&" if urlsplit(place).query else "?") + urlencode({"digest": digest})
        status, _, said = self._ask(
            "PUT",
            place,
            repository,
            body=_reading(file, what, progress),
            headers={"Content-Type": "application/octet-stream", "Content-Length": str(size)},
        )
        if status != 201:
            raise RegistryError(self._refused(f"a file of {size / 1e9:.1f} GB", status, said))

    def _refused(self, what: str, status: int, said: bytes) -> str:
        reason = said.decode("utf-8", "replace").strip()[:300]
        hint = {
            401: " Check the name and the password.",
            403: " Check that this account may write there.",
            413: " A proxy in front of it has a limit for the size of a request.",
            507: " It has no room left.",
        }.get(status, "")
        return f"{self.host} does not take {what}: HTTP {status}. {reason}{hint}"

    # --- One question -------------------------------------------------------------------------------------------

    def _url(self, path: str) -> str:
        return f"{'http' if self._plain else 'https'}://{self.host}{path}"

    def _ask(
        self,
        method: str,
        place: str,
        repository: str = "",
        *,
        body: bytes | Iterator[bytes] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> _Answer:
        url = place if "://" in place else self._url(place)
        # A file can be sent once, so the sign-in comes with the question before it.
        answer = self._once(method, url, body, headers)
        if answer[0] == 401 and not isinstance(body, Iterator):
            self._sign_in_with(answer[1].get("www-authenticate", ""), repository)
            answer = self._once(method, url, body, headers)
        if answer[0] == 401:
            raise RegistryError(
                f"{self.host} refuses the sign-in. Check the name and the password."
            )
        return answer

    def _once(
        self,
        method: str,
        url: str,
        body: bytes | Iterator[bytes] | None,
        headers: Mapping[str, str] | None,
        with_token: bool = True,
    ) -> _Answer:
        to = urlsplit(url)
        if to.scheme == "http" and not self._plain:
            raise RegistryError(f"{self.host} leads to an address without encryption: {to.netloc}.")
        send = dict(headers or {})
        # A registry may keep its files somewhere else. The sign-in is for the registry only.
        if with_token and self._token and to.netloc == self.host:
            send["Authorization"] = self._token
        connection: HTTPConnection
        if to.scheme == "http":
            connection = HTTPConnection(to.netloc, timeout=WITHIN)
        else:
            connection = HTTPSConnection(to.netloc, timeout=WITHIN, context=self._trust)
        try:
            path = to.path + (f"?{to.query}" if to.query else "")
            connection.request(method, path, body=body, headers=send)
            answer = connection.getresponse()
            return answer.status, {k.lower(): v for k, v in answer.getheaders()}, answer.read()
        except ssl.SSLCertVerificationError as error:
            hint = "Name the file with your certificate authority with --ca."
            if "valid" in error.verify_message or "expired" in error.verify_message:
                now = datetime.now(timezone.utc)
                hint = f"The clock of this computer says {now:%Y-%m-%d %H:%M} UTC. Is that right?"
            raise RegistryError(
                f"The certificate of {to.hostname} is not accepted ({error.verify_message}). {hint}"
            ) from None
        except (OSError, HTTPException) as error:
            raise RegistryError(f"No answer from {to.netloc}: {error}.") from None
        finally:
            connection.close()

    def _sign_in_with(self, challenge: str, repository: str) -> None:
        """Do what the registry asks for in `WWW-Authenticate`."""
        basic = "Basic " + base64.b64encode(self._sign_in.encode()).decode()
        kind, _, rest = challenge.partition(" ")
        if kind.lower() == "basic" and self._sign_in:
            self._token = basic
        elif kind.lower() == "bearer":
            asked = dict(re.findall(r'(\w+)="([^"]*)"', rest))
            query = {"service": asked.get("service", "")}
            if repository:
                query["scope"] = f"repository:{repository}:pull,push"
            url = f"{asked.get('realm', '')}?{urlencode(query)}"
            head = {"Authorization": basic} if self._sign_in else {}
            status, _, said = self._once("GET", url, None, head, with_token=False)
            if status != 200:
                raise RegistryError(
                    f"{self.host} refuses the sign-in (HTTP {status}). Check the name and the password."
                )
            data: dict[str, Any] = json.loads(said)
            self._token = f"Bearer {data.get('token') or data.get('access_token')}"


def _reading(file: Path, what: str, progress: Progress) -> Iterator[bytes]:
    size, done = file.stat().st_size, 0
    with file.open("rb") as stream:
        while block := stream.read(BLOCK):
            yield block
            done += len(block)
            progress(what, done, size)
